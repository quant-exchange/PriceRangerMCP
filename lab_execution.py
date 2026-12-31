"""Execution feedback for the Model Lab: what a paper or live bot actually did, normalised and reconciled.

Any bot, in any language, on any venue, reports its own orders and fills as JSON lines in one schema
(priceranger.execution.v1, documented in README.md and execution_v1.schema.json). The Lab never holds broker keys
and never places an order: it ingests the bot's reports into a hash-chained, append-only ledger and joins each
trade to the sealed forward record it acted on (the order's `seal`), so one trade reads three ways:

    replay (eval)  ->  sealed forward clock (the committed order, settled on OHLCV)  ->  the paper or live account

Reports are self-reported. The chain makes a later edit or deletion visible; it does not prove the venue's numbers.

    executions/<bot>/inbox.jsonl     the bot appends one event per line (any language: open, append, close)
    executions/<bot>/ledger.jsonl    Lab-owned: accepted events, hash-chained
    executions/<bot>/rejected.jsonl  Lab-owned: lines refused, with the reason
"""
from __future__ import annotations

import json
import math
import os
import re
import statistics
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import lab_fees
import starter_forward_timer as timer

SCHEMA = 'priceranger.execution.v1'
EVENT_TYPES = ('order', 'fill', 'cancel', 'reject')
ACCOUNTS = ('paper', 'live')
SIDES = ('buy', 'sell')
ROLES = ('entry', 'exit')
KINDS = ('market', 'limit', 'stop', 'stop_limit')
EXIT_REASONS = ('take_profit', 'stop', 'time', 'signal', 'manual')
LIQUIDITY = ('maker', 'taker')
COMMON = ('schema', 'bot', 'event_id', 'type', 'account', 'venue', 'asset', 'at_utc', 'order_id')
FIELDS = {
    'order': (('trade_id', 'side', 'role', 'kind', 'qty'),
              ('limit_price', 'stop_price', 'seal', 'reason', 'venue_ref', 'meta')),
    'fill': (('qty', 'price'), ('fee', 'liquidity', 'venue_ref', 'meta')),
    'cancel': ((), ('reason', 'venue_ref', 'meta')),
    'reject': ((), ('reason', 'venue_ref', 'meta')),
}
ID = re.compile(r'[\w.:/#@+=-]{1,128}')
BOT = re.compile(r'[A-Za-z0-9][\w.-]{0,63}')
VENUE = re.compile(r'[a-z0-9][a-z0-9_.-]{0,31}')
ASSET = re.compile(r'[A-Z][A-Z0-9.-]{0,14}')
SEAL = re.compile(r'[0-9a-f]{64}')
# Credentials never belong in an execution report; a meta key that looks like one is refused outright.
SECRET_KEY = re.compile(r'key|secret|token|passw|auth|signature', re.IGNORECASE)
META_LIMIT = 2048
LINE_LIMIT = 8192
FUTURE_SLACK = timedelta(minutes=5)
# Bounds that keep every derived figure (VWAP, bps, fees) finite: wide enough for SHIB-sized prices and quantities.
LIMITS = {'qty': (1e-12, 1e15), 'price': (1e-12, 1e12), 'limit_price': (1e-12, 1e12), 'stop_price': (1e-12, 1e12),
          'fee': (0.0, 1e12)}
LINE_ERRORS = (ValueError, TypeError, OverflowError, RecursionError)
LOCK_STALE_SECONDS = 600
QTY_TOLERANCE = 1e-9
GENESIS = '0' * 64


def parse_at(value):
    """An ISO 8601 UTC timestamp ending in Z or +00:00."""
    if not isinstance(value, str) or not value.endswith(('Z', '+00:00')):
        raise ValueError('at_utc must be ISO 8601 UTC ending in Z or +00:00')
    head, dot, fraction = value[:-1 if value.endswith('Z') else -6].partition('.')
    if dot and not fraction.isdigit():
        raise ValueError('at_utc has an invalid fraction of a second')
    # Any number of fractional digits (venues send up to nanoseconds); Python before 3.11 parses 6 at most.
    return datetime.fromisoformat(f'{head}.{(fraction + "000000")[:6]}+00:00').astimezone(timezone.utc)


def number(record, key, positive=True):
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{key} must be a number')
    try:
        value = float(value)
    except OverflowError:
        raise ValueError(f'{key} is out of range') from None
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError(f'{key} must be {"positive" if positive else "zero or more"} and finite')
    low, high = LIMITS.get(key, (0.0, 1e15))
    if value > high or (value and value < low):
        raise ValueError(f'{key} is outside {low:g}..{high:g}')
    return value


def identifier(record, key, pattern=ID):
    value = record.get(key)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f'{key} is missing or not a valid identifier')
    return value


def check_meta(value):
    if not isinstance(value, dict):
        raise ValueError('meta must be an object')
    if len(json.dumps(value, separators=(',', ':'), allow_nan=False)) > META_LIMIT:
        raise ValueError(f'meta is larger than {META_LIMIT} bytes')
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, inner in item.items():
                if SECRET_KEY.search(str(key)):
                    raise ValueError(f'meta key {key!r} looks like a credential; never report secrets')
                stack.append(inner)
        elif isinstance(item, list):
            stack.extend(item)
    return value


def normalize(raw, orders, now):
    """One reported event, validated against priceranger.execution.v1 and the orders already known for its bot.

    `orders` maps order_id to {'order': normalised order event, 'filled': qty so far}. Raises ValueError.
    """
    if not isinstance(raw, dict):
        raise ValueError('each line must be one JSON object')
    if raw.get('schema') != SCHEMA:
        raise ValueError(f'schema must be {SCHEMA}')
    kind = raw.get('type')
    if kind not in EVENT_TYPES:
        raise ValueError(f'type must be one of {EVENT_TYPES}')
    required, optional = FIELDS[kind]
    unknown = set(raw) - set(COMMON) - set(required) - set(optional)
    if unknown:
        raise ValueError(f'unknown field(s) {sorted(unknown)} for a {kind} event')
    missing = [k for k in COMMON + required if raw.get(k) is None]
    if missing:
        raise ValueError(f'missing field(s) {missing}')
    at = parse_at(raw['at_utc'])
    if at > now + FUTURE_SLACK:
        raise ValueError('at_utc is in the future')
    if raw['account'] not in ACCOUNTS:
        raise ValueError(f'account must be one of {ACCOUNTS}')
    out = {'schema': SCHEMA, 'bot': identifier(raw, 'bot', BOT), 'event_id': identifier(raw, 'event_id'),
           'type': kind, 'account': raw['account'],
           'venue': identifier({'venue': str(raw['venue']).lower()}, 'venue', VENUE),
           'asset': identifier({'asset': str(raw['asset']).upper()}, 'asset', ASSET),
           'at_utc': at.isoformat(), 'order_id': identifier(raw, 'order_id')}
    known = orders.get(out['order_id'])
    if kind == 'order':
        if known:
            raise ValueError(f'order {out["order_id"]} was already reported')
        for key, allowed in (('side', SIDES), ('role', ROLES), ('kind', KINDS)):
            if raw[key] not in allowed:
                raise ValueError(f'{key} must be one of {allowed}')
            out[key] = raw[key]
        out['trade_id'] = identifier(raw, 'trade_id')
        out['qty'] = number(raw, 'qty')
        if out['kind'] in ('limit', 'stop_limit') or raw.get('limit_price') is not None:
            out['limit_price'] = number(raw, 'limit_price')
        if out['kind'] in ('stop', 'stop_limit') or raw.get('stop_price') is not None:
            out['stop_price'] = number(raw, 'stop_price')
        if raw.get('seal') is not None:
            out['seal'] = identifier(raw, 'seal', SEAL)
        if raw.get('reason') is not None:
            if out['role'] != 'exit' or raw['reason'] not in EXIT_REASONS:
                raise ValueError(f'reason is for exit orders, one of {EXIT_REASONS}')
            out['reason'] = raw['reason']
    else:
        if not known:
            raise ValueError(f'unknown order_id {out["order_id"]}: report the order before its {kind}')
        order = known['order']
        for key in ('account', 'venue', 'asset'):
            if out[key] != order[key]:
                raise ValueError(f'{key} differs from its order')
        if at < parse_at(order['at_utc']):
            raise ValueError(f'a {kind} cannot precede its order')
        if kind == 'fill':
            out['qty'], out['price'] = number(raw, 'qty'), number(raw, 'price')
            if known['filled'] + out['qty'] > order['qty'] * (1 + QTY_TOLERANCE):
                raise ValueError('fills exceed the order quantity')
            if raw.get('fee') is not None:
                out['fee'] = number(raw, 'fee', positive=False)
            if raw.get('liquidity') is not None:
                if raw['liquidity'] not in LIQUIDITY:
                    raise ValueError(f'liquidity must be one of {LIQUIDITY}')
                out['liquidity'] = raw['liquidity']
        elif raw.get('reason') is not None:
            if not isinstance(raw['reason'], str) or len(raw['reason']) > 200:
                raise ValueError('reason must be text of at most 200 characters')
            out['reason'] = raw['reason']
    if raw.get('venue_ref') is not None:
        out['venue_ref'] = identifier(raw, 'venue_ref')
    if raw.get('meta') is not None:
        out['meta'] = check_meta(raw['meta'])
    return out


def track_order(orders, event):
    if event['type'] == 'order':
        orders[event['order_id']] = {'order': event, 'filled': 0.0}
    elif event['type'] == 'fill':
        orders[event['order_id']]['filled'] += event['qty']


def read_ledger(path):
    """Accepted events in order, and the first integrity problem (None when the chain is intact)."""
    events, prev = [], GENESIS
    if not path.is_file():
        return events, None
    with path.open(encoding='utf-8') as f:
        for number_, line in enumerate(f, 1):
            try:
                record = json.loads(line)
                if record.get('seq') != number_ or record.get('prev') != prev:
                    raise ValueError('sequence or chain link broken')
                if record.get('sha256') != timer.canonical_sha256(record):
                    raise ValueError('record changed after it was written')
            except (ValueError, AttributeError) as err:
                return events, f'{path.parent.name}: ledger line {number_}: {err}'
            events.append(record['event'])
            prev = record['sha256']
    return events, None


class Lock:
    """An exclusive per-bot lock file, so two ingests never interleave a chain. Portable: no fcntl."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        for _ in range(2):
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE_SECONDS:
                        self.path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                raise RuntimeError(f'another ingest holds {self.path}') from None
        raise RuntimeError(f'could not take {self.path}')

    def __exit__(self, *exc):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass  # already cleared as stale by another ingest; nothing left to release


def append_line(path, obj):
    data = (json.dumps(obj, separators=(',', ':'), allow_nan=False) + '\n').encode()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), 'ab') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def bots(root):
    return sorted(p.name for p in Path(root).iterdir() if p.is_dir() and BOT.fullmatch(p.name)) if Path(root).is_dir() else []


def ingest(root, bot=None, lines=None, now=None):
    """Validate reported events and append the accepted ones to each bot's chained ledger. Idempotent: an event
    already accepted is skipped; one that reuses an event_id with different content is refused.

    With `lines` (a file or stdin) every event must name `bot`. Otherwise each bot's inbox.jsonl is read from where
    the last ingest stopped; a final line without its newline is left for the next ingest.
    """
    root, now = Path(root), now or datetime.now(timezone.utc)
    if lines is not None and not (bot and BOT.fullmatch(bot)):
        raise ValueError('ingesting a file or stdin needs --bot')
    names = [bot] if bot else bots(root)
    if bot and not BOT.fullmatch(bot):
        raise ValueError('bot names use letters, digits, ".", "_" and "-"')
    report = {}
    for name in names:
        directory = root / name
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            with Lock(directory / '.lock'):
                report[name] = ingest_bot(directory, name, lines, now)
        except (ValueError, RuntimeError, OSError) as err:
            report[name] = {'accepted': 0, 'duplicate': 0, 'rejected': 0, 'error': str(err)}
    return report


def ingest_bot(directory, name, lines, now):
    counts = {'accepted': 0, 'duplicate': 0, 'rejected': 0}
    ledger = directory / 'ledger.jsonl'
    events, problem = read_ledger(ledger)
    if problem:
        raise ValueError(f'refusing to extend a broken ledger: {problem}')
    accepted = {e['event_id']: e for e in events}
    orders = {}
    for e in events:
        track_order(orders, e)
    prev, seq = GENESIS, len(events)
    if events:
        with ledger.open(encoding='utf-8') as f:
            *_, last = f
        prev = json.loads(last)['sha256']
    offset_path = directory / '.inbox.offset'
    complete = None
    if lines is None:
        inbox = directory / 'inbox.jsonl'
        if not inbox.is_file():
            return counts
        try:
            start = int(offset_path.read_text())
        except (OSError, ValueError):
            start = 0
        raw = inbox.read_bytes()
        if start > len(raw):
            start = 0  # replaced or truncated by the bot: read it again; event_ids keep this idempotent
        # Only whole lines: a line the bot is still writing is read on the next ingest.
        complete = max(start, raw.rfind(b'\n') + 1)
        lines = raw[start:complete].decode('utf-8', errors='replace').splitlines()
        counts['partial_bytes'] = len(raw) - complete
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            if len(text) > LINE_LIMIT:
                raise ValueError(f'line longer than {LINE_LIMIT} bytes')
            raw_event = json.loads(text)
            if not isinstance(raw_event, dict) or raw_event.get('bot') != name:
                raise ValueError(f'each line must be one JSON object for bot {name!r}')
            stored = accepted.get(raw_event['event_id']) if isinstance(raw_event.get('event_id'), str) else None
            if stored is not None:
                if not same_reported(stored, raw_event):
                    raise ValueError(f'event_id {raw_event["event_id"]} was already used for a different event')
                counts['duplicate'] += 1
                continue
            event = normalize(raw_event, orders, now)
            json.dumps(event, allow_nan=False)   # what the ledger will hold must be strict JSON
        except LINE_ERRORS as err:
            counts['rejected'] += 1
            append_line(directory / 'rejected.jsonl', {'at': now.isoformat(), 'error': str(err), 'line': text[:2000]})
            continue
        seq += 1
        record = {'seq': seq, 'ingested_at': now.isoformat(), 'prev': prev, 'event': event}
        record['sha256'] = timer.canonical_sha256(record)
        append_line(ledger, record)
        prev = record['sha256']
        accepted[event['event_id']] = event
        track_order(orders, event)
        counts['accepted'] += 1
    if complete is not None:
        tmp = directory / '.inbox.offset.tmp'
        tmp.write_text(str(complete))
        os.replace(tmp, offset_path)
    return counts


def same_reported(stored, raw):
    """A re-sent event: the same values as the accepted one, allowing for normalisation (case, number types) and for
    a venue re-serialising the same time below a millisecond (Alpaca's created_at jitters between reads)."""
    for key, value in raw.items():
        if key == 'at_utc':
            try:
                if abs(parse_at(value) - parse_at(stored['at_utc'])) >= timedelta(milliseconds=1):
                    return False
            except ValueError:
                return False
        elif key == 'venue':
            if str(value).lower() != stored.get(key):
                return False
        elif key == 'asset':
            if str(value).upper() != stored.get(key):
                return False
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if stored.get(key) is None or float(value) != stored[key]:
                return False
        elif stored.get(key) != value:
            return False
    return True


def vwap(fills):
    qty = sum(f['qty'] for f in fills)
    return (sum(f['qty'] * f['price'] for f in fills) / qty if qty else None), qty


# A venue that takes a crypto buy's fee out of the coin received (Alpaca) leaves a long holding less than it bought,
# and a bot can only sell what it holds. A long whose exits are all done and sold within this fraction of its entry is
# closed, the unsold remainder counted as a fee paid in kind. Twice Alpaca's highest crypto taker rate (25 bps).
FEE_IN_KIND_LIMIT = 0.005


def exits_done(exits, fills, closed_by):
    """True when no exit order can still fill: each is fully filled or ended (canceled, expired, rejected)."""
    for order in exits:
        if closed_by.get(order['order_id']):
            continue
        filled = sum(f['qty'] for f in fills[order['order_id']])
        if not order.get('qty') or filled < order['qty'] * (1 - 1e-6):
            return False
    return True


def reconcile_fees(trade, fills, posted, in_kind):
    """An inferred coin difference can close a position, but cannot prove the round-trip cost."""
    if trade['venue'] == 'alpaca' and any(f['event_id'].startswith('alpaca:fill:') for f in fills):
        cash = coin = 0.
        for f in fills:
            record = posted.get(f['order_id'])
            if record is None:
                break
            qty, value, usd, withheld = record
            if (not math.isclose(qty, f['qty'], rel_tol=1e-9)
                    or not math.isclose(value, f['qty'] * f['price'], abs_tol=.005)):
                break
            cash += usd
            coin += withheld
        else:
            if math.isclose(coin, in_kind, abs_tol=1e-10):
                trade.update(fee_status='confirmed', fees_reported=True, cash_fees=cash,
                             fees=cash + coin * trade['exit_price'])
                return
        estimated = all(f.get('meta', {}).get('fee_source') == 'estimate' for f in fills)
        trade['fee_status'] = 'estimated' if estimated else 'pending'
    elif any(f.get('meta', {}).get('fee_source') == 'estimate' for f in fills):
        trade['fee_status'] = 'estimated'
    else:
        trade['fee_status'] = 'confirmed' if trade['fees_reported'] else 'pending'
    trade['fees_reported'] = trade['fee_status'] == 'confirmed'


def build_trades(events, posted=None):
    """Orders grouped by trade_id into round trips, with fills, fees and status."""
    orders, fills, closed_by = {}, defaultdict(list), {}
    for e in events:
        if e['type'] == 'order':
            orders[e['order_id']] = e
        elif e['type'] == 'fill':
            fills[e['order_id']].append(e)
        else:
            closed_by[e['order_id']] = e['type']
    grouped = defaultdict(list)
    for order in orders.values():
        grouped[order['trade_id']].append(order)
    trades = []
    for trade_id, group in grouped.items():
        group.sort(key=lambda o: o['at_utc'])
        entries = [o for o in group if o['role'] == 'entry']
        exits = [o for o in group if o['role'] == 'exit']
        trade = {'trade_id': trade_id, 'account': group[0]['account'], 'venue': group[0]['venue'],
                 'asset': group[0]['asset'], 'opened_at': group[0]['at_utc'], 'problems': []}
        if len({(o['account'], o['venue'], o['asset']) for o in group}) > 1:
            trade['problems'].append('orders disagree on account, venue or asset')
        seals = {o['seal'] for o in group if o.get('seal')}
        if len(seals) > 1:
            trade['problems'].append('orders name different seals')
        trade['seal'] = next(iter(seals)) if len(seals) == 1 else None
        if not entries:
            trade['problems'].append('no entry order')
            trade['status'] = 'invalid'
            trades.append(trade)
            continue
        if len({o['side'] for o in entries}) > 1 or any(o['side'] == entries[0]['side'] for o in exits):
            trade['problems'].append('exit orders must take the opposite side of the entry')
        trade['side'] = 'long' if entries[0]['side'] == 'buy' else 'short'
        entry_fills = [f for o in entries for f in fills[o['order_id']]]
        exit_fills = [f for o in exits for f in fills[o['order_id']]]
        entry_price, entry_qty = vwap(entry_fills)
        exit_price, exit_qty = vwap(exit_fills)
        all_fills = entry_fills + exit_fills
        requested = sum(o['qty'] for o in entries)
        trade.update(entry_price=entry_price, entry_qty=entry_qty, exit_price=exit_price, exit_qty=exit_qty,
                     partial_entry=0 < entry_qty < requested * (1 - QTY_TOLERANCE),
                     entry_kind=entries[0]['kind'], entry_limit=entries[0].get('limit_price'),
                     first_fill_at=min((f['at_utc'] for f in entry_fills), default=None),
                     closed_at=max((f['at_utc'] for f in exit_fills), default=None),
                     exit_reason=next((o.get('reason') for o in reversed(exits) if fills[o['order_id']]), None),
                     fees=sum(f.get('fee', 0.0) for f in all_fills),
                     fees_reported=bool(all_fills) and all('fee' in f for f in all_fills))
        if exit_qty > entry_qty * (1 + 1e-6):
            trade['problems'].append('exits exceed entries')
        in_kind = 0.0
        if (trade['side'] == 'long' and exit_fills and entry_qty * (1 - FEE_IN_KIND_LIMIT) <= exit_qty < entry_qty * (1 - 1e-6)
                and exits_done(exits, fills, closed_by)):
            in_kind = entry_qty - exit_qty
        if not entry_qty:
            ended = all(closed_by.get(o['order_id']) for o in entries)
            trade['status'] = 'unfilled' if ended else 'working'
        elif not entry_price or (exit_fills and not exit_price):
            trade['problems'].append('fills without a usable price')
        elif exit_qty >= entry_qty * (1 - 1e-6) or in_kind:
            trade['status'] = 'closed'
            if in_kind:
                trade['fee_in_kind_qty'] = in_kind
                # Unless the entry already reports its fee (an estimate covers it), the coin the venue kept is the fee.
                if not any('fee' in f for f in entry_fills):
                    trade['fees'] += in_kind * exit_price
            sign = 1 if trade['side'] == 'long' else -1
            entry_notional, exit_notional = entry_price * entry_qty, exit_price * exit_qty
            trade['gross_bps'] = sign * (exit_price / entry_price - 1.0) * 1e4
            trade['gross_usd'] = trade['gross_bps'] * entry_notional / 1e4
            reconcile_fees(trade, all_fills, posted or {}, in_kind)
            trade['net_bps'] = trade['fee_bps_per_side'] = None
            if trade['fee_status'] == 'confirmed':
                trade['net_bps'] = trade['gross_bps'] - trade['fees'] / entry_notional * 1e4
                trade['fee_bps_per_side'] = trade['fees'] / (entry_notional + exit_notional) * 1e4
                if 'cash_fees' in trade:
                    trade['net_usd'] = sign * (exit_notional - entry_notional) - trade['cash_fees']
        else:
            trade['status'] = 'open'
        if trade['problems']:
            trade['status'] = 'invalid'
        trades.append(trade)
    trades.sort(key=lambda t: t['opened_at'])
    return trades


def link(trade, seals):
    """Join an executed trade to the sealed forward record it acted on, and to that record's clock settlement."""
    sealed = seals.get(trade.get('seal')) if trade.get('seal') else None
    if not sealed:
        return {'link': 'unknown_seal' if trade.get('seal') else 'unsealed'}
    issue, clock = sealed['issue'], sealed.get('clock')
    intent = issue.get('trade') or {'side': 'flat'}
    out = {'link': 'sealed', 'track': sealed['track'], 'intent_side': intent['side'],
           'side_matches': intent['side'] == trade.get('side'), 'fee_assumed_bps': issue.get('fee_bps_per_side')}
    sign = 1 if trade.get('side') == 'long' else -1
    reference = intent.get('entry') or (clock.get('entry_price') if clock and clock.get('filled') else None)
    if reference and trade.get('entry_price'):
        out['entry_slippage_bps'] = sign * (trade['entry_price'] / reference - 1.0) * 1e4
    if trade.get('first_fill_at'):
        out['latency_seconds'] = (parse_at(trade['first_fill_at'])
                                  - timer.parse_utc(issue['issued_at_utc'])).total_seconds()
    venue_filled = bool(trade.get('entry_qty'))
    if clock is None:
        out['fill_agreement'] = 'clock_pending'
    else:
        out['fill_agreement'] = {(True, True): 'both', (True, False): 'clock_only', (False, True): 'venue_only',
                                 (False, False): 'neither'}[bool(clock.get('filled')), venue_filled]
        out['clock_net_bps'] = clock.get('net_bps') if clock.get('filled') else None
        if trade.get('status') == 'closed' and trade.get('net_bps') is not None and out['clock_net_bps'] is not None:
            out['shortfall_bps'] = out['clock_net_bps'] - trade['net_bps']
    return out


def mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def summarize(trades, proof, verdict):
    completed = [t for t in trades if t['status'] == 'closed']
    closed = [t for t in completed if t['fee_status'] == 'confirmed']
    days = defaultdict(list)
    for t in closed:
        days[t['first_fill_at'][:10]].append(t['net_bps'])
    agreement = defaultdict(int)
    for t in trades:
        if t.get('link') == 'sealed':
            agreement[t['fill_agreement']] += 1
    out = {'trades': len(trades), 'closed': len(completed), 'open': sum(t['status'] == 'open' for t in trades),
           'partial_entries': sum(t['partial_entry'] for t in trades),
           'fees_confirmed': len(closed),
           'fees_estimated': sum(t['fee_status'] == 'estimated' for t in completed),
           'fees_pending': sum(t['fee_status'] == 'pending' for t in completed),
           'confirmed_net_usd': sum(t['net_usd'] for t in closed)
           if closed and all('net_usd' in t for t in closed) else None,
           'unfilled': sum(t['status'] == 'unfilled' for t in trades),
           'working': sum(t['status'] == 'working' for t in trades),
           # Every closed trade, whether or not its fee is known: what the prices alone made. Never used as proof.
           'before_fees_usd': sum(t['gross_usd'] for t in completed) if completed else None,
           'before_fees_bps': mean(t['gross_bps'] for t in completed),
           'before_fees_wins': sum(t['gross_bps'] > 0 for t in completed),
           'win_pct': 100 * statistics.fmean(t['net_bps'] > 0 for t in closed) if closed else None,
           'mean_net_bps': mean(t['net_bps'] for t in closed),
           'total_net_pct': sum(t['net_bps'] for t in closed) / 100 if closed else None,
           'fees_unreported': len(completed) - len(closed),
           'fees_in_kind': sum(bool(t.get('fee_in_kind_qty')) for t in completed),
           'fee_actual_bps': mean(t.get('fee_bps_per_side') for t in closed),
           'fee_assumed_bps': mean(t.get('fee_assumed_bps') for t in closed),
           'entry_slippage_bps': mean(t.get('entry_slippage_bps') for t in trades),
           'latency_seconds': statistics.median(v) if (v := [t['latency_seconds'] for t in trades
                                                              if t.get('latency_seconds') is not None]) else None,
           'fill_agreement': dict(agreement),
           'shortfall_bps': mean(t.get('shortfall_bps') for t in closed),
           'clock_net_bps': mean(t.get('clock_net_bps') for t in closed if t.get('shortfall_bps') is not None),
           **proof(days)}
    out['verdict'] = verdict(out['t'], out['days'])
    return out


def measured_costs(trades):
    """Per asset, from closed trades that the venue and the sealed clock both filled: the cost per side at which the
    clock's net would have matched what the account booked. The clock charged `fee_assumed_bps` a side, so that cost
    is fee_assumed + shortfall / 2: fees, slippage and timing as the account actually paid them."""
    by_asset = defaultdict(list)
    for t in trades:
        if (t['status'] == 'closed' and t['fee_status'] == 'confirmed' and t.get('shortfall_bps') is not None
                and t.get('fee_assumed_bps') is not None):
            by_asset[t['asset']].append(t)
    return {asset: {'trades': len(items),
                    'cost_bps_per_side': mean(t['fee_assumed_bps'] + t['shortfall_bps'] / 2 for t in items),
                    'fee_bps_per_side': mean(t.get('fee_bps_per_side') for t in items)}
            for asset, items in sorted(by_asset.items())}


def reconcile(root, seals, proof, verdict):
    """Every bot's reported executions, joined to the sealed forward records in `seals`
    ({sha256: {'track', 'issue', 'clock'}}). Sealed trades are model evidence; unsealed ones are counted apart."""
    root = Path(root)
    out = {'bots': {}, 'errors': []}
    for name in bots(root):
        try:
            out['bots'][name] = reconcile_bot(root, name, seals, proof, verdict, out['errors'])
        except Exception as err:  # noqa: BLE001 -- one bot's reports must never take the dashboard down
            out['errors'].append(f'{name}: could not reconcile ({type(err).__name__}: {err})')
    return out


def opportunities(directory, seals, accounts):
    """Only explicit decisions on verified seals are eligible. Missing orders are not evidence of a skip."""
    path = directory / 'opportunities.jsonl'
    decisions = {}
    if not path.is_file():
        return decisions
    with path.open(encoding='utf-8') as stream:
        for n, line in enumerate(stream, 1):
            if not line.endswith('\n'):
                break
            record = json.loads(line)
            kind = record.get('event')
            if kind not in ('opened', 'skipped', 'deferred'):
                continue
            seal = record.get('seal')
            account = record.get('account') or (next(iter(accounts)) if len(accounts) == 1 else None)
            if account is None and not accounts and record.get('bot') == directory.name:
                continue        # a new bot: its account is not known until its first order finishes
            if (record.get('bot') != directory.name or account not in ACCOUNTS or seal not in seals
                    or record.get('asset') != seals[seal]['issue']['asset']):
                raise ValueError(f'{path.name}:{n}: bot, account, asset or seal mismatch')
            key = account, seal
            reason = identifier(record, 'reason') if kind == 'skipped' else None
            previous = decisions.get(key)
            if previous and previous[0] != 'deferred' and previous != (kind, reason):
                raise ValueError(f'{path.name}:{n}: conflicting decisions for one seal')
            decisions[key] = kind, reason
    return decisions


def participation(account, decisions, trades, seals):
    grouped = defaultdict(dict)
    for (owner, seal), outcome in decisions.items():
        if owner == account:
            grouped[seals[seal]['issue']['asset']][seal] = outcome
    for trade in trades:
        asset, seal = trade['asset'], trade['seal']
        prior = grouped[asset].get(seal)
        if prior and prior[0] == 'skipped':
            raise ValueError('Reported skip conflicts with a sealed entry order')
        grouped[asset][seal] = 'opened', None
    out = {}
    for asset, items in sorted(grouped.items()):
        reasons = defaultdict(int)
        for kind, reason in items.values():
            if kind == 'skipped':
                reasons[reason] += 1
        observed = any((account, seal) in decisions for seal in items)
        out[asset] = {
            'eligible': len(items) if observed else None,
            'attempted': sum(kind == 'opened' for kind, _ in items.values()),
            'skipped': sum(reasons.values()) if observed else None, 'skip_reasons': dict(reasons),
            'deferred': sum(kind == 'deferred' for kind, _ in items.values()) if observed else None,
        }
    return out


def reconcile_bot(root, name, seals, proof, verdict, errors):
    events, problem = read_ledger(root / name / 'ledger.jsonl')
    if problem:
        errors.append(problem)
    inbox = root / name / 'inbox.jsonl'
    try:
        pending = inbox.stat().st_size - int((root / name / '.inbox.offset').read_text())
    except (OSError, ValueError):
        pending = inbox.stat().st_size if inbox.is_file() else 0
    try:
        with (root / name / 'rejected.jsonl').open(encoding='utf-8') as stream:
            rejected = sum(1 for _ in stream)
    except FileNotFoundError:
        rejected = 0
    owner, rows = lab_fees.read(root / name)
    posted = lab_fees.by_order(events, rows, owner)
    trades = build_trades(events, posted)
    decisions = opportunities(root / name, seals, {e['account'] for e in events})
    for t in trades:
        t.update(link(t, seals))
    accounts = {}
    for account in ACCOUNTS:
        mine = [t for t in trades if t['account'] == account and t['status'] != 'invalid']
        if not mine and not any(owner == account for owner, _ in decisions):
            continue
        sealed = [t for t in mine if t['link'] == 'sealed']
        by_track = defaultdict(list)
        for t in sealed:
            by_track[t['track']].append(t)
        assets = participation(account, decisions, sealed, seals)
        for asset, counts in assets.items():
            counts.update(summarize([t for t in sealed if t['asset'] == asset], proof, verdict))
        accounts[account] = {
            'venues': sorted({t['venue'] for t in mine}),
            'sealed': summarize(sealed, proof, verdict),
            'unsealed': summarize([t for t in mine if t['link'] != 'sealed'], proof, verdict),
            'tracks': {track: summarize(items, proof, verdict) for track, items in sorted(by_track.items())},
            'assets': assets,
            'costs': measured_costs(sealed),
            'side_mismatches': sum(not t['side_matches'] for t in sealed),
            'unknown_seals': sum(t['link'] == 'unknown_seal' for t in mine)}
    keep = ('trade_id', 'account', 'venue', 'asset', 'side', 'status', 'link', 'track', 'opened_at', 'closed_at',
            'entry_price', 'exit_price', 'net_bps', 'fee_bps_per_side', 'fill_agreement', 'entry_slippage_bps',
            'shortfall_bps', 'clock_net_bps', 'exit_reason', 'problems', 'fee_status', 'net_usd', 'gross_usd', 'gross_bps',
            'partial_entry')
    result = {'events': len(events), 'rejected': rejected, 'inbox_pending_bytes': max(0, pending),
              'intact': problem is None, 'accounts': accounts,
              'recent': [{k: t.get(k) for k in keep} for t in trades[-10:][::-1]],
              'filled': [{k: t.get(k) for k in keep} for t in [t for t in trades if t['status'] != 'unfilled'][-10:][::-1]]}
    json.dumps(result, allow_nan=False)   # anything non-finite is reported as this bot's error, not served
    return result
