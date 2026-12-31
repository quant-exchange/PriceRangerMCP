"""Alpaca adapter: a paper or live Alpaca account's finished orders, reported as priceranger.execution.v1 events.

Read-only by construction: every request this module can make is a GET, and it never stores your keys. It reads the
account's closed orders (filled, canceled, expired, rejected) over a lookback window and hands them to
lab_execution.ingest, so a re-sync is idempotent: finished orders do not change, and an event already accepted is
skipped.

Link an order to the sealed forward record it acted on by naming it in the order's client_order_id:

    pr-<seal sha256>-entry         the order that opens the trade
    pr-<seal sha256>-exit[-tag]    an order that closes it (a tag keeps client_order_ids unique)

Bracket legs inherit their parent's seal (the limit leg exits on take_profit, the stop leg on stop). Orders without
the prefix still count, as unsealed trades: their entry or exit role is read from the account's position per asset,
starting from the first order this adapter saw.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import lab_execution as ex
import lab_fees

URLS = {'paper': 'https://paper-api.alpaca.markets', 'live': 'https://api.alpaca.markets'}
SEALED_ORDER = re.compile(r'pr-([0-9a-f]{64})-(entry|exit)(?:-[\w.-]{1,40})?')
KIND = {'market': 'market', 'limit': 'limit', 'stop': 'stop', 'stop_limit': 'stop_limit', 'trailing_stop': 'market'}
CLASSES = ('us_equity', 'crypto')
CANCELLED = ('canceled', 'expired', 'done_for_day', 'replaced')
PAGE = 500
STATE = '.alpaca.json'


def credentials(env=None):
    env = os.environ if env is None else env
    key = (env.get('APCA_API_KEY_ID') or env.get('ALPACA_API_KEY') or '').strip()
    secret = (env.get('APCA_API_SECRET_KEY') or env.get('ALPACA_SECRET_KEY') or '').strip()
    if not key or not secret:
        raise ValueError('Set APCA_API_KEY_ID and APCA_API_SECRET_KEY (or ALPACA_API_KEY and ALPACA_SECRET_KEY) '
                         'in the environment; the Lab reads them, never stores them')
    return key, secret


def default_account(env=None):
    env = os.environ if env is None else env
    return 'live' if str(env.get('ALPACA_PAPER_TRADE', 'true')).strip().lower() in ('false', '0', 'no') else 'paper'


def get(base, path, params, auth, opener=urllib.request.urlopen):
    """The only request this adapter makes."""
    url = f'{base}{path}?{urllib.parse.urlencode(params)}'
    request = urllib.request.Request(url, method='GET', headers={
        'APCA-API-KEY-ID': auth[0], 'APCA-API-SECRET-KEY': auth[1], 'Accept': 'application/json'})
    if request.get_method() != 'GET':
        raise RuntimeError('the Alpaca adapter only reads')
    with opener(request, timeout=30) as response:
        return json.load(response)


def closed_orders(base, since, auth, opener=urllib.request.urlopen):
    """Every finished order submitted after `since`, legs flattened (a leg records its parent)."""
    found, after = {}, since
    while True:
        page = get(base, '/v2/orders', {'status': 'closed', 'after': after, 'direction': 'asc', 'limit': PAGE,
                                        'nested': 'true'}, auth, opener)
        for order in page:
            found[order['id']] = order
            for leg in order.get('legs') or []:
                found[leg['id']] = {**leg, '_parent': order['id']}
        if len(page) < PAGE:
            break
        last = page[-1].get('submitted_at') or page[-1]['created_at']
        if last == after:
            break
        after = last
    return list(found.values())


def stamp(value):
    """Alpaca's RFC 3339 times carry nanoseconds; Python before 3.11 parses at most microseconds."""
    if not value:
        return None
    head, _, tail = value.replace('+00:00', '').rstrip('Z').partition('.')
    fraction = (tail.split('+')[0].split('-')[0] + '000000')[:6]
    return datetime.fromisoformat(f'{head}.{fraction}+00:00').astimezone(timezone.utc).isoformat()


def asset_of(order):
    symbol = (order.get('symbol') or '').upper()
    if order.get('asset_class') == 'crypto':
        symbol = symbol.split('/')[0]
        for quote in ('USDT', 'USDC', 'USD'):
            if symbol.endswith(quote) and len(symbol) > len(quote):
                symbol = symbol[:-len(quote)]
                break
    return symbol


def number(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return 0.0
    return out if out > 0 else 0.0


def assign(orders, state):
    """(role, trade_id, seal, reason) for each order: from the client_order_id convention, a sealed parent, or the
    account's position for unlabelled orders. Unlabelled assignments are kept in `state` so a re-sync agrees."""
    by_id = {o['id']: o for o in orders}
    roles = state.setdefault('roles', {})
    positions = state.setdefault('positions', {})
    episodes = state.setdefault('episodes', {})
    out = {}
    # Parents before their legs, so a leg can take its parent's trade; then in the order the account filled them.
    for order in sorted(orders, key=lambda o: ('_parent' in o, o.get('filled_at') or o.get('updated_at')
                                               or o['created_at'], o['id'])):
        match = SEALED_ORDER.fullmatch(order.get('client_order_id') or '')
        parent = by_id.get(order.get('_parent'))
        parent_match = SEALED_ORDER.fullmatch((parent or {}).get('client_order_id') or '')
        reason = 'take_profit' if order.get('type') == 'limit' else 'stop'
        if match:
            out[order['id']] = (match.group(2), f'seal:{match.group(1)}', match.group(1), None)
        elif parent_match:
            out[order['id']] = ('exit', f'seal:{parent_match.group(1)}', parent_match.group(1), reason)
        elif order['id'] in roles:
            role, trade_id = roles[order['id']]
            out[order['id']] = (role, trade_id, None, reason if role == 'exit' and '_parent' in order else None)
        elif parent is not None and parent['id'] in out:
            # A leg of an unlabelled bracket closes its parent's trade, filled or not (Alpaca cancels the other
            # leg once one fills); it never opens a new one.
            trade_id = out[parent['id']][1]
            positions_key = asset_of(order)
            filled = number(order.get('filled_qty'))
            sign = 1 if order.get('side') == 'buy' else -1
            held = positions.get(positions_key, 0.0)
            positions[positions_key] = 0.0 if abs(held + sign * filled) < 1e-12 else held + sign * filled
            roles[order['id']] = ['exit', trade_id]
            out[order['id']] = ('exit', trade_id, None, reason)
        else:
            asset, filled = asset_of(order), number(order.get('filled_qty'))
            sign = 1 if order.get('side') == 'buy' else -1
            held = positions.get(asset, 0.0)
            if held == 0 or (held > 0) == (sign > 0):
                if held == 0:
                    episodes[asset] = episodes.get(asset, 0) + 1
                role = 'entry'
            else:
                role = 'exit'
            trade_id = f'{asset}-{episodes.get(asset, 1)}'
            positions[asset] = 0.0 if abs(held + sign * filled) < 1e-12 else held + sign * filled
            roles[order['id']] = [role, trade_id]
            out[order['id']] = (role, trade_id, None, None)
    return out


def events_for(order, bot, account, role, trade_id, seal, reason, crypto_fee_bps=None):
    """The order, its aggregate fill and how it ended, as execution events. Notional orders that never filled
    carry no quantity and are skipped."""
    qty = number(order.get('qty')) or number(order.get('filled_qty'))
    if not qty:
        return []
    common = {'schema': ex.SCHEMA, 'bot': bot, 'account': account, 'venue': 'alpaca', 'asset': asset_of(order),
              'order_id': order['id']}
    kind = KIND.get(order.get('type') or order.get('order_type') or 'market', 'market')
    limit, stop = number(order.get('limit_price')), number(order.get('stop_price'))
    if (kind in ('limit', 'stop_limit') and not limit) or (kind in ('stop', 'stop_limit') and not stop):
        kind = 'market'
    placed = {**common, 'event_id': f'alpaca:order:{order["id"]}', 'type': 'order', 'at_utc': stamp(order['created_at']),
              'trade_id': trade_id, 'side': 'buy' if order.get('side') == 'buy' else 'sell', 'role': role, 'kind': kind,
              'qty': qty}
    if kind in ('limit', 'stop_limit'):
        placed['limit_price'] = limit
    if kind in ('stop', 'stop_limit'):
        placed['stop_price'] = stop
    if seal:
        placed['seal'] = seal
    if reason and role == 'exit':
        placed['reason'] = reason
    if ex.ID.fullmatch(order.get('client_order_id') or ''):
        placed['venue_ref'] = order['client_order_id']
    if (order.get('type') or order.get('order_type')) == 'trailing_stop':
        placed['meta'] = {'alpaca_type': 'trailing_stop'}
    events = [placed]
    filled, price = number(order.get('filled_qty')), number(order.get('filled_avg_price'))
    if filled and price:
        fill = {**common, 'event_id': f'alpaca:fill:{order["id"]}', 'type': 'fill',
                'at_utc': stamp(order.get('filled_at') or order.get('updated_at')), 'qty': filled, 'price': price}
        if order.get('asset_class') == 'us_equity':
            fill.update(fee=0.0, meta={'fee_source': 'alpaca_commission_free'})
        elif crypto_fee_bps is not None:
            fill.update(fee=filled * price * crypto_fee_bps / 1e4, meta={'fee_source': 'estimate', 'fee_bps': crypto_fee_bps})
        events.append(fill)
    status = order.get('status')
    if status in CANCELLED and filled < qty:
        ended = order.get('canceled_at') or order.get('expired_at') or order.get('updated_at')
        events.append({**common, 'event_id': f'alpaca:{status}:{order["id"]}', 'type': 'cancel',
                       'at_utc': stamp(ended), 'reason': status})
    elif status == 'rejected':
        events.append({**common, 'event_id': f'alpaca:rejected:{order["id"]}', 'type': 'reject',
                       'at_utc': stamp(order.get('failed_at') or order.get('updated_at')), 'reason': 'rejected'})
    return events


def activities(base, since, auth, opener):
    params = {'activity_types': 'FILL,CFEE,FEE', 'after': since, 'direction': 'asc', 'page_size': 100}
    tokens = set()
    while True:
        batch = get(base, '/v2/account/activities', params, auth, opener)
        if not isinstance(batch, list) or not all(isinstance(item, dict) for item in batch):
            raise ValueError('Expected a page of Alpaca activities')
        yield from batch
        if len(batch) < params['page_size']:
            return
        token = batch[-1].get('id')
        if not token or token in tokens:
            raise ValueError('Alpaca activity pagination stalled')
        tokens.add(token)
        params['page_token'] = token


def sync(root, bot, account=None, days=7, crypto_fee_bps=None, env=None, opener=urllib.request.urlopen, now=None,
         fees_only=False, seals=None):
    """Read the account's finished orders from the last `days` and ingest them under `bot`. With `seals`, only orders
    that name one of them (and their legs): bots that share an account must not report each other's trades."""
    account = account or default_account(env)
    if account not in URLS:
        raise ValueError('account must be paper or live')
    if not ex.BOT.fullmatch(bot or ''):
        raise ValueError('bot names use letters, digits, ".", "_" and "-"')
    if crypto_fee_bps is not None and not (0 <= crypto_fee_bps < 1000):
        raise ValueError('crypto_fee_bps must be between 0 and 1000')
    auth = credentials(env)
    now = now or datetime.now(timezone.utc)
    directory = Path(root) / bot
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_path = directory / STATE
    try:
        state = json.loads(state_path.read_text())
    except FileNotFoundError:
        state = {}
    if state.get('account', account) != account:
        raise ValueError(f'{bot} already reports a {state["account"]} account; use another bot name for {account}')
    since = (now - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')
    # Include complete activity days even if the closed-order lookback starts mid-session.
    start = (now - timedelta(days=days + 1)).strftime('%Y-%m-%dT00:00:00Z')
    new = list(activities(URLS[account], start, auth, opener))
    with ex.Lock(directory / '.lock'):
        added = lab_fees.merge(directory, account, new)
    if fees_only:
        return {'bot': bot, 'account': account, 'activities_added': added}
    orders = [o for o in closed_orders(URLS[account], since, auth, opener)
              if o.get('asset_class') in CLASSES]
    roles = assign(orders, state)
    if seals is not None:
        orders = [o for o in orders if roles[o['id']][2] in seals]
    ordered = sorted(orders, key=lambda o: (o['created_at'], o['id']))
    events = [e for o in ordered for e in events_for(o, bot, account, *roles[o['id']], crypto_fee_bps)]
    # Orders first, then what happened to them in time order, so a fill never arrives before its order.
    events.sort(key=lambda e: (e['type'] != 'order', e['at_utc'], e['event_id']))
    counts = ex.ingest(root, bot, [json.dumps(e) for e in events], now=now)[bot]
    state['account'] = account
    tmp = directory / f'{STATE}.tmp'
    tmp.write_text(json.dumps(state, sort_keys=True))
    os.replace(tmp, state_path)
    return {'bot': bot, 'account': account, 'orders': len(orders), 'events': len(events),
            'activities_added': added, **counts}
