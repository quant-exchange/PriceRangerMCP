#!/usr/bin/env python3
"""PriceRanger Model Lab: local workspace dashboard and provider-neutral model CLI."""
from __future__ import annotations

import argparse
import bisect
import functools
import gzip
import hashlib
import json
import math
import os
import random
import re
import secrets
import signal
import statistics
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import lab_alpaca
import lab_execution
import lab_fees
import lab_workspace as workspace
import seal_timestamps
import starter_forward_timer as timer

HERE = Path(__file__).resolve().parent
HOUR = timedelta(hours=1)
# Every model `name.py` ships `name.md`: how it works in plain words, then the same thing as mathematics.
# Pinned to the exact model version when eval or forward runs, and shown beside its evidence in the Lab.
NOTE_SECTIONS = ('Plain English', 'The math')
NOTE_LIMIT = 64 * 1024
# `eval --costs-from BOT` replaces an asset's default cost only after this many measured round trips.
MIN_COST_TRADES = 10
# trade_summary's split of a strategy's mean gross (see its docstring).
GROSS_SPLIT = ('mean_gross_bps', 'exposure_bps', 'timing_bps', 'order_rules_bps')
SYMBOL = re.compile(r'[A-Z][A-Z0-9.-]{0,14}')


def symbols(value):
    items = list(dict.fromkeys(v.strip().upper() for v in value.split(',')))
    if not all(SYMBOL.fullmatch(s) for s in items):
        raise argparse.ArgumentTypeError('Expected comma-separated asset symbols (e.g. BTC,ETH)')
    return items


def model_file(path):
    path = path.resolve(strict=True)
    if path.suffix != '.py' or not re.fullmatch(r'[\w.-]+', path.stem):
        raise ValueError('Use a trusted local .py model with a simple filename')
    source = path.read_bytes()
    module = types.ModuleType(path.stem)
    module.__file__ = str(path)
    sys.modules[path.stem] = module
    sys.path.insert(0, str(path.parent))
    # Compile precisely the bytes we hash, even for rapid, same-size editor saves.
    exec(compile(source, str(path), 'exec'), module.__dict__)
    if not callable(getattr(module, 'predict_live', None)):
        raise ValueError(f'{path.name} must define predict_live(payload, anchor, lo, hi, target_utc)')
    return module, hashlib.sha256(source).hexdigest()


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def write_json(path, obj):
    private_dir(path.parent)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(obj, f, allow_nan=False)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def write_text(path, text):
    private_dir(path.parent)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(text)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def note_sections(text):
    """Each `## Heading` of a notes file mapped to its body."""
    sections, current = {}, None
    for line in text.splitlines():
        if line.startswith('## '):
            current = line[3:].strip().strip('#').strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {name: '\n'.join(body).strip() for name, body in sections.items()}


def check_notes(text):
    """What keeps a notes file from meeting the contract; empty when it does."""
    if len(text.encode('utf-8')) > NOTE_LIMIT:
        return [f'longer than {NOTE_LIMIT // 1024} KB']
    found = {name.lower(): body for name, body in note_sections(text).items()}
    return [f'needs a non-empty "## {name}" section' for name in NOTE_SECTIONS if not found.get(name.lower())]


def attach_notes(args, path, module, digest):
    """Pin `<model>.md` beside the model file to this exact model version under `<runs>/notes/`."""
    source, key = Path(path).with_suffix('.md'), f'{module.__name__}-{digest[:12]}'
    if not source.is_file():
        return {'model': key, 'attached': False, 'problems': [f'no {source.name} beside {Path(path).name}']}
    text = source.read_text(encoding='utf-8')
    problems = check_notes(text)
    attached = len(text.encode('utf-8')) <= NOTE_LIMIT
    if attached:
        write_text(args.runs_dir / 'notes' / f'{key}.md', text)
    return {'model': key, 'attached': attached, 'problems': problems}


def warn_notes(report):
    if report['problems']:
        print(f"[notes] {report['model']}: {'; '.join(report['problems'])}. "
              f'Write {", ".join(NOTE_SECTIONS)} sections (LLM_PROMPT.md, Model notes).', file=sys.stderr)


def notes(args):
    model, digest = model_file(args.model)
    report = attach_notes(args, args.model, model, digest)
    print(json.dumps(report))
    if report['attached']:
        event(args, 'notes.attached', f'{report["model"]}: model notes pinned to this version.', model=report['model'])
    return 1 if report['problems'] else 0


def append_json(path, obj):
    private_dir(path.parent)
    data = (json.dumps(obj, separators=(',', ':'), allow_nan=False) + '\n').encode()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), 'ab') as f:
        f.write(data)


def event(args, kind, message, **metadata):
    append_json(args.runs_dir / 'events.jsonl', {
        'schema': 1, 'at': timer.utc_now().isoformat(), 'event': kind,
        'message': message, **metadata})


def model_key(name, digest, band):
    return f'{name}-{digest[:12]}' + (f'@{band}' if band else '')


def run_track(run):
    return timer.ledger_key(model_key(run['model'], run['model_sha256'], run.get('band')), run['horizon'])


def require_active(ledger, track):
    status = timer.track_status(ledger, track)
    if status != 'active':
        raise ValueError(f'{track} is {status}; cannot add a replay to this track')


def workspace_index(args):
    """Resolve IDs from saved evidence, never from a path supplied by a browser."""
    history = args.runs_dir / 'history.jsonl'
    runs = {}
    if history.exists():
        with history.open(encoding='utf-8') as stream:
            for line in stream:
                run = json.loads(line)
                if run['schema'] != 1 or run['id'] in runs:
                    raise ValueError('Invalid or duplicate replay in history')
                runs[run['id']] = run_track(run)
    tracks = set(runs.values())
    for directory in args.ledger_dir.glob('*/issues'):
        name = directory.parent.name
        if name not in tracks and (path := next(directory.glob('*/*.json'), None)):
            issue = timer.verify_sealed(path)
            if timer.ledger_key(issue['model'], issue.get('horizon_hours', 1)) != name:
                raise ValueError('Ledger namespace mismatch')
            tracks.add(name)
    return runs, tracks


def manage(args, action, *, run_id=None, track=None, confirm=False):
    """Only the lifecycle index changes. All original attempts continue to count toward proof."""
    if action not in ('list', 'archive', 'restore', 'delete'):
        raise ValueError('Unknown management action')
    if action != 'list' and (bool(run_id) == bool(track) or not isinstance(run_id or track, str)):
        raise ValueError('Choose exactly one replay ID or track')
    with timer.lifecycle_lock(args.ledger_dir):
        index, known = workspace_index(args)
        state = timer.lifecycle(args.ledger_dir)
        rows, tracks = state['runs'], state['tracks']
        if action == 'list':
            return {'runs': [{'id': key, 'track': name, 'status': rows.get(key, 'active')}
                             for key, name in index.items() if rows.get(key) != 'deleted'],
                    'tracks': {name: tracks.get(name, 'active') for name in sorted(known)
                               if tracks.get(name) != 'deleted'}}
        if run_id:
            track = index.get(run_id)
        if track not in known:
            raise ValueError('Unknown replay or track in this workspace')
        linked = [key for key, name in index.items() if name == track]
        before = rows.get(run_id, 'active') if run_id else tracks.get(track, 'active')
        if before == 'deleted' or tracks.get(track) == 'deleted':
            raise ValueError('Deleted entries cannot be restored')
        if (action == 'restore' and before != 'archived') or (action == 'archive' and before != 'active'):
            raise ValueError(f'Cannot {action} an {before} entry')
        targets = [run_id] if run_id else [key for key in linked if rows.get(key) != 'deleted']
        for key in targets:
            if action == 'restore':
                rows.pop(key, None)
            else:
                rows[key] = 'archived' if action == 'archive' else 'deleted'
        if action == 'restore' or any(key not in rows for key in linked):
            tracks.pop(track, None)
        elif action == 'archive' or any(rows[key] == 'archived' for key in linked):
            tracks[track] = 'archived'
        else:
            tracks[track] = 'deleted'
        if confirm:
            write_json(args.ledger_dir / timer.LIFECYCLE, state)
        return {'action': action, 'confirmed': confirm, 'track': track, 'replays': len(targets),
                'track_status': tracks.get(track, 'active')}


def read_index(token, horizon):
    url = f'{timer.API_URL}/api/band-receipts?horizon={horizon}'
    req = urllib.request.Request(url, headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return [s['asset'] for s in json.load(resp)['assets']]


def receipts(sym, horizon, token, band=None):
    p = timer.fetch_receipts(sym, token, horizon=horizon, band=band)
    if p.get('asset') != sym or p.get('horizon_hours') != horizon:
        raise ValueError(f'Receipts for {sym} did not match the requested asset/horizon')
    # A server that ignored ?band= would answer with the baseline: never grade against the wrong band unawares.
    if band and (p.get('band') or {}).get('id') != band:
        raise ValueError(f'Receipts for {sym} are not for band {band!r}')
    return p


def connect(args):
    token = timer.resolve_token()
    state = {'checked_at': timer.utc_now().isoformat(), 'assets': []}
    for name in ('REST', 'MCP'):
        try:
            if name == 'REST':
                assets = read_index(token, 1)
            else:
                data = timer._mcp_call_stdlib(timer.MCP_URL, token, 'list_assets', {})
                assets = data['allowed_to_you']
            if not isinstance(assets, list) or not all(isinstance(s, str) and SYMBOL.fullmatch(s) for s in assets):
                raise ValueError('Invalid asset catalog')
            state[name] = {'ok': True, 'count': len(assets)}
            state['assets'] = sorted(set(assets) if name == 'REST' else set(assets) & set(state['assets']))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as err:
            state[name] = {'ok': False, 'error': f'{type(err).__name__}: {str(err).replace(token, "[redacted]")}'}
    write_json(args.runs_dir / 'connection.json', state)
    event(args, 'connection.checked', 'Checked REST and MCP access.')
    print(json.dumps({k: v for k, v in state.items() if k != 'assets'}))
    return int(not all(state[k]['ok'] for k in ('REST', 'MCP')))


def positive(value):
    n = float(value)
    if isinstance(value, bool) or not math.isfinite(n) or n <= 0:
        raise ValueError('Expected a positive finite price')
    return n


def checked_predict(model, payload, anchor, lo, hi, target):
    pred = model.predict_live(payload, anchor, lo, hi, target)
    if not positive(pred['lo']) < anchor < positive(pred['hi']):
        raise ValueError(f'{model.__name__}: candidate band must contain the anchor at {target}')
    if 'multiplier' in pred:
        positive(pred['multiplier'])
    if pred.get('trade') is not None:
        timer.check_trade(pred['trade'], anchor)
    return pred


def as_of(payload, cutoff):
    """The payload's OHLCV bars strictly before `cutoff` (a UTC bar-start string), when it carries any."""
    if 'ohlcv' not in payload:
        return {}
    return {'ohlcv_columns': list(payload['ohlcv_columns']), 'ohlcv': [b for b in payload['ohlcv'] if b[0] < cutoff]}


def evaluate(payload, model, end, points, warmup_days, fee_bps=None):
    """Replay the public predict_live contract with a fresh as-of payload per forecast."""
    h, cols = payload['horizon_hours'], payload['columns']
    ai, ti, traded = (cols.index(k) for k in ('anchor_bar_utc', 'target_bar_utc', 'target_bar_traded'))
    rows = sorted((r for r in payload['rows'] if timer.parse_utc(r[ti]) < end), key=lambda r: r[ti])
    bars = sorted((b for b in payload['bars'] if timer.parse_utc(b[0]) < end), key=lambda b: b[0])
    ohlcv = sorted((b for b in payload.get('ohlcv') or [] if timer.parse_utc(b[0]) < end), key=lambda b: b[0])
    ohlcv_times = [timer.parse_utc(b[0]) for b in ohlcv]
    cost = timer.default_fee_bps(payload.get('asset_class')) if fee_bps is None else fee_bps
    row_times = [timer.parse_utc(r[ti]) for r in rows]
    bar_times = [timer.parse_utc(b[0]) for b in bars]
    if not rows or not bars:
        raise ValueError(f'{payload["asset"]}: no settled history before the exclusive end date')
    eligible = []
    last_target = None
    for r, target in zip(rows, row_times):
        anchor = timer.parse_utc(r[ai])
        if not r[traded] or anchor < row_times[0] + timedelta(days=warmup_days):
            continue
        if target <= anchor:
            raise ValueError('Receipt target must be after its anchor')
        if last_target is None or target - last_target >= timer.spacing(h):
            eligible.append((r, anchor, target))
            last_target = target
    if not eligible:
        raise ValueError(f'{payload["asset"]}: no traded test rows after warm-up')

    series, orders = [], []
    for values, anchor_time, target in eligible[-points:]:
        r = dict(zip(cols, values, strict=True))
        anchor, lo, hi = (positive(r[k]) for k in ('anchor_close', 'band90_lo', 'band90_hi'))
        if not lo < anchor < hi:
            raise ValueError('Invalid published band')
        # Timestamps label the START of a bar. Exclude the anchor's eventually
        # revised close too: the issued anchor price is the separate argument.
        # A daily bar is final at the close the forecast is made on, so there it is included (timer.as_of_payload).
        cut = bisect.bisect_right if h == timer.DAY else bisect.bisect_left
        n, m = cut(row_times, anchor_time), cut(bar_times, anchor_time)
        history = {k: payload[k] for k in ('asset', 'asset_class', 'horizon_hours', 'band') if k in payload}
        history.update(columns=list(cols), rows=[v.copy() for v in rows[:n]],
                       bar_columns=['bar_utc', 'close'], bars=[list(b) for b in bars[:m]])
        if 'ohlcv' in payload:
            history.update(ohlcv_columns=list(payload['ohlcv_columns']),
                           ohlcv=[list(b) for b in ohlcv[:cut(ohlcv_times, anchor_time)]])
        # Decided when the anchor bar closes, as a forward seal is: an order trades the next h bars that open after it.
        history['decided_at_utc'] = (anchor_time + HOUR).strftime(timer.FMT)
        pred = checked_predict(model, history, anchor, lo, hi, target)
        pl, ph = positive(pred['lo']), positive(pred['hi'])
        y = positive(r['realized_close'])
        elo, ehi = r['ewma90_lo'], r['ewma90_hi']
        es = None
        if (elo is None) != (ehi is None):
            raise ValueError('Incomplete EWMA band')
        if elo is not None:
            elo, ehi = positive(elo), positive(ehi)
            if elo >= ehi:
                raise ValueError('Invalid EWMA band')
            es = timer.interval_score(elo, ehi, y, anchor)
        series.append({'target': r[cols[ti]], 'anchor': anchor, 'published': [lo, hi], 'candidate': [pl, ph],
                       'close': y, 'miss': 'below' if y < pl else 'above' if y > ph else None,
                       'model_is': timer.interval_score(pl, ph, y, anchor),
                       'band_is': timer.interval_score(lo, hi, y, anchor), 'ewma_is': es,
                       # Declared fallbacks only: the model says so, or its backend says so. A model that
                       # deliberately keeps the published band and decides the trade instead is not a
                       # fallback, so an exact passthrough is reported separately as `unchanged`.
                       'fallback': bool(pred.get('fallback'))
                                   or str(pred.get('backend', '')).startswith('fallback'),
                       'unchanged': pl == lo and ph == hi})
        if pred.get('trade') is not None:
            # Decided when the anchor bar closed, as a forward seal is: the order trades from the next bar's open.
            orders.append((series[-1], anchor_time + HOUR, timer.check_trade(pred['trade'], anchor)))
    moves = [(at, o['side'], o['take_profit']) for _, at, o in orders if o.get('take_profit') is not None]
    for row, at, order in orders:
        rolls = timer.rolls_after(order, at, moves) if order.get('roll_until') else ()
        row['trade'] = compact_trade(timer.settle_trade(order, ohlcv, at, timer.bars_held(h), cost, rolls))
    traded_rows = [r for r in series if r.get('trade')]
    for r, t in zip(traded_rows, exposure_filter([r['trade'] for r in traded_rows])):
        r['trade'] = t
    return series


def exposure_filter(trades):
    """One asset's settled trades in decision order, each fill whose bars overlap a fill kept before it marked
    `overlaps`, so no hour of exposure is counted twice. A session gap or a resting limit can stretch an order into
    a later order's bars. Unfilled and flat orders hold no bars, so they never block one."""
    kept, out = [], []
    for t in trades:
        if t['filled']:
            if any(not (t['exit_bar_utc'] < a or t['entry_bar_utc'] > b) for a, b in kept):
                out.append(dict(t, overlaps=True))
                continue
            kept.append((t['entry_bar_utc'], t['exit_bar_utc']))
        out.append(t)
    return out


def compact_trade(result):
    """The fields of a settled trade the Lab keeps per row; None while its bars have not all settled."""
    if result is None:
        return None
    return {k: result.get(k) for k in ('side', 'filled', 'entry_bar_utc', 'entry_price', 'exit_bar_utc', 'exit_price',
                                       'exit_reason', 'net_bps', 'drift_bps', 'fee_bps_per_side')}


def summary(rows):
    n = len(rows)
    model = statistics.fmean(r['model_is'] for r in rows)
    band = statistics.fmean(r['band_is'] for r in rows)
    coverage = 100 * sum(not r['miss'] for r in rows) / n
    ewma = [r for r in rows if r['ewma_is'] is not None]
    out = {'n': n, 'model_is': model, 'band_is': band, 'vs_band_pct': 100 * (1 - model / band),
           'coverage_pct': coverage, 'band_coverage_pct': 100 * sum(
               r['published'][0] <= r['close'] <= r['published'][1] for r in rows) / n,
           'coverage_gate': 88 <= coverage <= 92, 'pass': model < band and 88 <= coverage <= 92,
           'above': sum(r['miss'] == 'above' for r in rows), 'below': sum(r['miss'] == 'below' for r in rows),
           'fallbacks': sum(r['fallback'] for r in rows), 'ewma_n': len(ewma),
           'unchanged': sum(bool(r.get('unchanged')) for r in rows),
           'vs_ewma_pct': 100 * (1 - sum(r['model_is'] for r in ewma) / sum(r['ewma_is'] for r in ewma)) if ewma else None}
    if any('trade' in r for r in rows):
        out['strategy'] = trade_summary([r['trade'] for r in rows if r.get('trade')],
                                        pending=sum('trade' in r and r['trade'] is None for r in rows))
    # An exact copy of the band is a legitimate answer, but a run where every row is one measured
    # nothing about the candidate: it is the band grading itself. Say so instead of leaving a 0.00%
    # tie to be mistaken for a result.
    if out['unchanged'] == n and 'strategy' not in out:
        out['note'] = ('range identical to the published band in every row: this run measured nothing '
                       'beyond the band itself')
    return out


def pnl_proof(days):
    """Day-level test that a strategy makes money after costs: each UTC day is one observation, the mean net
    return of the trades filled that day. Days without a filled trade are not observations."""
    means = [statistics.fmean(v) for _, v in sorted(days.items()) if v]
    out = {'days': len(means), 'days_positive': sum(d > 0 for d in means),
           'mean_daily_bps': statistics.fmean(means) if means else None, 't': None}
    if len(means) >= 3 and statistics.stdev(means) > 0:
        out['t'] = statistics.fmean(means) / (statistics.stdev(means) / math.sqrt(len(means)))
    return out


def trade_summary(trades, pending=0):
    """Settled trades (compact or sealed records) pooled: fills, hit rate, net return after costs and the market's
    own move over the same windows, so a long-only strategy in a rising market shows what it rode. A filled trade
    that overlaps an earlier one on the same asset is left out.

    The mean gross splits exactly into three parts. Exposure: the fills' net side (long minus short share) times the
    market's mean move over their windows, which a fixed long or short holding would also have earned. Timing: being
    long when the market rose and short when it fell, beyond that (the covariance of side and move). Order rules:
    what limit entries, take-profits and stops added or cost against holding each window open to close."""
    overlapping = sum(bool(t.get('overlaps')) for t in trades)
    trades = [t for t in trades if not t.get('overlaps')]
    orders = [t for t in trades if t['side'] != 'flat']
    filled = [t for t in orders if t['filled']]
    days = defaultdict(list)
    for t in filled:
        days[t['entry_bar_utc'][:10]].append(t['net_bps'])
    fees = sorted({t['fee_bps_per_side'] for t in orders})
    split = dict.fromkeys(GROSS_SPLIT)
    if filled:
        sides = [1 if t['side'] == 'long' else -1 for t in filled]
        drifts = [t['drift_bps'] for t in filled]
        rode = statistics.fmean(s * d for s, d in zip(sides, drifts))
        gross = statistics.fmean(t['net_bps'] + 2 * t['fee_bps_per_side'] for t in filled)
        exposure = statistics.fmean(sides) * statistics.fmean(drifts)
        split = {'mean_gross_bps': gross, 'exposure_bps': exposure, 'timing_bps': rode - exposure,
                 'order_rules_bps': gross - rode}
    return {'orders': len(orders), 'flat': len(trades) - len(orders), 'filled': len(filled), 'pending': pending,
            'overlapping': overlapping,
            'win_pct': 100 * statistics.fmean(t['net_bps'] > 0 for t in filled) if filled else None,
            'mean_net_bps': statistics.fmean(t['net_bps'] for t in filled) if filled else None,
            'total_net_pct': sum(t['net_bps'] for t in filled) / 100,
            'long_pct': 100 * statistics.fmean(t['side'] == 'long' for t in filled) if filled else None,
            'mean_drift_bps': statistics.fmean(t['drift_bps'] for t in filled) if filled else None,
            **split, 'fee_bps_per_side': fees[0] if len(fees) == 1 else None, **pnl_proof(days)}


def backfill_split(run):
    """A run saved before the Lab split a strategy's gross gets the split from its own settled trades when it is
    loaded, so seeing it never needs another `eval` (which would count as another attempt). Display only."""
    pooled = []
    for asset in (run.get('assets') or {}).values():
        trades = [r['trade'] for r in asset.get('series') or [] if r.get('trade')]
        pooled += trades
        strategy = (asset.get('summary') or {}).get('strategy')
        if strategy is not None and 'timing_bps' not in strategy:
            strategy.update({k: v for k, v in trade_summary(trades).items() if k in GROSS_SPLIT})
    strategy = (run.get('summary') or {}).get('strategy')
    if strategy is not None and 'timing_bps' not in strategy:
        strategy.update({k: v for k, v in trade_summary(pooled).items() if k in GROSS_SPLIT})


def add_daily(run):
    """How evenly a replay's lead was spread: days won against the band, per asset and pooled. A run saved before the
    Lab kept this gets it from its own rows when it is loaded, without another `eval`. Never forward evidence."""
    pooled = defaultdict(lambda: [0.0, 0.0])
    if 'days_tied' in run['summary'].get('daily', {}):
        return
    for asset in run['assets'].values():
        days = defaultdict(lambda: [0.0, 0.0])
        for r in asset['series']:
            for day in (days[r['target'][:10]], pooled[r['target'][:10]]):
                day[0] += r['band_is']
                day[1] += r['model_is']
        asset['summary']['daily'] = day_proof(days)
    run['summary']['daily'] = day_proof(pooled)


def verdict(t, days, bar):
    if t is None:
        return 'collecting'
    if t >= bar:
        return 'proven' if days >= workspace.EDGE_DAYS else 'early'
    return 'below_bar' if t >= 2 else 'unproven' if t > 0 else 'negative'


def diagnostics(rows):
    groups = defaultdict(list)
    for r in rows:
        hour = timer.parse_utc(r['target']).hour // 6 * 6
        groups[f'{hour:02d}-{hour + 5:02d} UTC'].append(r)
        width = 50 * (r['published'][1] - r['published'][0]) / r['anchor']
        groups['Half-width ' + ('<0.5%' if width < .5 else '0.5-1.5%' if width < 1.5 else '>=1.5%')].append(r)
    return {k: summary(v) for k, v in sorted(groups.items())}


def bot_costs(args):
    """Each asset's measured cost per side for `eval --costs-from BOT`: the bot's reconciled, sealed round trips
    (lab_execution.measured_costs), from whichever of its accounts has the most of them on that asset."""
    state = snapshot(args.runs_dir, args.ledger_dir, inventory(args.runs_dir, args.ledger_dir, args.exec_dir),
                     executions=args.exec_dir)
    bot = state['executions']['bots'].get(args.costs_from)
    if bot is None:
        raise ValueError(f'--costs-from: no reports from bot {args.costs_from!r} under {args.exec_dir}')
    if not bot['intact']:
        raise ValueError(f'--costs-from: the ledger of bot {args.costs_from!r} fails verification (exec verify)')
    best = {}
    for account, numbers in bot['accounts'].items():
        for asset, cost in numbers['costs'].items():
            if cost['trades'] > best.get(asset, {}).get('trades', 0):
                best[asset] = {**cost, 'account': account}
    return best


def replay_cost(payload, args, measured):
    """The cost per side to replay one asset at, and a record of where it came from. A measurement only ever raises
    the cost: a few lucky fills must not make a replay cheaper than the default (or --fee-bps)."""
    floor = timer.default_fee_bps(payload.get('asset_class')) if args.fee_bps is None else args.fee_bps
    found = measured.get(payload['asset'])
    record = {'bot': args.costs_from, 'measured_trades': found['trades'] if found else 0, 'min_trades': MIN_COST_TRADES}
    if not found or found['trades'] < MIN_COST_TRADES:
        return floor, record | {'fee_bps_per_side': floor, 'source': 'default'}
    cost = max(floor, found['cost_bps_per_side'])
    return cost, record | {'fee_bps_per_side': cost, 'source': 'measured' if cost > floor else 'floor',
                           'measured_bps_per_side': found['cost_bps_per_side'], 'account': found['account']}


MODEL_FAMILIES = ('tree', 'neural', 'quantum', 'quantum_hybrid', 'ml', 'statistical', 'rules', 'ensemble', 'custom')


def infer_family(name):
    """A display hint for untagged runs. Never classify by the opponent, score or free-text note."""
    tokens = set(re.findall(r'[a-z0-9]+', name.lower()))
    if name in ('lab_qiskit', 'lab_qiskit_hybrid') or (
            tokens & {'qiskit', 'quantum'} and tokens & {'sim', 'statevector', 'simulator'}):
        return 'quantum_hybrid' if 'hybrid' in tokens else 'quantum'
    if tokens & {'ensemble', 'committee', 'stacking'}:
        return 'ensemble'
    if tokens & {'tree', 'forest', 'xgb', 'xgboost', 'lightgbm', 'catboost'}:
        return 'tree'
    if tokens & {'neural', 'mlp', 'lstm', 'transformer', 'gru', 'cnn', 'rnn'}:
        return 'neural'
    if tokens & {'ml', 'sklearn', 'svm', 'ridge', 'regression', 'knn', 'qr'} or name == 'lab_quantile':
        return 'ml'
    if tokens & {'volatility', 'vol', 'iv', 'ewma', 'garch', 'har', 'arima', 'quantile', 'conformal', 'seasonal', 'clock'}:
        return 'statistical'
    if tokens & {'rules', 'threshold', 'momentum', 'trend', 'fade', 'reversal', 'reversion', 'snapback', 'edge'}:
        return 'rules'
    return 'custom'


def save_run(args, model, digest, payloads, end, source, measured=None):
    family = getattr(model, 'MODEL_FAMILY', None)
    if family is not None and family not in MODEL_FAMILIES:
        raise ValueError(f'Expected MODEL_FAMILY to be one of: {", ".join(MODEL_FAMILIES)}')
    by_asset, costs = {}, {}
    fee = getattr(args, 'fee_bps', None)
    for p in payloads:
        if measured is not None:
            fee, costs[p['asset']] = replay_cost(p, args, measured)
        rows = evaluate(p, model, end, args.points, args.warmup_days, fee_bps=fee)
        by_asset[p['asset']] = {'series': rows, 'summary': summary(rows), 'diagnostics': diagnostics(rows)}
    all_rows = [r for a in by_asset.values() for r in a['series']]
    run = {'schema': 1, 'id': uuid.uuid4().hex, 'at': timer.utc_now().isoformat(),
           'source': source, 'model': model.__name__, 'model_sha256': digest, 'note': args.note,
           **({'model_family': family} if family else {}),
           'horizon': args.horizon, 'end_exclusive': end.isoformat(), 'warmup_days': args.warmup_days,
           'points_per_asset': args.points, 'summary': summary(all_rows), 'assets': by_asset,
           **({'costs': costs} if measured is not None else {}),
           # Graded against this library band instead of the published baseline.
           **({'band': args.band} if getattr(args, 'band', None) else {})}
    add_daily(run)
    # A concurrent retirement must not let an evaluation revive the track.
    ledger = getattr(args, 'ledger_dir', args.runs_dir.parent / 'forward_ledger')
    with timer.lifecycle_lock(ledger):
        require_active(ledger, run_track(run))
        append_json(args.runs_dir / 'history.jsonl', run)
    event(args, 'eval.completed', f'{model.__name__}: {len(all_rows)} paired targets graded.', run_id=run['id'])
    return run


def eval_live(args):
    model, digest = model_file(args.model)
    require_active(args.ledger_dir, timer.ledger_key(model_key(model.__name__, digest, args.band), args.horizon))
    warn_notes(attach_notes(args, args.model, model, digest))
    measured = bot_costs(args) if args.costs_from else None
    token = timer.resolve_token()
    end = datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc)
    against = f' · against band {args.band}' if args.band else ''
    event(args, 'eval.started', f'Replaying {model.__name__} · {args.horizon}H · {", ".join(args.assets)}{against}.',
          model_sha256=digest)
    payloads = [receipts(s, args.horizon, token, args.band) for s in args.assets]
    run = save_run(args, model, digest, payloads, end, 'REST development replay', measured)
    # Scores only: the per-row series and diagnostics are in lab_runs/history.jsonl and the Lab.
    print(json.dumps({k: v for k, v in run.items() if k != 'assets'} | {
        'by_asset': {k: v['summary'] for k, v in run['assets'].items()},
        'edge': 'unknown', 'reminder': workspace.NOT_AN_EDGE,
    }, allow_nan=False))


def forward_tick(args, model, key, digest, token):
    checked = types.SimpleNamespace(predict_live=lambda *inputs: checked_predict(model, *inputs))
    band = getattr(args, 'band', None)
    namespace, seen = timer.ledger_key(key, args.horizon), {}
    for sym in args.assets:
        status = timer.track_status(args.ledger_dir, namespace)
        if status != 'active':
            seen[sym] = {'status': status, 'at': timer.utc_now().isoformat()}
            settled = 0
            if timer.pending(args.ledger_dir, namespace, sym):
                settled = timer.settle_ledger(args.ledger_dir, key, sym, receipts(sym, args.horizon, token),
                                              horizon=args.horizon)
            print(json.dumps({'model': key, 'sha256': digest, 'asset': sym, 'horizon': args.horizon,
                              'issue': status, 'new_settlements': settled}), flush=True)
            continue
        p = receipts(sym, args.horizon, token, band)
        # Settled closes do not depend on the band, and a library band has no row for a target it did not seal.
        settled = timer.settle_ledger(args.ledger_dir, key, sym, receipts(sym, args.horizon, token) if band else p,
                                      horizon=args.horizon)
        live = timer.fetch_live(sym, token, band, args.horizon)
        status = 'no_live_band'
        if live:
            # The timer hands the model the same as-of view as replay (timer.as_of_payload).
            status, _ = timer.issue_sealed_forecast(args.ledger_dir, key, checked, sym, p, live, horizon=args.horizon,
                                                    fee_bps=args.fee_bps)
        seen[sym] = {'status': status, 'class': p.get('asset_class'), 'at': timer.utc_now().isoformat()}
        print(json.dumps({'model': key, 'sha256': digest, 'asset': sym, 'horizon': args.horizon,
                          'issue': status, 'new_settlements': settled}), flush=True)
        event(args, 'forward.tick', f'{sym} {args.horizon}H: {status}; {settled} newly settled.',
              model=key, asset=sym, horizon=args.horizon)
    return seen


def forward(args):
    model, digest = model_file(args.model)
    # A track against a library band is kept apart from the same model's track against the baseline.
    key = model_key(model.__name__, digest, args.band)
    namespace = timer.ledger_key(key, args.horizon)
    if timer.track_status(args.ledger_dir, namespace) == 'active':
        warn_notes(attach_notes(args, args.model, model, digest))
    token = timer.resolve_token()
    private_dir(args.ledger_dir)
    if namespace not in workspace.goals(args.ledger_dir):
        print(f'[goal] No finish line yet. Decide what counts as a pass before you see results: '
              f'goal set --track {namespace} --days 28 --yes', file=sys.stderr)
    alive = (args.ledger_dir, namespace, args.watch, args.interval_minutes)
    try:
        while True:
            timer.heartbeat(*alive)
            try:
                seen = forward_tick(args, model, key, digest, token)
            finally:
                # Also after a tick that failed part way: the seals it did write are still open.
                if getattr(args, 'timestamp', False) or getattr(args, 'public_record', False):
                    timestamp(args, namespace)
            timer.heartbeat(*alive, seen)
            ingest_reports(args)
            if not args.watch or (timer.track_status(args.ledger_dir, namespace) == 'deleted'
                                  and not any(timer.pending(args.ledger_dir, namespace, sym) for sym in args.assets)):
                break
            time.sleep(60 * args.interval_minutes)
    except BaseException as err:
        timer.heartbeat(*alive, ended=timer.ending(err))
        raise


def timestamp(args, namespace):
    """Have an outside authority sign the time of this track's new seals. Never stops a forward test."""
    try:
        with (args.runs_dir / 'history.jsonl').open(encoding='utf-8') as stream:
            attempts = sum(1 for _ in stream)
    except OSError:
        attempts = 0
    line = seal_timestamps.describe(seal_timestamps.stamp(
        args.ledger_dir, namespace, attempts=attempts, public=getattr(args, 'public_record', False)))
    if line:
        print(f'[timestamp] {line}', file=sys.stderr, flush=True)


def ingest_reports(args):
    """Fold every bot's new inbox lines into its chained ledger (see lab_execution)."""
    root = getattr(args, 'exec_dir', None)
    if not root or not Path(root).is_dir():
        return
    try:
        report = lab_execution.ingest(root)
    except Exception as err:  # noqa: BLE001 -- bot reports must never stop the forward clock
        event(args, 'exec.ingest_failed', f'Bot reports were not ingested: {type(err).__name__}: {err}')
        return
    for bot, counts in report.items():
        if counts['accepted'] or counts['rejected'] or counts.get('error'):
            print(json.dumps({'bot': bot, **counts}), flush=True)
            event(args, 'exec.ingested', f'{bot}: ' + (counts['error'] if counts.get('error') else
                  f'{counts["accepted"]} execution event(s) accepted, {counts["rejected"]} refused.'), bot=bot)


def execution(args):
    """exec ingest | report | verify: bot reports in, three-way reconciliation out."""
    if args.action == 'ingest':
        lines = None
        if args.file:
            source = sys.stdin if args.file == '-' else open(args.file, encoding='utf-8')
            with source:
                lines = source.read().splitlines()
        result = lab_execution.ingest(args.exec_dir, args.bot, lines)
        for bot, counts in result.items():
            event(args, 'exec.ingested', f'{bot}: ' + (counts['error'] if counts.get('error') else
                  f'{counts["accepted"]} execution event(s) accepted, {counts["rejected"]} refused.'), bot=bot)
        print(json.dumps(result))
        return 1 if any(c['rejected'] or c.get('error') for c in result.values()) else 0
    if args.action == 'verify':
        problems = [problem for bot in lab_execution.bots(args.exec_dir)
                    if (problem := lab_execution.read_ledger(Path(args.exec_dir) / bot / 'ledger.jsonl')[1])]
        for bot in lab_execution.bots(args.exec_dir):
            lab_fees.read(Path(args.exec_dir) / bot)
        print(json.dumps({'bots': lab_execution.bots(args.exec_dir), 'errors': problems}))
        return 1 if problems else 0
    state = snapshot(args.runs_dir, args.ledger_dir, inventory(args.runs_dir, args.ledger_dir, args.exec_dir),
                     executions=args.exec_dir)
    print(json.dumps({'executions': state['executions'], 'errors': state['errors']}, allow_nan=False))
    return 1 if state['errors'] else 0


def alpaca(args):
    """Read an Alpaca account's finished orders (GET only) and reconcile them like any other bot's reports."""
    seals = None
    if args.track:
        issues = args.ledger_dir / args.track / 'issues'
        if args.track not in {p.name for p in args.ledger_dir.glob('*')} or not issues.is_dir():
            raise ValueError(f'no sealed forecasts for track {args.track!r} under {args.ledger_dir}')
        seals = {json.loads(p.read_text())['sha256'] for p in issues.glob('*/*.json')}
    result = lab_alpaca.sync(args.exec_dir, args.bot, args.account, args.days, args.crypto_fee_bps,
                             fees_only=args.fees_only, seals=seals)
    if args.fees_only:
        print(json.dumps(result))
        return 0
    # A sync that found nothing is not news. Logging it would make every open dashboard reload its evidence.
    if result['accepted'] or result['rejected'] or result['activities_added'] or result.get('error'):
        event(args, 'exec.alpaca', f'{args.bot} ({result["account"]}): {result["orders"]} finished order(s), '
              f'{result["accepted"]} new event(s), {result["rejected"]} refused.', bot=args.bot)
    print(json.dumps(result))
    return 1 if result['rejected'] or result.get('error') else 0


def settle(args):
    token = timer.resolve_token()
    namespace = timer.ledger_key(args.track, args.horizon)
    for sym in args.assets:
        if not (args.ledger_dir / namespace / 'issues' / sym).is_dir():
            raise ValueError(f'No issue directory for {namespace}/{sym}')
        p = receipts(sym, args.horizon, token)
        count = timer.settle_ledger(args.ledger_dir, args.track, sym, p, horizon=args.horizon)
        event(args, 'forward.settled', f'{sym} {args.horizon}H: {count} newly settled.', model=namespace)
        print(json.dumps({'model': namespace, 'asset': sym, 'new_settlements': count}))


SHARED = {'asset', 'model', 'band', 'evidence_mode', 'target_time_utc', 'target_end_utc'}

# Sealed files are write-once, so a file whose (mtime, size) is unchanged is the file already verified. Keyed by
# path, not an LRU: a bounded LRU smaller than the ledger misses on every pass of a full scan, and a long-running
# forward clock writes tens of thousands of seals.
_VERIFIED: dict = {}
# Where each verified seal belongs, so a pass over an unchanged ledger is one lookup a file.
_PLACED: dict = {}


def verified(path, stamp, size):
    hit = _VERIFIED.get(path)
    if hit is not None and hit[0] == (stamp, size):
        return hit[1]
    # A ledger repeats the same few keys and names in every seal; share them instead of holding a copy per file.
    obj = {sys.intern(k): sys.intern(v) if k in SHARED else v for k, v in timer.verify_sealed(path).items()}
    _VERIFIED[path] = ((stamp, size), obj)
    return obj


def inventory(runs, ledger, executions=None):
    paths = [runs / 'history.jsonl', runs / 'connection.json', runs / 'events.jsonl', runs / workspace.NAMES,
             ledger / timer.LIFECYCLE]
    paths.extend(sorted((runs / 'notes').glob('*.md')))
    paths.extend(sorted((ledger / workspace.GOALS).glob('*.json')))
    for kind in ('issues', 'settlements', 'trades'):
        paths.extend(sorted(ledger.glob(f'*/{kind}/*/*.json')))
    for kind in ('.tsr', seal_timestamps.RECEIPT):
        paths.extend(sorted(ledger.glob(f'*/{seal_timestamps.FOLDER}/*{kind}')))
    if executions:
        for name in ('ledger.jsonl', 'inbox.jsonl', 'rejected.jsonl', '.inbox.offset', lab_fees.FILE,
                     'opportunities.jsonl'):
            paths.extend(sorted(Path(executions).glob(f'*/{name}')))
    return tuple((p, st.st_mtime_ns, st.st_size) for p in paths if p.is_file() for st in (p.stat(),))


def day_proof(days):
    """Day-level paired test of a forward track against the published band, pooled across its assets.

    Each UTC day is one observation (its percentage improvement in summed interval score), so a burst of hours on
    one day cannot pass for many independent wins. A rule of thumb, not a guarantee: t >= 2 over >= 10 days.
    `workspace.attempt_bar` raises that for every other model tried before this one.
    """
    diffs = [100 * (1 - model / band) for band, model in days.values() if band > 0]
    tied = sum(abs(d) < 1e-9 for d in diffs)    # kept the band all day: neither a win nor a loss
    out = {'days': len(diffs), 'days_better': sum(d >= 1e-9 for d in diffs), 'days_tied': tied,
           'mean_daily_pct': statistics.fmean(diffs) if diffs else None, 't': None}
    if len(diffs) >= 3 and statistics.stdev(diffs) > 0:
        out['t'] = statistics.fmean(diffs) / (statistics.stdev(diffs) / math.sqrt(len(diffs)))
    return out


def snapshot(runs, ledger, files, demo=False, executions=None):
    state = {'demo': demo, 'runs': [], 'connection': {}, 'events': [], 'clocks': [], 'tracks': {}, 'notes': {},
             'errors': [], 'executions': {'bots': {}, 'errors': []}, 'goals': {}, 'journal': []}
    issues, settled, traded, stamped = {}, {}, {}, {}
    lifecycle = timer.lifecycle(ledger)
    shelves = {'issues': issues, 'settlements': settled, 'trades': traded}
    for path, stamp, size in files:
        placed = _PLACED.get(path)
        if placed is not None and placed[0] == (stamp, size, ledger):
            shelves[placed[1]][placed[2]] = placed[3]
            continue
        if path in (ledger / timer.LIFECYCLE, runs / workspace.NAMES) or path.parent.name == seal_timestamps.FOLDER:
            continue
        try:
            if path.parent == ledger / workspace.GOALS:
                continue  # read and verified together below
            if path in (runs / 'history.jsonl', runs / 'events.jsonl'):
                with path.open(encoding='utf-8') as f:
                    for number, line in enumerate(f, 1):
                        try:
                            run = json.loads(line)
                            if run['schema'] != 1:
                                raise ValueError('unknown schema')
                            if path.name == 'events.jsonl':
                                state['events'].append(run)
                            else:
                                backfill_split(run)
                                add_daily(run)
                                run['track'] = run_track(run)
                                run['status'] = lifecycle['runs'].get(run['id'], 'active')
                                run['track_status'] = lifecycle['tracks'].get(run['track'], 'active')
                                if 'model_family' not in run:
                                    run['model_family'] = infer_family(str(run['model']))
                                    run['family_inferred'] = True
                                state['runs'].append(run)
                        except (ValueError, KeyError, TypeError) as err:
                            state['errors'].append(f'{path.name} line {number}: {err}')
            elif path == runs / 'connection.json':
                state['connection'] = json.loads(path.read_text(encoding='utf-8'))
            elif executions and Path(executions) in path.parents:
                continue  # listed for change detection; lab_execution.reconcile reads and verifies these
            elif path.parent == runs / 'notes':
                if size > NOTE_LIMIT:
                    raise ValueError(f'longer than {NOTE_LIMIT // 1024} KB')
                state['notes'][path.stem] = {'text': path.read_text(encoding='utf-8'), 'updated_ns': stamp}
            else:
                namespace, kind, asset, name = path.relative_to(ledger).parts
                obj = verified(path, stamp, size)
                if obj['asset'] != asset or timer.parse_utc(obj['target_time_utc']).strftime('%Y%m%dT%H.json') != name:
                    raise ValueError('receipt identity mismatch')
                if kind == 'issues':
                    h = obj.get('horizon_hours', 1)
                    if timer.ledger_key(obj['model'], h) != namespace:
                        raise ValueError('ledger namespace mismatch')
                shelves[kind][namespace, asset, name] = obj
                _PLACED[path] = ((stamp, size, ledger), kind, (namespace, asset, name), obj)
        except (OSError, KeyError, ValueError, TypeError) as err:
            state['errors'].append(f'{path.name}: {err}')
    state['journal'] = [e for e in state['events'] if e.get('event') == 'agent.note'][-30:]
    state['events'] = state['events'][-20:]
    finish = {}
    try:
        marks = {path: mark for path, *mark in files}
        finish = workspace.goals(ledger, lambda path: verified(path, *marks[path]) if path in marks else timer.verify_sealed(path))
    except (OSError, KeyError, ValueError, TypeError) as err:
        state['errors'].append(f'Finish line: {err}')
    for gone in _VERIFIED.keys() - {path for path, _, _ in files}:
        del _VERIFIED[gone]
        _PLACED.pop(gone, None)
    for key in settled.keys() - issues.keys():
        state['errors'].append(f'{"/".join(key)}: settlement without a verified issue')
    for key in traded.keys() - issues.keys():
        state['errors'].append(f'{"/".join(key)}: trade settlement without a verified issue')
    grouped, seals = defaultdict(list), {}
    for key, issue in issues.items():
        s, t = settled.get(key), traded.get(key)
        if s and (s.get('issue_sha256') != issue['sha256'] or s.get('model') != issue['model']):
            state['errors'].append(f'{"/".join(key)}: settlement does not match issue')
            s = None
        if t and (t.get('issue_sha256') != issue['sha256'] or t.get('model') != issue['model'] or 'trade' not in issue):
            state['errors'].append(f'{"/".join(key)}: trade settlement does not match issue')
            t = None
        grouped[key[:2]].append((issue, s, t))
        seals[issue['sha256']] = {'track': key[0], 'issue': issue, 'clock': t}
    judged = defaultdict(list)
    pooled = defaultdict(lambda: {'assets': 0, 'graded': [], 'days': defaultdict(lambda: [0.0, 0.0]), 'trades': [],
                                  'orders': 0, 'unsettled': 0, 'against': {}})
    for (namespace, asset), pairs in sorted(grouped.items()):
        pairs.sort(key=lambda pair: pair[0]['target_time_utc'])
        if namespace in finish:
            judged[namespace].append(pairs)
        recent, last, graded = [], None, []
        for issue, s, t in pairs:
            h = issue.get('horizon_hours', 1)
            target = timer.parse_utc(issue['target_time_utc'])
            if s and (last is None or target >= last + timer.spacing(h)):
                graded.append(s)
                last = target
        # Every settled order counts in decision order, as in replay; a fill overlapping an earlier one is left out.
        trades = exposure_filter([t for _, _, t in pairs if t])
        b = sum(s['band_score'] for s in graded)
        track = pooled[namespace]
        # The library band this track is sealed against; absent for the published baseline.
        against = {'band': pairs[-1][0]['band']} if pairs[-1][0].get('band') else {}
        track['against'] = against
        track['assets'] += 1
        track['graded'].extend(graded)
        track['trades'].extend(trades)
        track['orders'] += sum('trade' in issue for issue, _, _ in pairs)
        track['unsettled'] += sum('trade' in issue and t is None for issue, _, t in pairs)
        for s in graded:
            day = track['days'][s['target_time_utc'][:10]]
            day[0] += s['band_score']
            day[1] += s['model_score']
        if namespace not in stamped:
            stamped[namespace] = seal_timestamps.proven(ledger, namespace)
        for issue, s, t in pairs[-8:][::-1]:
            name = f"issues/{asset}/{timer.parse_utc(issue['target_time_utc']):%Y%m%dT%H}.json"
            digest, signed_at = stamped[namespace].get(name, (None, None))
            intact = digest is not None and digest == seal_timestamps.sha256((ledger / namespace / name).read_bytes())
            recent.append({'timestamped': signed_at.isoformat() if intact else None, 'hash': issue['sha256'], 'issued': issue['issued_at_utc'], 'end': issue['target_end_utc'],
                           'anchor': issue['anchor'], 'published': issue['published_band'], 'candidate': issue['candidate_band'],
                           'close': s['realized_close'] if s else None, 'backend': issue.get('backend'),
                           'trade': issue.get('trade'), 'fee_bps': issue.get('fee_bps_per_side'),
                           'trade_result': compact_trade(t) if t else None})
        state['clocks'].append({'model': namespace, 'asset': asset, 'horizon': h, 'sealed': len(pairs),
                                'status': lifecycle['tracks'].get(namespace, 'active'),
                                'settled': sum(s is not None for _, s, _ in pairs), 'graded': len(graded),
                                'vs_band_pct': 100 * (1 - sum(s['model_score'] for s in graded) / b) if b else None,
                                'coverage_pct': 100 * statistics.fmean(s['model_covered'] for s in graded) if graded else None,
                                'recent': recent, **against})
    state['goals'] = {track: {'goal': goal, 'days': workspace.goal_days(goal, judged[track], exposure_filter)}
                      for track, goal in finish.items()}
    tried = {f"{r['model']}-{r['model_sha256'][:12]}" for r in state['runs'] if 'model_sha256' in r}
    count = len(state['runs']) + len({re.sub(r'_h\d+$', '', ns) for ns in pooled} - tried)
    bar = functools.lru_cache(maxsize=None)(lambda days: workspace.attempt_bar(count, days))
    state['attempts'] = {'count': count, 'bar_t': bar(workspace.EDGE_DAYS), 'bar_t_28': bar(28)}
    today = f'{timer.utc_now():%Y-%m-%d}'
    for namespace, track in pooled.items():
        graded, band = track['graded'], sum(s['band_score'] for s in track['graded'])
        # Each day weighs the same, so one still in progress would let a few hours grant or remove a badge.
        done = {day: scores for day, scores in track['days'].items() if day < today}
        proof = day_proof(done)
        proof['bar_t'] = bar(max(proof['days'], workspace.EDGE_DAYS))
        coverage = 100 * statistics.fmean(s['model_covered'] for s in graded) if graded else None
        goal = workspace.judge(state['goals'].get(namespace), timer.utc_now(), demo)
        state['tracks'][namespace] = {
            'status': lifecycle['tracks'].get(namespace, 'active'),
            'assets': track['assets'], 'graded': len(graded),
            'vs_band_pct': 100 * (1 - sum(s['model_score'] for s in graded) / band) if band else None,
            'coverage_pct': coverage, **proof, 'verdict': verdict(proof['t'], proof['days'], proof['bar_t']),
            'last_day': max(done, default=None),
            'edge': workspace.edge('forecast', proof, coverage, goal, demo), **track['against']}
        track_state = state['tracks'][namespace]
        daily = [100 * (1 - model / b) for _, (b, model) in sorted(done.items()) if b > 0]
        track_state['freshness'] = workspace.freshness(
            daily, not demo and (track_state['edge']['earned'] or workspace.once_proven(daily, bar)))
        if stamped.get(namespace):
            state['tracks'][namespace]['timestamped'] = len(stamped[namespace])
            state['tracks'][namespace]['public'] = len(seal_timestamps.recorded(ledger, namespace))
        if track['orders']:
            strategy = trade_summary(track['trades'], pending=track['unsettled'])
            ended = trade_summary([t for t in track['trades'] if t['filled'] and t['entry_bar_utc'][:10] < today])
            strategy.update({k: ended[k] for k in ('days', 'days_positive', 'mean_daily_bps', 't')})
            strategy['bar_t'] = bar(max(strategy['days'], workspace.EDGE_DAYS))
            strategy['verdict'] = verdict(strategy['t'], strategy['days'], strategy['bar_t'])
            strategy['edge'] = workspace.edge('trading', strategy, goal=goal, demo=demo)
            nets = defaultdict(list)
            for t in track['trades']:
                if t['filled'] and not t.get('overlaps') and t['entry_bar_utc'][:10] < today:
                    nets[t['entry_bar_utc'][:10]].append(t['net_bps'])
            daily = [statistics.fmean(v) for _, v in sorted(nets.items())]
            strategy['freshness'] = workspace.freshness(
                daily, not demo and (strategy['edge']['earned'] or workspace.once_proven(daily, bar)), 'bps')
            state['tracks'][namespace]['strategy'] = strategy
    if executions:
        # What paper and live bots reported, joined to the seals above: replay -> sealed clock -> account.
        state['executions'] = lab_execution.reconcile(
            executions, seals, pnl_proof, lambda t, days: verdict(t, days, bar(max(days, workspace.EDGE_DAYS))))
        state['errors'].extend(state['executions']['errors'])
    try:
        book = workspace.names(runs)
    except (OSError, ValueError) as err:
        state['errors'].append(str(err))
        book = {}
    return workspace.identify(state, book)


def fingerprint(runs, ledger, executions=None):
    """Cheap change signal: the run files plus every ledger directory. Lab writes are atomic renames, which update
    their directory, so a few hundred stats stand in for one per sealed file between full sweeps."""
    marks = []
    try:
        marks.append((str(runs / 'notes'), (runs / 'notes').stat().st_mtime_ns))
    except OSError:
        pass  # No notes directory yet: nothing to fingerprint.
    for path in (runs / 'history.jsonl', runs / 'connection.json', runs / 'events.jsonl', runs / workspace.NAMES,
                 ledger / timer.LIFECYCLE):
        try:
            st = path.stat()
            marks.append((str(path), st.st_mtime_ns, st.st_size))
        except OSError:
            marks.append((str(path), None, None))
    stack = [ledger] + ([Path(executions)] if executions else [])
    while stack:
        directory = stack.pop()
        try:
            marks.append((str(directory), directory.stat().st_mtime_ns))
            with os.scandir(directory) as entries:
                stack.extend(Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False))
        except OSError:
            continue
    return tuple(sorted(marks, key=lambda mark: mark[0]))


def dashboard_state(state):
    """Keep retired evidence in proof and reconciliation, not in the dashboard's model pickers."""
    deleted = {key for key, track in state['tracks'].items() if track['status'] == 'deleted'}
    for run in state['runs']:
        if run['track_status'] == 'deleted':
            deleted.add(run['track'])
    deleted_ids = {r['id'] for r in state['runs'] if r['status'] == 'deleted'}
    state['runs'] = [r for r in state['runs'] if r['id'] not in deleted_ids and r['track'] not in deleted]
    state['events'] = [e for e in state['events'] if e.get('run_id') not in deleted_ids
                       and e.get('track', e.get('model')) not in deleted]
    state['clocks'] = [c for c in state['clocks'] if c['model'] not in deleted]
    state['tracks'] = {k: v for k, v in state['tracks'].items() if k not in deleted}
    state['goals'] = {k: v for k, v in state['goals'].items() if k not in deleted}
    state['names'] = {k: v for k, v in state['names'].items() if k not in deleted}
    visible = set(state['tracks']) | {r['track'] for r in state['runs']}
    for version in {workspace.version_of(k) for k in deleted} - {workspace.version_of(k) for k in visible}:
        state['notes'].pop(version, None)
    return state


class Feed:
    # The watch loop re-checks every file at least this often, so an in-place edit that leaves its directory
    # untouched is still caught.
    FULL_SWEEP_SECONDS = 30

    def __init__(self, runs, ledger, demo, executions=None):
        self.runs, self.ledger, self.demo, self.executions = runs, ledger, demo, executions
        self.revision, self.files, self.body = 0, None, json.dumps({'loading': 'Checking every sealed forecast'}).encode()
        self.packed = None   # the same body, gzipped: a Lab opened over a remote editor's tunnel loads far faster
        self.changed = threading.Condition()
        self.light = None    # the state without per-row series: the page reads those one replay at a time
        self.marks, self.swept, self.date = None, 0.0, None
        self.took = 0.0      # seconds the last rebuild needed

    def rest(self):
        """Seconds until the next look: 2 on a small ledger, up to 30 when a rebuild is slow, so a large one with clocks
        writing all day does not keep a core busy."""
        return max(2.0, min(30.0, 10 * self.took))

    def refresh(self, full=True):
        marks, started = fingerprint(self.runs, self.ledger, self.executions), time.monotonic()
        if not full and marks == self.marks and started - self.swept < self.FULL_SWEEP_SECONDS:
            return
        files = inventory(self.runs, self.ledger, self.executions)
        today = timer.utc_now().date()    # a day can end, or a finish line run out, without any file changing
        if (files, today) != (self.files, self.date):
            state = snapshot(self.runs, self.ledger, files, self.demo, self.executions)
            state = workspace.slim(dashboard_state(state))
            body = json.dumps(state, allow_nan=False).encode()
            self.light, self.files, self.date = state, files, today
            if self.body != body:
                packed = gzip.compress(body, 5)
                with self.changed:
                    self.body, self.packed = body, packed
                    self.revision += 1
                    self.changed.notify_all()
            self.took = time.monotonic() - started
        # Recorded only after a successful read, so a failed pass is retried on the next tick.
        self.marks, self.swept = marks, started


def request_host(value):
    """The host part of a Host header, lower-cased: `name:port`, `name`, `[v6]:port` or `[v6]`."""
    host = (value or '').strip().lower()
    if host.startswith('['):
        end = host.find(']')
        return host[:end + 1] if end != -1 else host
    return host.split(':')[0]


def url_key(path):
    """The secret in the dashboard's URL: a new one, or the one kept in `path` so a bookmark survives a restart."""
    if path is None:
        return secrets.token_urlsafe(24)
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as handle:
            handle.write(secrets.token_urlsafe(24))
    except FileExistsError:
        pass
    key = path.read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,64}', key):
        raise ValueError(f'{path} does not hold a URL key; delete it to get a new one')
    if os.name != 'nt' and path.stat().st_mode & 0o077:
        raise ValueError(f'{path} can be read by other users; run chmod 600 on it')
    return key


def serve(args, demo=False):
    feed = Feed(args.runs_dir, args.ledger_dir, demo, getattr(args, 'exec_dir', None))
    # Loopback only by default. The Host check exists to stop a rebinding attack from a web page
    # reaching this dashboard, so it is widened by naming hosts rather than switched off. Names are
    # compared lower-cased: browsers send the host as typed, so `--allow-hosts NAS.local` has to match
    # a request for `nas.local`.
    allowed_hosts = {'127.0.0.1', 'localhost'} | {
        h.strip().lower() for h in str(getattr(args, 'allow_hosts', '') or '').split(',') if h.strip()}
    key = url_key(getattr(args, 'url_key', None))
    base = f'/{key}/'
    read_only = getattr(args, 'read_only', False)
    wordmark = 'pricerangerai-wordmark.png'
    favicon = 'favicon.svg'
    assets = {
        base: ('text/html; charset=utf-8', (HERE / 'lab_ui.html').read_bytes().replace(
            b'data-manage="off"', b'data-manage="off"' if read_only else b'data-manage="on"', 1)),
        base + wordmark: ('image/png', (HERE / wordmark).read_bytes()),
        base + favicon: ('image/svg+xml', (HERE / favicon).read_bytes()),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_request(self, *args):
            pass  # The private, per-launch URL must not go into access logs.

        def headers_for(self, mime, size=None, encoding=None):
            self.send_response(200)
            if encoding:
                self.send_header('Content-Encoding', encoding)
            self.send_header('Content-Type', mime)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; base-uri 'none'; "
                             "form-action 'none'; frame-ancestors 'none'")
            if size is not None:
                self.send_header('Content-Length', str(size))
            self.end_headers()

        def do_POST(self):
            host = self.headers.get('Host', '')
            if self.path != base + 'manage':
                self.send_error(404)
                return
            if (read_only or request_host(host) not in allowed_hosts
                    or self.headers.get('Origin') not in (f'http://{host}', f'https://{host}')
                    or self.headers.get('X-Lab-Action') != 'manage'):
                self.send_error(403)
                return
            if self.headers.get_content_type() != 'application/json' or self.headers.get('Transfer-Encoding'):
                self.send_error(415)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2048:
                    raise ValueError('Expected a small management request')
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or data.get('confirm') is not True:
                    raise ValueError('Confirm this action')
                if data.get('action') == 'goal' and set(data) == {'action', 'confirm', 'track', 'days', 'improvement', 'measure'}:
                    result = goal(args, data['track'], data['days'], data['improvement'], data['measure'], confirm=True)
                elif data.get('action') in ('archive', 'restore', 'delete') and set(data) in (
                        {'action', 'confirm', 'run'}, {'action', 'confirm', 'track'}):
                    result = manage(args, data['action'], run_id=data.get('run'), track=data.get('track'), confirm=True)
                elif data.get('action') == 'name' and set(data) == {'action', 'confirm', 'model', 'name'}:
                    result = rename(args, data['model'], data['name'])
                else:
                    raise ValueError('Confirm one replay, track, name or finish line action')
            except (ValueError, TypeError, KeyError, OSError) as err:
                self.refuse(err)
                return
            body = json.dumps(result).encode()
            self.headers_for('application/json', len(body))
            self.wfile.write(body)

        def refuse(self, err):
            body = json.dumps({'error': str(err)}).encode()
            self.send_response(400)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def view(self, name, query):
            """Small answers computed on request, so a clock or a comparison never resends the whole evidence."""
            if feed.light is None:
                raise ValueError('Still verifying sealed files')
            if name == 'rows':
                run, asset = query.get('run'), query.get('asset')
                if not any(r['id'] == run and asset in r['assets'] for r in feed.light['runs']):
                    raise ValueError('Unknown replay in this workspace')
                return workspace.load_runs(args.runs_dir, {run})[run]['assets'][asset]['series']
            now_state = workspace.today(feed.light, args.ledger_dir, args.runs_dir)
            if name == 'today':
                return now_state
            if name == 'brief':
                return {'text': workspace.brief(feed.light, now_state)}
            if name == 'review':
                return {'text': workspace.review(feed.light, now_state, query.get('run'))}
            wanted = [query.get('a'), query.get('b')]
            if not set(wanted) <= {r['id'] for r in feed.light['runs']}:
                raise ValueError('Unknown replay in this workspace')
            found = workspace.load_runs(args.runs_dir, set(wanted))
            return workspace.compare(found[wanted[0]], found[wanted[1]], query.get('asset'))

        def do_GET(self):
            if request_host(self.headers.get('Host')) not in allowed_hosts:
                self.send_error(403)
                return
            path, _, query = self.path.partition('?')
            if path in (base + 'today', base + 'brief', base + 'review', base + 'compare', base + 'rows'):
                try:
                    body = json.dumps(self.view(path[len(base):], dict(urllib.parse.parse_qsl(query))), allow_nan=False).encode()
                except (ValueError, TypeError, KeyError, OSError) as err:
                    self.refuse(err)
                    return
                self.headers_for('application/json', len(body))
                self.wfile.write(body)
                return
            if self.path not in assets and self.path not in (base + 'state', base + 'events'):
                self.send_error(404, 'Open the private loopback URL printed by the Lab CLI')
                return
            if self.path == base + 'events':
                self.headers_for('text/event-stream')
                revision = -1
                try:
                    while True:
                        with feed.changed:
                            feed.changed.wait_for(lambda: feed.revision != revision, timeout=12)
                            current = feed.revision
                        packet = ': heartbeat\n\n' if current == revision else f'data: {current}\n\n'
                        self.wfile.write(packet.encode())
                        self.wfile.flush()
                        revision = current
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
            with feed.changed:
                mime, body, packed = *assets.get(self.path, ('application/json', feed.body)), feed.packed
            if self.path != base + 'state' or 'gzip' not in self.headers.get('Accept-Encoding', ''):
                packed = None
            body = packed or body
            self.headers_for(mime, len(body), 'gzip' if packed else None)
            self.wfile.write(body)

    stop = threading.Event()

    def watch():
        full = True    # the first pass verifies every seal while the page already says it is doing so
        while True:
            try:
                feed.refresh(full=full)
            except (OSError, ValueError, TypeError, KeyError) as err:
                # Fail visibly instead of displaying stale evidence as if verification succeeded.
                with feed.changed:
                    feed.body = json.dumps({'error': f'Unable to read Lab files: {err}'}).encode()
                    feed.files = feed.packed = None
                    feed.revision += 1
                    feed.changed.notify_all()
            full = False
            if stop.wait(feed.rest()):
                return

    class Server(ThreadingHTTPServer):
        # A browser opens the page, its assets, the event stream and a state read at once, and reconnects an
        # old tab's stream in a loop; the socketserver default backlog of 5 reset some of those connections.
        request_queue_size = 64
        daemon_threads = True    # open event streams must not hold up shutdown

    with Server((getattr(args, 'bind', '127.0.0.1'), args.port), Handler) as server:
        url = f'http://127.0.0.1:{server.server_port}{base}'
        print(f'PriceRanger Model Lab ready: {url}', flush=True)
        threading.Thread(target=watch, daemon=True).start()
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        finally:
            stop.set()


def synthetic_payload(h, count=550):
    rng = random.Random(165)
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    bars, rows, ohlcv = [], [], []
    price = 100.
    for i in range(count):
        opened = price
        price *= math.exp(rng.gauss(0, .003 if i % 96 < 64 else .01))
        stamp = (start + i * HOUR).strftime(timer.FMT)
        wick = abs(rng.gauss(0, .002))
        bars.append([stamp, price])
        ohlcv.append([stamp, opened, max(opened, price) * math.exp(wick), min(opened, price) * math.exp(-wick), price, 1.0])
        if i >= h:
            a, p = bars[-h - 1]
            w = .010 * math.sqrt(h)
            rows.append([a, bars[-1][0], p, p, p * math.exp(-w), p * math.exp(w),
                         p * math.exp(-w * .9), p * math.exp(w * .9), price, True, 'synthetic'])
    return {'asset': 'SIM', 'asset_class': 'synthetic', 'horizon_hours': h,
            'columns': ['anchor_bar_utc', 'target_bar_utc', 'anchor_close', 'anchor_close_settled',
                        'band90_lo', 'band90_hi', 'ewma90_lo', 'ewma90_hi', 'realized_close',
                        'target_bar_traded', 'band_method'], 'bar_columns': ['bar_utc', 'close'],
            'bars': bars, 'rows': rows, 'ohlcv_columns': list(timer.OHLCV_COLUMNS), 'ohlcv': ohlcv}


DEMO_MODELS = [('lab_volatility.py', 'Recent volatility'), ('lab_quantile.py', 'Regime quantiles'),
               ('lab_trend_trade.py', 'Range band + trend trade')]
QISKIT_MODELS = [DEMO_MODELS[0], ('lab_qiskit.py', 'Qiskit: direct circuit'),
                 ('lab_qiskit_hybrid.py', 'Qiskit: hybrid volatility')]


def library_payload(payload, band, shrink=0.85):
    """The demo's stand-in for GET /api/band-receipts/<ASSET>?band=<id>: the same receipts with a band `shrink` times
    as wide as the band to beat, and the baseline kept in two extra columns. Synthetic, like everything in the demo."""
    cols = payload['columns']
    a, lo, hi = (cols.index(k) for k in ('anchor_close', 'band90_lo', 'band90_hi'))
    rows = []
    for row in payload['rows']:
        half = shrink * math.log(row[hi] / row[lo]) / 2
        rows.append(row[:lo] + [row[a] * math.exp(-half), row[a] * math.exp(half)] + row[hi + 1:] + [row[lo], row[hi]])
    return dict(payload, band=band, columns=cols + ['baseline90_lo', 'baseline90_hi'], rows=rows)


DEMO_BAND = {'id': 'sim_tight', 'name': 'Tighter band (synthetic)', 'tier': 'candidate'}


def seed_demo(args):
    end = datetime(2025, 2, 1, tzinfo=timezone.utc)
    quantum = getattr(args, 'qiskit', False)
    models = QISKIT_MODELS if quantum else DEMO_MODELS
    for h in (1, 4):
        p = synthetic_payload(h)
        if h == 4 and not quantum:
            # One attempt against a library band instead of the baseline, before the others so they stay on top.
            model, digest = model_file(HERE / DEMO_MODELS[0][0])
            options = argparse.Namespace(horizon=h, warmup_days=7, points=60, runs_dir=args.runs_dir, band=DEMO_BAND['id'],
                                         note=f'{DEMO_MODELS[0][1]}, against a tighter library band')
            save_run(options, model, digest, [library_payload(p, DEMO_BAND)], end, 'Synthetic replay')
        a, t, price, _, low, high, *_ = p['rows'][-3]
        past = dict(p, bars=[bar for bar in p['bars'] if bar[0] < a], rows=[r for r in p['rows'] if r[1] < a],
                    **as_of(p, a))
        for filename, note in models:
            model, digest = model_file(HERE / filename)
            attach_notes(args, HERE / filename, model, digest)
            options = argparse.Namespace(horizon=h, warmup_days=7, points=60, note=note, runs_dir=args.runs_dir)
            save_run(options, model, digest, [p], timer.parse_utc(a) if quantum else end, 'Synthetic replay')
            if not quantum and filename != DEMO_MODELS[-1][0]:
                continue
            # Reserve the third-last target so even the standard demo's order has time to settle.
            name = f'{model.__name__}-{digest[:12]}'
            if not quantum:
                workspace.set_goal(args.ledger_dir, timer.ledger_key(name, h), {'count': 4}, days=10,
                                   measure='trades', now=timer.parse_utc(a))
            timer.issue_sealed_forecast(args.ledger_dir, name, model, 'SIM', past,
                                        {'target_utc': timer.parse_utc(t), 'anchor': price, 'band_lo': low, 'band_hi': high},
                                        now_utc=timer.parse_utc(a) + HOUR, horizon=h)
            timer.settle_ledger(args.ledger_dir, name, 'SIM', p, now_utc=end, horizon=h)
            if not quantum:
                seed_demo_executions(args, name, h, end)


def iso(bar):
    return timer.parse_utc(bar).strftime('%Y-%m-%dT%H:%M:%SZ')


def seed_demo_executions(args, track, h, now):
    """A synthetic bot that acted on the demo's sealed order, so the offline demo shows the accounts panel.
    Made up beside the synthetic clock (no venue, no order anywhere) and named so."""
    if not getattr(args, 'exec_dir', None):
        return
    key, bot = timer.ledger_key(track, h), 'synthetic-demo-bot'
    lines = []
    for issue_path in sorted((args.ledger_dir / key / 'issues' / 'SIM').glob('*.json')):
        issue = timer.verify_sealed(issue_path)
        order, trade_path = issue.get('trade'), args.ledger_dir / key / 'trades' / 'SIM' / issue_path.name
        if not order or order['side'] == 'flat' or not trade_path.exists():
            continue
        clock = json.loads(trade_path.read_text())
        side, back = ('buy', 'sell') if order['side'] == 'long' else ('sell', 'buy')
        sign, tid, at = (1 if side == 'buy' else -1), f'demo-{h}h-{issue_path.stem}', iso(issue['target_time_utc'])
        base = {'schema': lab_execution.SCHEMA, 'bot': bot, 'account': 'paper', 'venue': 'synthetic', 'asset': 'SIM'}
        entry = {**base, 'event_id': f'{tid}-o1', 'type': 'order', 'at_utc': at, 'order_id': f'{tid}-entry',
                 'trade_id': tid, 'side': side, 'role': 'entry', 'seal': issue['sha256'], 'qty': 10.0,
                 **({'kind': 'limit', 'limit_price': order['entry']} if order.get('entry') else {'kind': 'market'})}
        lines.append(entry)
        if not clock.get('filled'):
            lines.append({**base, 'event_id': f'{tid}-c1', 'type': 'cancel', 'at_utc': iso(clock['entry_bar_utc']),
                          'order_id': f'{tid}-entry', 'reason': 'not filled within the hold'})
            continue
        # A little worse than the clock on both legs, at a 25 bps fee: the gap the accounts panel exists to show.
        filled_at = timer.parse_utc(clock['entry_bar_utc']) + timedelta(minutes=2)
        exit_at = timer.parse_utc(clock['exit_bar_utc']) + timedelta(minutes=59)
        price_in, price_out = clock['entry_price'] * (1 + sign * 4e-4), clock['exit_price'] * (1 - sign * 6e-4)
        lines += [{**base, 'event_id': f'{tid}-f1', 'type': 'fill', 'at_utc': filled_at.strftime('%Y-%m-%dT%H:%M:%SZ'),
                   'order_id': f'{tid}-entry', 'qty': 10.0, 'price': price_in, 'fee': 10 * price_in * 25e-4},
                  {**base, 'event_id': f'{tid}-o2', 'type': 'order', 'at_utc': exit_at.strftime('%Y-%m-%dT%H:%M:%SZ'),
                   'order_id': f'{tid}-exit', 'trade_id': tid, 'side': back, 'role': 'exit', 'kind': 'market',
                   'qty': 10.0, 'seal': issue['sha256'], 'reason': clock['exit_reason'] if clock['exit_reason'] in
                   lab_execution.EXIT_REASONS else 'time'},
                  {**base, 'event_id': f'{tid}-f2', 'type': 'fill', 'at_utc': exit_at.strftime('%Y-%m-%dT%H:%M:%SZ'),
                   'order_id': f'{tid}-exit', 'qty': 10.0, 'price': price_out, 'fee': 10 * price_out * 25e-4}]
    if lines:
        lab_execution.ingest(args.exec_dir, bot, [json.dumps(line) for line in lines], now=now + timedelta(days=30))


def proof(args):
    """The forward evidence in a few lines: each track's day-level proof, its trades and the attempt count."""
    state = snapshot(args.runs_dir, args.ledger_dir, inventory(args.runs_dir, args.ledger_dir, args.exec_dir),
                     executions=args.exec_dir)
    print(json.dumps({'attempts': state['attempts'], 'tracks': state['tracks'], 'executions': state['executions'],
                      'errors': state['errors']}, allow_nan=False))
    return 1 if state['errors'] else 0


def load_state(args):
    return snapshot(args.runs_dir, args.ledger_dir, inventory(args.runs_dir, args.ledger_dir, args.exec_dir),
                    executions=args.exec_dir)


def goal(args, track, days, improvement, measure, confirm=False):
    """Set a finish line for a track this workspace has replayed or sealed."""
    # Use the workspace's own copy of the name: a browser's text never becomes part of a path.
    track = next((known for known in workspace_index(args)[1] if known == track), None)
    if track is None:
        raise ValueError('Unknown track in this workspace. Run eval on the model first, or use manage list')
    attempts = load_state(args)['attempts']
    if not confirm:
        return {'track': track, 'days': days, 'min_improvement': improvement, 'measure': measure,
                'bar_t': workspace.attempt_bar(attempts['count'], days), 'confirmed': False}
    result = workspace.set_goal(args.ledger_dir, track, attempts, days, improvement, measure)
    event(args, 'goal.set', f'Finish line set: {days} days, {measure}.', track=track)
    return {**result, 'confirmed': True}


def rename(args, model, text, about=None, forward=None):
    """Give a model a plain name on the page. Its file, replays and seals keep theirs."""
    if not isinstance(text, str):
        raise ValueError('A name must be text')
    known = {workspace.model_of(track) for track in workspace_index(args)[1]}
    if model not in known:
        raise ValueError('Unknown model in this workspace. Run eval on it first, or use manage list')
    if forward and forward not in workspace_index(args)[1]:
        raise ValueError('Unknown track in this workspace. Use manage list')
    old = workspace.names(args.runs_dir).get(model, {})
    saved = workspace.rename(args.runs_dir, model, text, about or old.get('about'), forward or old.get('forward'))
    return {'model': model, 'name': saved.get('name') or workspace.plain(model), **{k: v for k, v in saved.items() if k != 'name'}}


def assist(args):
    """brief, today, review, compare and goal list: the workspace as text for a person or their AI."""
    full = load_state(args)
    state = workspace.slim(dashboard_state(full))
    now_state = workspace.today(state, args.ledger_dir, args.runs_dir)
    if args.command == 'brief':
        print(json.dumps({'today': now_state, 'attempts': state['attempts'], 'journal': state['journal']}, allow_nan=False)
              if args.json else workspace.brief(state, now_state))
    elif args.command == 'today':
        print(json.dumps(now_state, allow_nan=False))
    elif args.command == 'review':
        print(workspace.review(state, now_state, args.run))
    elif args.command == 'compare':
        if not {args.run_a, args.run_b} <= {r['id'] for r in state['runs']}:
            raise ValueError('Unknown replay in this workspace. Find IDs with manage list')
        found = workspace.load_runs(args.runs_dir, {args.run_a, args.run_b})
        result = workspace.compare(found[args.run_a], found[args.run_b], args.asset)
        print(json.dumps({k: v for k, v in result.items() if k != 'points'}, allow_nan=False))
    else:
        print(json.dumps({t['track']: t['goal'] for t in now_state['tests'] if t['goal']}, allow_nan=False))


def backup(args):
    used = {}
    history = args.runs_dir / 'history.jsonl'
    if history.exists():
        with history.open(encoding='utf-8') as stream:
            for text in stream:
                run = json.loads(text)
                used[run['model_sha256']] = run['model']
    result = workspace.backup({'lab_runs': args.runs_dir, 'forward_ledger': args.ledger_dir, 'executions': args.exec_dir},
                              args.models, args.to, args.runs_dir, used)
    print(json.dumps(result))
    print('Checked. This file is not encrypted: it holds your models, results and market data. '
          'Copy it to another device, and keep it private.', file=sys.stderr)
    if result['models_not_found']:
        print(f'These replayed model versions are not in the backup: {", ".join(result["models_not_found"])}. Their files '
              'were edited since, or are in another folder: add it with --models FOLDER [FOLDER ...].', file=sys.stderr)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest='command', required=True)
    restoring = commands.add_parser('restore', help='Check a backup and unpack it into a new folder')
    restoring.add_argument('backup', type=Path)
    restoring.add_argument('--to', type=Path, required=True, help='A new or empty folder')
    for name in ('serve', 'connect', 'eval', 'forward', 'settle', 'note', 'notes', 'proof', 'exec', 'alpaca', 'manage',
                 'today', 'brief', 'review', 'compare', 'goal', 'backup', 'name'):
        p = commands.add_parser(name)
        p.add_argument('--runs-dir', type=Path, default=Path('lab_runs'))
        if name not in ('connect', 'note', 'notes'):
            p.add_argument('--ledger-dir', type=Path, default=Path('forward_ledger'))
        if name == 'manage':
            p.add_argument('action', choices=('list', 'archive', 'restore', 'delete'))
            target = p.add_mutually_exclusive_group()
            target.add_argument('--run', help='A replay ID from manage list')
            target.add_argument('--track', help='Exact track ID from manage list, including @band and _h4 or _h24 if present')
            p.add_argument('--yes', action='store_true', help='Confirm this action (otherwise preview only)')
        if name not in ('connect', 'note', 'notes', 'settle', 'manage'):
            p.add_argument('--exec-dir', type=Path, default=Path('executions'),
                           help='Paper and live bot reports, one folder per bot (see README, "Connect a bot")')
        if name == 'brief':
            p.add_argument('--json', action='store_true', help='Structured output instead of Markdown')
        if name == 'review':
            p.add_argument('--run', required=True, help='A replay ID from manage list')
        if name == 'compare':
            p.add_argument('run_a', help='A replay ID from manage list')
            p.add_argument('run_b')
            p.add_argument('--asset', help='Only this asset (default: every asset they share)')
        if name == 'goal':
            p.add_argument('action', choices=('list', 'set'))
            p.add_argument('--track', help='Exact track ID from manage list')
            p.add_argument('--days', type=int, default=28, help='Days with results before it is judged (10-365)')
            p.add_argument('--improvement', type=float, default=0.0,
                           help='Smallest pass: %% better score, or bps a trade after costs with --measure trades')
            p.add_argument('--measure', choices=('forecast', 'trades'), default='forecast')
            p.add_argument('--yes', action='store_true', help='Set it (otherwise preview only)')
        if name == 'name':
            p.add_argument('model', help='The model file name without .py, for example my_model')
            p.add_argument('text', help='What to call it on the page ("" goes back to the automatic name)')
            p.add_argument('--about', help='One plain sentence on what it does')
            p.add_argument('--forward', metavar='TRACK', help='The forward test this model became, when that runs under another name')
        if name == 'backup':
            p.add_argument('--to', type=Path, default=Path('backups'), help='Folder for the zip, ideally on another device')
            p.add_argument('--models', type=Path, nargs='+', default=[Path('.')], help='Folders holding your model .py and .md files')
        if name == 'exec':
            p.add_argument('action', choices=('ingest', 'report', 'verify'),
                           help='ingest bot reports, print the three-way reconciliation, or check every chain')
            p.add_argument('--bot', help='Only this bot (required with --file)')
            p.add_argument('--file', help='Ingest priceranger.execution.v1 lines from a file, or - for stdin')
        if name == 'alpaca':
            p.add_argument('--bot', required=True, help='Folder name under the executions directory for this account')
            p.add_argument('--account', choices=('paper', 'live'),
                           help='Default: paper, unless ALPACA_PAPER_TRADE=false')
            p.add_argument('--days', type=int, default=7, help='Look back this many days for finished orders')
            p.add_argument('--track', help="Only orders that act on this track's seals. Use it when bots share an account")
            p.add_argument('--fees-only', action='store_true',
                           help='Backfill broker activities without ingesting orders or changing the execution ledger')
            p.add_argument('--crypto-fee-bps', type=float,
                           help='Label unconfirmed crypto costs as estimates; never used for proof')
        if name == 'serve':
            p.add_argument('--read-only', action='store_true', help='Disable dashboard workspace changes')
            p.add_argument('--port', type=int, default=8765)
            p.add_argument('--url-key', type=Path, metavar='FILE',
                           help='Keep the same private URL across restarts: its key is kept in FILE, made on first use. '
                                'Delete the file for a new URL (default: a new URL on every start)')
            p.add_argument('--demo', action='store_true', help='Offline synthetic workspace (ignores both directory flags)')
            p.add_argument('--qiskit', action='store_true', help='With --demo, compare local circuit and hybrid forecasts')
            p.add_argument('--open', action='store_true', help='Open the local browser')
            p.add_argument('--bind', default='127.0.0.1',
                           help='Interface to listen on. Keep 127.0.0.1; in a container use 0.0.0.0 and publish the port '
                                "on the host's 127.0.0.1 only (the Docker image does)")
            p.add_argument('--allow-hosts', default='', metavar='HOST[,HOST...]',
                           help='Extra Host header values allowed to reach the dashboard, e.g. '
                                'nas.local,192.168.1.230. Loopback is always allowed and the check is never '
                                'disabled; the private per-launch URL is still the only credential. Only name '
                                'hosts on a network you control.')
        if name in ('eval', 'forward', 'notes'):
            p.add_argument('--model', type=Path, required=True)
        if name in ('eval', 'forward', 'settle'):
            p.add_argument('--assets', type=symbols, default=['BTC'])
            p.add_argument('--horizon', type=int, choices=timer.HORIZONS, default=4,
                           help='Hours: 1, 4, or 24 for stocks (one 4pm New York close to the next)')
        if name in ('eval', 'forward'):
            p.add_argument('--band', type=timer.band_id, help='Build against a band from PriceRanger\'s library '
                           '(GET /api/band-library) instead of the published baseline, e.g. pulse_qr. Its band '
                           'is the one to beat; a forward track against it is kept apart as MODEL@BAND')
            p.add_argument('--fee-bps', type=float, help='Cost per side for trades the model returns (default: 25 '
                           'for crypto, 2 otherwise); sealed with each forward trade')
        if name == 'eval':
            p.add_argument('--end', required=True, help='Exclusive UTC target date, YYYY-MM-DD')
            p.add_argument('--points', type=int, default=48, help='Most recent non-overlapping targets per asset')
            p.add_argument('--warmup-days', type=int, default=14)
            p.add_argument('--note', default='')
            p.add_argument('--costs-from', metavar='BOT',
                           help='Replay each asset at the cost per side this bot actually paid (fees, slippage and '
                                f'timing on its sealed round trips) once it has {MIN_COST_TRADES}; never below the '
                                'default or --fee-bps. Reads --exec-dir and --ledger-dir')
        if name == 'forward':
            p.add_argument('--watch', action='store_true', help='Repeat with this frozen entry file until stopped')
            p.add_argument('--interval-minutes', type=int, default=15)
            p.add_argument('--timestamp', action='store_true', help='Have an outside authority sign the time of each '
                           'new seal, so others need not trust your clock. Sends only a hash (see seal_timestamps.py)')
            p.add_argument('--public-record', action='store_true', help='--timestamp, and also post each hash to a public '
                           'log (Sigstore) under one key for this ledger. Entries are permanent: nobody can remove one')
        if name == 'note':
            p.add_argument('message', help='Add a non-sensitive editor/agent milestone to the activity feed')
        if name == 'settle':
            p.add_argument('--track', required=True, help='Model ID from forward output, without the _h4 or _h24 suffix')
    args = cli.parse_args(argv)
    if args.command == 'serve' and args.qiskit and not args.demo:
        cli.error('--qiskit requires --demo; use --model for eval and forward')
    if getattr(args, 'fee_bps', None) is not None and not (math.isfinite(args.fee_bps) and args.fee_bps >= 0):
        cli.error('Use a non-negative --fee-bps')
    def tracked(command):
        complete = False
        try:
            command(args)
            complete = True
        finally:
            if not complete:
                event(args, args.command + '.interrupted', 'Run did not finish. See the CLI error; no result was inferred.')

    if args.command == 'eval':
        if args.points < 1 or args.warmup_days < 1 or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', args.end):
            cli.error('Use positive --points/--warmup-days and YYYY-MM-DD for --end')
        tracked(eval_live)
    elif args.command == 'connect':
        return connect(args)
    elif args.command == 'notes':
        return notes(args)
    elif args.command == 'proof':
        return proof(args)
    elif args.command in ('today', 'brief', 'review', 'compare', 'goal', 'backup', 'restore'):
        try:
            if args.command == 'backup':
                backup(args)
            elif args.command == 'restore':
                print(json.dumps(workspace.restore(args.backup, args.to)))
            elif args.command == 'goal' and args.action == 'set':
                print(json.dumps(goal(args, args.track, args.days, args.improvement, args.measure, confirm=args.yes)))
                if not args.yes:
                    print('Preview only. Repeat with --yes to set it.', file=sys.stderr)
            else:
                assist(args)
        except (ValueError, TypeError, KeyError, OSError, zipfile.BadZipFile) as err:
            return cli.error(str(err))
    elif args.command == 'name':
        try:
            print(json.dumps(rename(args, args.model, args.text, args.about, args.forward)))
        except (ValueError, OSError) as err:
            return cli.error(str(err))
    elif args.command == 'manage':
        try:
            result = manage(args, args.action, run_id=args.run, track=args.track, confirm=args.yes)
        except (ValueError, TypeError, KeyError, OSError) as err:
            return cli.error(str(err))
        print(json.dumps(result, indent=2))
        if args.action != 'list' and not args.yes:
            print('Preview only. Repeat with --yes to confirm.', file=sys.stderr)
    elif args.command in ('exec', 'alpaca'):
        if args.command == 'exec' and args.file and not args.bot:
            cli.error('--file needs --bot')
        if args.command == 'alpaca' and args.days < 1:
            cli.error('Use a positive --days')
        try:
            return execution(args) if args.command == 'exec' else alpaca(args)
        except (ValueError, RuntimeError, OSError) as err:
            # A refused report, a broken chain or a missing key is the member's to fix: say so in one line.
            print(f'{args.command}: {err}', file=sys.stderr)
            return 2
    elif args.command == 'forward':
        if args.interval_minutes < 1:
            cli.error('Use a positive --interval-minutes')
        tracked(forward)
    elif args.command == 'note':
        event(args, 'agent.note', args.message)
    elif args.command == 'settle':
        if not re.fullmatch(r'[\w-][\w.-]*(?:@[a-z][a-z0-9_]{1,31})?', args.track):
            cli.error('Use a ledger model ID, not a path')
        tracked(settle)
    elif args.demo:
        with tempfile.TemporaryDirectory(prefix='priceranger-demo-') as tmp:
            args.runs_dir, args.ledger_dir = Path(tmp) / 'lab_runs', Path(tmp) / 'forward_ledger'
            args.exec_dir = Path(tmp) / 'executions'
            seed_demo(args)
            serve(args, demo=True)
    else:
        serve(args)
    return 0


if __name__ == '__main__':
    os.umask(0o077)
    # `docker stop` and service managers send SIGTERM: exit the way Ctrl-C does instead of being killed mid-wait.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
