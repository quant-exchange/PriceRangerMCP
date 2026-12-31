#!/usr/bin/env python3
"""Start a sealed forward-grading clock against PriceRanger's live 1h or 4h band.

How the clock works:
  1. Uses your personal PriceRanger token to read the live upcoming +1h or +4h
     band and anchor from PriceRanger MCP (``get_range_forecast``) and the
     90-day settled training receipts from REST (``/api/band-receipts/<ASSET>``
     or ``?horizon=4``).
  2. Runs your chosen model (``tree``, ``neural``, or any Python file exposing
     ``predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc)``).
  3. Seals the prediction to disk with a SHA-256 checksum strictly BEFORE the
     issuance window closes (never backdates and never overwrites an existing seal).
  4. Automatically settles past sealed predictions once their realized closes
     appear in ``/api/band-receipts/<ASSET>`` and prints your forward scorecard
     against the published persistence band and the 88-92% coverage gate.
  5. If the model also returns a ``trade`` (long/short/flat, optional limit
     entry, take-profit and stop), seals it with the band and settles it after
     costs on the hourly bars that open after the seal (``ohlcv`` in the receipts).
  6. With ``--timestamp``, asks an outside authority to sign the time each forecast was sealed, so others need not
     trust your clock (see ``seal_timestamps.py``). It sends only a hash.

Usage:
    export PRICERANGER_TOKEN="pr_..."
    python3 starter_forward_timer.py --model tree --assets BTC,ETH,SOL
    python3 starter_forward_timer.py --model tree --assets BTC,ETH,SOL --horizon 4 --watch
    python3 starter_forward_timer.py --model neural --assets BTC,ETH,SOL --watch
    python3 starter_forward_timer.py --model ./my_llm_model.py --assets NVDA,SPY --horizon 4 --watch
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_URL = os.environ.get('PRICERANGER_API_URL', 'https://priceranger.ai').rstrip('/')
MCP_URL = os.environ.get('PRICERANGER_MCP_URL', 'https://priceranger.ai/mcp')
TOKEN_ENV_VARS = ('PRICERANGER_TOKEN', 'PRICERANGER_API_TOKEN', 'PRICERANGER_MCP_TOKEN')
DAY = 24                       # the daily stock range: one 4pm New York close to the next, one bar a trading day
HORIZONS = (1, 4, DAY)
BASELINE_BAND = 'baseline'     # the published band; every other id is a band from /api/band-library
BAND_ID = re.compile(r'[a-z][a-z0-9_]{1,31}')
FMT = '%Y-%m-%d %H:%M:%S'
ALPHA = 0.10
CUTOFF_BUFFER_SECONDS = 60
TRADE_SIDES = ('long', 'short', 'flat')
OHLCV_COLUMNS = ['bar_utc', 'open', 'high', 'low', 'close', 'volume']
# Cost per side when none is chosen: a retail taker fee on crypto, about half a spread on stocks and metals.
DEFAULT_FEE_BPS = {'crypto': 25.0}
OTHER_FEE_BPS = 2.0


def bars_held(horizon: int) -> int:
    """How many of the payload's bars one forecast spans: hourly bars, or one daily bar."""
    return 1 if horizon == DAY else horizon


def spacing(horizon: int) -> timedelta:
    """How far apart two targets must be not to overlap. Two daily closes are 21 hours apart around a half day."""
    return timedelta(hours=20 if horizon == DAY else horizon)


def default_fee_bps(asset_class: str | None) -> float:
    return DEFAULT_FEE_BPS.get(asset_class or '', OTHER_FEE_BPS)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_utc(stamp: str) -> datetime:
    cleaned = stamp.strip().replace('T', ' ').replace('Z', '').split('+')[0]
    return datetime.strptime(cleaned[:19], FMT).replace(tzinfo=timezone.utc)


def canonical_sha256(record: dict) -> str:
    payload = {k: v for k, v in record.items() if k != 'sha256'}
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def seal(record: dict) -> dict:
    return {**record, 'sha256': canonical_sha256(record)}


def verify_sealed(path: Path) -> dict:
    data = json.loads(path.read_text())
    expected = canonical_sha256(data)
    if data.get('sha256') != expected:
        raise ValueError(f'Tampered or corrupted seal in {path.name}')
    return data


def interval_score(lo: float, hi: float, y: float, anchor: float) -> float:
    miss = (lo - y) if y < lo else (y - hi) if y > hi else 0.0
    return ((hi - lo) + (2.0 / ALPHA) * miss) / anchor * 100.0


def check_trade(trade, anchor: float) -> dict:
    """The optional order a model returns beside its band, normalised. Raises ValueError for an invalid order.

    {'side': 'long' | 'short' | 'flat', 'entry': limit price or None for market,
     'take_profit': price or None, 'stop': price or None,
     'roll_until': 'YYYY-MM-DD HH:00:00' UTC, optional: hold a fill until then instead of `hold_bars`, its take-profit
                   moving to the one in each later seal on the asset. The entry still works for `hold_bars` only.}
    A flat order may carry a take_profit too: it opens nothing and only moves the sell of a trade being held.
    """
    if not isinstance(trade, dict) or trade.get('side') not in TRADE_SIDES:
        raise ValueError(f'trade must be a dict with side in {TRADE_SIDES}')
    out = {'side': trade['side']}
    if out['side'] == 'flat' and trade.get('take_profit') is None:
        return out
    for key in ('take_profit',) if out['side'] == 'flat' else ('entry', 'take_profit', 'stop'):
        value = trade.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not math.isfinite(value) or value <= 0):
            raise ValueError(f'trade {key} must be a positive finite price or None')
        out[key] = None if value is None else float(value)
    if out['side'] == 'flat':
        return out
    if trade.get('roll_until') is not None:
        if not isinstance(trade['roll_until'], str) or not trade['roll_until'].endswith(':00:00') or out['take_profit'] is None:
            raise ValueError('trade roll_until must be a UTC hour, YYYY-MM-DD HH:00:00, beside a take_profit')
        out['roll_until'] = parse_utc(trade['roll_until']).strftime(FMT)
    sign, ref = (1 if out['side'] == 'long' else -1), out['entry'] or float(anchor)
    if out['take_profit'] is not None and sign * (out['take_profit'] - ref) <= 0:
        raise ValueError('trade take_profit must be on the profit side of the entry')
    if out['stop'] is not None and sign * (ref - out['stop']) <= 0:
        raise ValueError('trade stop must be on the loss side of the entry')
    return out


def settle_trade(trade: dict, ohlcv: list, decided_at: datetime, hold_bars: int, fee_bps: float,
                 rolls=()) -> dict | None:
    """Settle one order on the first `hold_bars` traded hourly bars that open after it was decided; None until
    they have all settled, or when the payload no longer reaches back to the decision.

    A market order fills at the first of those bars' open; a limit fills when a bar trades through it, at the
    open if the bar opens beyond it. A bar that opens through the stop or take-profit exits at its open. When one
    bar touches both, the stop counts. A take-profit cannot fill in a bar where a limit entry filled after the
    open, because the order of prices inside that bar is unknown. Otherwise the position exits at the last bar's
    close.

    With `roll_until`, a fill is held to the last bar before that time. `rolls` lists (decided_at, take_profit) for
    the later seals on the asset, oldest first; each bar uses the newest one decided before it opened.
    """
    if trade['side'] == 'flat':
        return {'side': 'flat', 'filled': False, 'exit_reason': 'flat', 'gross_bps': 0.0, 'net_bps': 0.0,
                'fee_bps_per_side': fee_bps}
    # Receipts hold a rolling window: once the bars right after the decision have aged out, the first bar left is
    # not the order's bar.
    if not ohlcv or parse_utc(ohlcv[0][0]) > decided_at:
        return None
    after = [b for b in ohlcv if parse_utc(b[0]) > decided_at]
    window = after[:hold_bars]
    if len(window) < hold_bars:
        return None
    end = parse_utc(trade['roll_until']) if trade.get('roll_until') else None
    entry_bars = len(window)
    if end is not None:
        if parse_utc(after[-1][0]) + timedelta(hours=1) < end:
            return None
        window = [b for b in after if parse_utc(b[0]) < end] or window
    sign = 1 if trade['side'] == 'long' else -1
    limit, tp, stop = trade.get('entry'), trade.get('take_profit'), trade.get('stop')
    entry = exit_price = entry_bar = exit_bar = None
    reason = 'unfilled'
    for i, (stamp, o, h, low, _c, *_) in enumerate(window):
        if end is not None:
            if entry is None and i >= entry_bars:
                window = window[:entry_bars]
                break
            tp = next((price for at, price in reversed(rolls) if at < parse_utc(stamp)), tp)
        favourable, adverse = (h, low) if sign > 0 else (low, h)
        whole_bar = entry is not None
        if entry is None:
            if limit is None:
                entry, whole_bar = o, True
            elif sign * (adverse - limit) <= 0:
                whole_bar = sign * (o - limit) <= 0
                entry = o if whole_bar else limit
            else:
                continue
            entry_bar = stamp
        if stop is not None and whole_bar and sign * (o - stop) <= 0:
            exit_price, reason = o, 'stop'
        elif tp is not None and whole_bar and sign * (o - tp) >= 0:
            exit_price, reason = o, 'take_profit'
        elif stop is not None and sign * (adverse - stop) <= 0:
            exit_price, reason = stop, 'stop'
        elif tp is not None and whole_bar and sign * (favourable - tp) >= 0:
            exit_price, reason = tp, 'take_profit'
        if exit_price is not None:
            exit_bar = stamp
            break
    if entry is not None and exit_price is None:
        exit_price, reason, exit_bar = window[-1][4], 'time', window[-1][0]
    gross = 0.0 if entry is None else sign * (exit_price / entry - 1.0) * 1e4
    return {'side': trade['side'], 'filled': entry is not None, 'entry_bar_utc': entry_bar or window[0][0],
            'entry_price': entry, 'exit_bar_utc': exit_bar, 'exit_price': exit_price, 'exit_reason': reason,
            'gross_bps': gross, 'net_bps': gross - 2.0 * fee_bps if entry is not None else 0.0,
            'drift_bps': (window[-1][4] / window[0][1] - 1.0) * 1e4, 'fee_bps_per_side': fee_bps}


def roll_prices(issues: list[dict]) -> list[tuple]:
    """(decided_at, side, take_profit) of each sealed order that can move a held trade's sell, oldest first."""
    orders = [(parse_utc(i['issued_at_utc']), i['trade']) for i in issues if isinstance(i.get('trade'), dict)]
    return sorted((at, t['side'], t['take_profit']) for at, t in orders if t.get('take_profit') is not None)


def rolls_after(trade: dict, decided_at: datetime, moves: list[tuple]) -> list[tuple]:
    end = parse_utc(trade['roll_until'])
    return [(at, price) for at, side, price in moves if decided_at < at < end and side in ('flat', trade['side'])]


def resolve_token(explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    for name in TOKEN_ENV_VARS:
        value = os.environ.get(name, '').strip()
        if value:
            return value
    raise SystemExit(
        'Missing PriceRanger token. Log in at https://priceranger.ai/settings, '
        'mint a personal token, and run: export PRICERANGER_TOKEN="your_token"'
    )


def load_model_module(model_arg: str):
    here = Path(__file__).resolve().parent
    aliases = {
        'tree': here / 'starter_tree_model.py',
        'neural': here / 'starter_neural_model.py',
    }
    path = aliases.get(model_arg, Path(model_arg))
    if not path.exists():
        raise SystemExit(f'Model script not found: {path}')
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f'Unable to load Python module from {path}')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not callable(getattr(mod, 'predict_live', None)):
        raise SystemExit(f'{path.name} must define predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc)')
    return path.stem, mod


def band_id(value: str | None) -> str | None:
    """A band from PriceRanger's library to grade against, or None for the published baseline (the default)."""
    value = (value or '').strip()
    if value in ('', BASELINE_BAND):
        return None
    if not BAND_ID.fullmatch(value):
        raise argparse.ArgumentTypeError('Expected a band id from /api/band-library, e.g. pulse_qr')
    return value


def fetch_receipts(asset: str, token: str, base_url: str = API_URL, horizon: int = 1, band: str | None = None) -> dict:
    """The asset's receipts. With `band`, that library band is the band to beat (band90_lo/band90_hi) and the
    baseline moves to baseline90_lo/baseline90_hi; only targets the band sealed are returned."""
    query = '&'.join(part for part in ('' if int(horizon) == 1 else f'horizon={int(horizon)}',
                                       f'band={band}' if band else '') if part)
    url = f'{base_url}/api/band-receipts/{asset.upper()}' + (f'?{query}' if query else '')
    req = urllib.request.Request(
        url,
        headers={
            'Accept': 'application/json',
            'Authorization': f'Bearer {token}',
            'User-Agent': 'priceranger-forward-timer/1',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        detail = err.read().decode(errors='replace')[:300]
        raise SystemExit(f'GET {url} returned HTTP {err.code}: {detail}') from None


def _extract_horizon_live(range_payload: dict, horizon: int = 1) -> dict | None:
    if not range_payload or not range_payload.get('available'):
        return None
    want = int(horizon)
    horizons = range_payload.get('horizons') or []
    row = next((h for h in horizons if int(h.get('horizon', 0)) == want), None)
    if not row:
        return None
    anchor = float(row.get('forecast') or range_payload.get('forecast_center') or 0.0)
    lo, hi = float(row.get('band_low') or 0.0), float(row.get('band_high') or 0.0)
    target = row.get('target_time')
    if not (target and 0.0 < lo < anchor < hi):
        return None
    return {
        'horizon': want,
        'target_utc': parse_utc(target),
        'anchor': anchor,
        'band_lo': lo,
        'band_hi': hi,
        'made_at': range_payload.get('made_at'),
    }


def _extract_h1_live(range_payload: dict) -> dict | None:
    return _extract_horizon_live(range_payload, horizon=1)


def _mcp_call_stdlib(mcp_url: str, token: str, tool_name: str, arguments: dict) -> dict:
    """Minimal Streamable-HTTP JSON-RPC MCP client using only the Python standard library."""
    headers = {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
        'Accept': 'application/json, text/event-stream',
        'User-Agent': 'priceranger-forward-timer/1',
    }

    def post(body: dict, session_id: str | None = None) -> tuple[dict, str | None]:
        req_headers = dict(headers)
        if session_id:
            req_headers['mcp-session-id'] = session_id
        req = urllib.request.Request(mcp_url, data=json.dumps(body).encode('utf-8'), headers=req_headers, method='POST')
        with urllib.request.urlopen(req, timeout=45) as resp:
            sid = resp.headers.get('mcp-session-id') or session_id
            raw = resp.read().decode('utf-8')
        if raw.lstrip().startswith('{'):
            return json.loads(raw), sid
        # Streamable HTTP SSE format: find the last JSON data line.
        last_obj = None
        for line in raw.splitlines():
            if line.startswith('data:'):
                chunk = line[5:].strip()
                if chunk.startswith('{'):
                    last_obj = json.loads(chunk)
        if last_obj is None:
            raise RuntimeError(f'Unexpected MCP response: {raw[:200]}')
        return last_obj, sid

    _, sid = post({
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'initialize',
        'params': {
            'protocolVersion': '2025-03-26',
            'capabilities': {},
            'clientInfo': {'name': 'priceranger-forward-timer', 'version': '1.0'},
        },
    })
    res, _ = post({
        'jsonrpc': '2.0',
        'id': 2,
        'method': 'tools/call',
        'params': {'name': tool_name, 'arguments': arguments},
    }, session_id=sid)
    if 'error' in res:
        raise RuntimeError(f"MCP error: {res['error']}")
    content = (res.get('result') or {}).get('content') or []
    if not content:
        return {}
    return json.loads(content[0].get('text', '{}'))


def fetch_live_horizon_mcp(asset: str, token: str, horizon: int = 1, mcp_url: str = MCP_URL) -> dict | None:
    """Fetch the live upcoming +1h or +4h band via PriceRanger MCP (fastmcp if installed, else stdlib)."""
    try:
        from fastmcp import Client
        from fastmcp.client.transports import StreamableHttpTransport

        async def _call():
            transport = StreamableHttpTransport(url=mcp_url, headers={'Authorization': f'Bearer {token}'})
            async with Client(transport) as client:
                raw = await client.call_tool('get_range_forecast', {'asset': asset.upper()})
                return json.loads(raw.content[0].text)

        payload = asyncio.run(_call())
    except ImportError:
        payload = _mcp_call_stdlib(mcp_url, token, 'get_range_forecast', {'asset': asset.upper()})
    return _extract_horizon_live(payload, horizon=horizon)


def fetch_live_h1_mcp(asset: str, token: str, mcp_url: str = MCP_URL) -> dict | None:
    return fetch_live_horizon_mcp(asset, token, horizon=1, mcp_url=mcp_url)


def fetch_live(asset: str, token: str, band: str | None, horizon: int = 1, base_url: str = API_URL,
               mcp_url: str = MCP_URL) -> dict | None:
    """The band a seal is made against: a library band or the daily range from REST, else the baseline from MCP."""
    if band or horizon == DAY:
        return fetch_live_band(asset, token, band or BASELINE_BAND, horizon=horizon, base_url=base_url)
    return fetch_live_horizon_mcp(asset, token, horizon=horizon, mcp_url=mcp_url)


def fetch_live_band(asset: str, token: str, band: str, horizon: int = 1, base_url: str = API_URL) -> dict | None:
    """A library band's sealed row for the hour in progress (GET /api/band-live): what a forward seal against that
    band is graded on. None until the band has been sealed for this hour; it follows the baseline by some minutes."""
    url = f'{base_url}/api/band-live/{asset.upper()}?band={band}&horizon={int(horizon)}'
    req = urllib.request.Request(url, headers={'Accept': 'application/json', 'Authorization': f'Bearer {token}',
                                               'User-Agent': 'priceranger-forward-timer/1'})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            row = json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        raise SystemExit(f'GET {url} returned HTTP {err.code}: {err.read().decode(errors="replace")[:300]}') from None
    anchor, lo, hi = (float(row.get(key) or 0.0) for key in ('anchor', 'band_lo', 'band_hi'))
    if (row.get('band') or {}).get('id') != band or not (row.get('target_bar_utc') and 0.0 < lo < anchor < hi):
        return None
    return {'horizon': int(horizon), 'target_utc': parse_utc(row['target_bar_utc']), 'anchor': anchor,
            'band_lo': lo, 'band_hi': hi, 'made_at': row.get('issued_at_utc'), 'band': None if band == BASELINE_BAND else band,
            **({'anchor_utc': parse_utc(row['anchor_bar_utc'])} if row.get('anchor_bar_utc') else {})}


def ledger_key(model_name: str, horizon: int = 1) -> str:
    return model_name if int(horizon) == 1 else f'{model_name}_h{int(horizon)}'


LIFECYCLE = '.lab-lifecycle.json'


def lifecycle(ledger_dir: Path) -> dict:
    """Shared by the Lab dashboard, CLI and standalone timer. Invalid state must not restart a clock."""
    try:
        state = json.loads((ledger_dir / LIFECYCLE).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'runs': {}, 'tracks': {}}
    if not isinstance(state, dict) or set(state) != {'runs', 'tracks'} or not all(
        isinstance(items, dict) and all(v in ('archived', 'deleted') for v in items.values())
        for items in state.values()
    ):
        raise ValueError('Invalid Lab lifecycle file; refusing to assume tracks are active')
    return state


def track_status(ledger_dir: Path, key: str) -> str:
    return lifecycle(ledger_dir)['tracks'].get(key, 'active')


@contextmanager
def lifecycle_lock(ledger_dir: Path):
    """Serialize lifecycle updates with the final seal/replay write, never with model inference."""
    ledger_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ledger_dir / '.lab-lifecycle.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def pending(ledger_dir: Path, key: str, asset: str) -> bool:
    """An outstanding forecast or trade still needs settlement, even on a stopped track."""
    root = ledger_dir / key
    for path in (root / 'issues' / asset).glob('*.json'):
        if not (root / 'settlements' / asset / path.name).exists():
            return True
        if not (root / 'trades' / asset / path.name).exists() and 'trade' in verify_sealed(path):
            return True
    return False


HEARTBEATS = '.heartbeats'


def heartbeats(ledger_dir: Path) -> dict:
    """Each forward test's last sign of life. Unreadable files are ignored: they only inform a status label."""
    out = {}
    for path in sorted((ledger_dir / HEARTBEATS).glob('*.json')):
        try:
            beat = json.loads(path.read_text(encoding='utf-8'))
            datetime.fromisoformat(beat['at'])
            if beat['track'] == path.stem:
                out[path.stem] = beat
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def heartbeat(ledger_dir: Path, key: str, watch: bool, interval_minutes: int, assets: dict | None = None,
              ended: str | None = None) -> None:
    """Record that a forward runner is alive, or why it ended, so a stopped test can be told from a closed market.
    Never raises: a status file must not stop a forecast from being sealed."""
    try:
        previous, now = heartbeats(ledger_dir).get(key, {}), utc_now().isoformat()
        beat = {'track': key, 'at': now, 'watch': bool(watch), 'interval_minutes': int(interval_minutes),
                'assets': {**previous.get('assets', {}), **(assets or {})},
                'ended': {'at': now, 'reason': ended[:300]} if ended else None}
        path = ledger_dir / HEARTBEATS / f'{key}.json'
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_name(f'.{key}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(beat), encoding='utf-8')
        os.replace(tmp, path)
    except (OSError, ValueError, TypeError, AttributeError) as err:
        print(f'  heartbeat not saved: {err}')


STOPPED_BY_YOU = 'You stopped it.'


def ending(err: BaseException) -> str:
    return STOPPED_BY_YOU if isinstance(err, KeyboardInterrupt) else f'{type(err).__name__}: {err}'


def as_of_payload(payload: dict, cutoff: str, decided_at: str | None = None) -> dict:
    """What a model may see for the anchor bar that opens at `cutoff` (a UTC bar-start string): receipt rows whose
    target is earlier, and close and OHLCV bars that opened earlier. `eval` and both forward runners hand a model this
    same view, so the anchor's own (possibly revised) bar and anything later never reach it. `decided_at_utc`, when
    given, is when the order is decided: it trades the first `horizon_hours` bars that open after it.

    A daily bar is final at the close the forecast is made on, so at a daily horizon the anchor's own day is included."""
    ti = payload['columns'].index('target_bar_utc')
    if payload.get('horizon_hours') == DAY:
        cutoff += '~'       # sorts after the stamp itself
    view = {k: payload[k] for k in ('asset', 'asset_class', 'columns', 'horizon_hours', 'bar_columns', 'band') if k in payload}
    view['rows'] = [list(r) for r in payload.get('rows', []) if r[ti] < cutoff]
    view['bars'] = [list(b) for b in payload.get('bars', []) if b[0] < cutoff]
    if 'ohlcv' in payload:
        view['ohlcv_columns'] = list(payload['ohlcv_columns'])
        view['ohlcv'] = [list(b) for b in payload['ohlcv'] if b[0] < cutoff]
    if decided_at is not None:
        view['decided_at_utc'] = decided_at
    return view


def issue_sealed_forecast(
    ledger_dir: Path,
    model_name: str,
    model_mod,
    asset: str,
    receipts_payload: dict,
    live_h1: dict,
    now_utc: datetime | None = None,
    horizon: int | None = None,
    fee_bps: float | None = None,
) -> tuple[str, Path | None]:
    """Seal one forward prediction strictly before its issuance deadline. Never overwrites.

    A `trade` the model returns beside its band is sealed in the same record, with the cost per side it will be
    settled at (``fee_bps``, else the asset class default).
    """
    now = now_utc or utc_now()
    h = max(1, int(horizon if horizon is not None else live_h1.get('horizon') or receipts_payload.get('horizon_hours') or 1))
    target_utc: datetime = live_h1['target_utc']
    target_end = target_utc + timedelta(hours=1)
    # Seal within the first hour after the anchor bar closes (well before a multi-hour outcome prints), or two for a day.
    anchor_utc = live_h1.get('anchor_utc') or target_utc - timedelta(hours=h)
    seal_deadline = anchor_utc + timedelta(hours=3 if h == DAY else 2) - timedelta(seconds=CUTOFF_BUFFER_SECONDS)
    if now >= seal_deadline:
        return 'skipped_past_cutoff', None

    key = ledger_key(model_name, h)
    status = track_status(ledger_dir, key)
    if status != 'active':
        return status, None
    out_dir = ledger_dir / key / 'issues' / asset.upper()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = target_utc.strftime('%Y%m%dT%H')
    path = out_dir / f'{stamp}.json'
    if path.exists():
        verify_sealed(path)
        return 'already_sealed', path

    view = as_of_payload(receipts_payload, anchor_utc.strftime(FMT), now.strftime(FMT))
    pred = model_mod.predict_live(
        view,
        live_h1['anchor'],
        live_h1['band_lo'],
        live_h1['band_hi'],
        target_utc,
    )
    lo, hi = float(pred['lo']), float(pred['hi'])
    if not (0.0 < lo < live_h1['anchor'] < hi):
        raise ValueError(f'Model returned invalid band [{lo}, {hi}] around anchor {live_h1["anchor"]}')
    trade = None if pred.get('trade') is None else check_trade(pred['trade'], live_h1['anchor'])

    issued_at = now_utc or utc_now()
    if issued_at >= seal_deadline:
        return 'skipped_missed_deadline', None

    record = {
        'schema_version': 1,
        'evidence_mode': f'prospective_{h}h_local',
        'horizon_hours': h,
        'model': model_name,
        'asset': asset.upper(),
        'target_time_utc': target_utc.strftime(FMT),
        'target_end_utc': target_end.strftime(FMT),
        'issued_at_utc': issued_at.isoformat(),
        'anchor': live_h1['anchor'],
        'published_band': [live_h1['band_lo'], live_h1['band_hi']],
        'candidate_band': [lo, hi],
        'multiplier': float(pred.get('multiplier', 1.0)),
        'backend': str(pred.get('backend', model_name)),
        'train_rows': int(pred.get('train_rows', 0)),
        # What the harness handed the model, measured here; train_rows above is the model's own report.
        'inputs': {'rows': len(view['rows']), 'bars': len(view['bars']), 'ohlcv': len(view.get('ohlcv') or [])},
    }
    if live_h1.get('band'):
        # `published_band` is then that library band, not the baseline. Baseline seals carry no `band`.
        record['band'] = str(live_h1['band'])
    if trade is not None:
        cost = default_fee_bps(receipts_payload.get('asset_class')) if fee_bps is None else float(fee_bps)
        if not math.isfinite(cost) or cost < 0:
            raise ValueError('fee_bps must be a non-negative number')
        record.update(trade=trade, fee_bps_per_side=cost, hold_bars=bars_held(h))
    record = seal(record)
    with lifecycle_lock(ledger_dir):
        status = track_status(ledger_dir, key)
        if status != 'active':
            return status, None
        if now_utc is None and utc_now() >= seal_deadline:
            return 'skipped_missed_deadline', None
        # Write-once exclusive creation so a sealed forecast can never be silently replaced.
        with open(path, 'x', encoding='utf-8') as fh:
            fh.write(json.dumps(record, indent=2, sort_keys=True) + '\n')
    return 'sealed', path


def settle_ledger(
    ledger_dir: Path,
    model_name: str,
    asset: str,
    receipts_payload: dict,
    now_utc: datetime | None = None,
    horizon: int | None = None,
) -> int:
    """Grade all sealed issues whose realized close now appears in /api/band-receipts, and settle their sealed
    trades once the bars they trade in have settled. Returns how many new sealed records were written."""
    now = now_utc or utc_now()
    h = max(1, int(horizon if horizon is not None else receipts_payload.get('horizon_hours') or 1))
    key = ledger_key(model_name, h)
    cols = receipts_payload['columns']
    settled_by_target = {}
    for values in receipts_payload.get('rows', []):
        row = dict(zip(cols, values))
        if row.get('target_bar_traded'):
            settled_by_target[row['target_bar_utc']] = row

    issues_dir = ledger_dir / key / 'issues' / asset.upper()
    settlements_dir = ledger_dir / key / 'settlements' / asset.upper()
    if not issues_dir.exists():
        return 0
    settlements_dir.mkdir(parents=True, exist_ok=True)

    newly_settled = 0
    for issue_path in sorted(issues_dir.glob('*.json')):
        settle_path = settlements_dir / issue_path.name
        if settle_path.exists():
            verify_sealed(settle_path)
            continue
        issue = verify_sealed(issue_path)
        target_key = issue['target_time_utc']
        receipt = settled_by_target.get(target_key)
        if receipt is None:
            continue
        y = float(receipt['realized_close'])
        anchor = float(issue['anchor'])
        lo, hi = float(issue['candidate_band'][0]), float(issue['candidate_band'][1])
        blo, bhi = float(issue['published_band'][0]), float(issue['published_band'][1])
        record = seal({
            'schema_version': 1,
            'issue_sha256': issue['sha256'],
            'model': model_name,
            'asset': asset.upper(),
            'target_time_utc': target_key,
            'settled_at_utc': now.isoformat(),
            'anchor': anchor,
            'realized_close': y,
            'model_score': interval_score(lo, hi, y, anchor),
            'band_score': interval_score(blo, bhi, y, anchor),
            'model_covered': int(lo <= y <= hi),
            'band_covered': int(blo <= y <= bhi),
        })
        with open(settle_path, 'x', encoding='utf-8') as fh:
            fh.write(json.dumps(record, indent=2, sort_keys=True) + '\n')
        newly_settled += 1
    return newly_settled + settle_trades(ledger_dir, model_name, asset, receipts_payload, now_utc=now, horizon=h)


def settle_trades(
    ledger_dir: Path,
    model_name: str,
    asset: str,
    receipts_payload: dict,
    now_utc: datetime | None = None,
    horizon: int | None = None,
) -> int:
    """Settle each sealed trade on the payload's hourly OHLCV bars (see settle_trade). Write-once, like grades."""
    if receipts_payload.get('ohlcv_columns') != OHLCV_COLUMNS or not receipts_payload.get('ohlcv'):
        return 0
    now = now_utc or utc_now()
    h = max(1, int(horizon if horizon is not None else receipts_payload.get('horizon_hours') or 1))
    key = ledger_key(model_name, h)
    issues_dir = ledger_dir / key / 'issues' / asset.upper()
    trades_dir = ledger_dir / key / 'trades' / asset.upper()
    if not issues_dir.exists():
        return 0
    bars = sorted(receipts_payload['ohlcv'], key=lambda b: b[0])
    newly, moves = 0, None
    for issue_path in sorted(issues_dir.glob('*.json')):
        out = trades_dir / issue_path.name
        if out.exists():
            continue
        issue = json.loads(issue_path.read_text())
        if not isinstance(issue.get('trade'), dict):
            continue
        issue, rolls = verify_sealed(issue_path), ()
        if issue['trade'].get('roll_until'):
            if moves is None:
                moves = roll_prices([verify_sealed(p) for p in issues_dir.glob('*.json')])
            rolls = rolls_after(issue['trade'], parse_utc(issue['issued_at_utc']), moves)
        result = settle_trade(issue['trade'], bars, parse_utc(issue['issued_at_utc']), int(issue['hold_bars']),
                              float(issue['fee_bps_per_side']), rolls)
        if result is None:
            continue
        record = seal({'schema_version': 1, 'issue_sha256': issue['sha256'], 'model': model_name,
                       'asset': asset.upper(), 'target_time_utc': issue['target_time_utc'],
                       'settled_at_utc': now.isoformat(), **result})
        trades_dir.mkdir(parents=True, exist_ok=True)
        with open(out, 'x', encoding='utf-8') as fh:
            fh.write(json.dumps(record, indent=2, sort_keys=True) + '\n')
        newly += 1
    return newly


def print_scorecard(ledger_dir: Path, model_name: str, assets: list[str], horizon: int = 1) -> None:
    key = ledger_key(model_name, horizon)
    print(f"\nForward Clock Scorecard — model={model_name} horizon={horizon}h (ledger: {ledger_dir / key})")
    print(f"{'Asset':<7} {'Sealed':>6} {'Settled':>7} {'Band IS':>8} {'Model IS':>9} {'vs Band':>8} {'Cov':>7} {'88-92% Gate':>12}")
    print('-' * 72)
    all_rows = []
    for sym in assets:
        issues = list((ledger_dir / key / 'issues' / sym).glob('*.json'))
        settles = [verify_sealed(p) for p in sorted((ledger_dir / key / 'settlements' / sym).glob('*.json'))]
        all_rows.extend(settles)
        if not settles:
            print(f"{sym:<7} {len(issues):>6} {0:>7} {'collecting...':>44}")
            continue
        b = statistics.fmean(r['band_score'] for r in settles)
        m = statistics.fmean(r['model_score'] for r in settles)
        cov = 100.0 * statistics.fmean(r['model_covered'] for r in settles)
        gate = 'PASS' if 88.0 <= cov <= 92.0 else 'WATCH' if len(settles) < 24 else 'MISS'
        print(f"{sym:<7} {len(issues):>6} {len(settles):>7} {b:>8.3f} {m:>9.3f} {100.0*(1.0-m/b):>+7.2f}% {cov:>6.1f}% {gate:>12}")
    if all_rows:
        b = statistics.fmean(r['band_score'] for r in all_rows)
        m = statistics.fmean(r['model_score'] for r in all_rows)
        cov = 100.0 * statistics.fmean(r['model_covered'] for r in all_rows)
        print('-' * 72)
        print(f"{'TOTAL':<14} {len(all_rows):>7} {b:>8.3f} {m:>9.3f} {100.0*(1.0-m/b):>+7.2f}% {cov:>6.1f}%")
    trades = [verify_sealed(p) for sym in assets for p in sorted((ledger_dir / key / 'trades' / sym).glob('*.json'))]
    filled = [t for t in trades if t['filled']]
    if trades:
        print(f"\nTrades: {len(trades)} settled orders, {len(filled)} filled"
              + (f", {100.0 * statistics.fmean(t['net_bps'] > 0 for t in filled):.0f}% winners, mean "
                 f"{statistics.fmean(t['net_bps'] for t in filled):+.1f} bps a trade after costs; market drift in "
                 f"those windows {statistics.fmean(t['drift_bps'] for t in filled):+.1f} bps" if filled else '')
              + '. Overlapping orders are all listed here; the Model Lab grades non-overlapping ones by day.')


def run_cycle(args, model_name: str, model_mod, assets: list[str], token: str) -> dict:
    """One tick over every asset. Returns what happened to each, for the heartbeat."""
    h, seen = int(args.horizon), {}
    key = ledger_key(model_name, h)
    print(f"\n[{utc_now().strftime('%Y-%m-%d %H:%M:%S UTC')}] Running {h}h forward-clock tick for {', '.join(assets)}")
    for sym in assets:
        status = track_status(args.ledger_dir, key)
        if status != 'active':
            seen[sym] = {'status': status, 'at': utc_now().isoformat()}
            print(f'  {sym}: {key} is {status}; no new seals')
            if pending(args.ledger_dir, key, sym):
                rows = fetch_receipts(sym, token, base_url=args.api_url, horizon=h)
                settle_ledger(args.ledger_dir, model_name, sym, rows, horizon=h)
            continue
        band = getattr(args, 'band', None)
        receipts = fetch_receipts(sym, token, base_url=args.api_url, horizon=h, band=band)
        live = fetch_live(sym, token, band, h, args.api_url, args.mcp_url)
        if live is None:
            status = 'no_live_band'
            print(f'  {sym}: live +{h}h band unavailable (outside session hours or near close)')
        else:
            status, path = issue_sealed_forecast(args.ledger_dir, model_name, model_mod, sym, receipts, live, horizon=h,
                                                 fee_bps=getattr(args, 'fee_bps', None))
            target_s = live['target_utc'].strftime('%Y-%m-%d %H:00Z')
            print(f'  {sym} {target_s} (+{h}h): {status}' + (f' ({path.name})' if path else ''))
        seen[sym] = {'status': status, 'class': receipts.get('asset_class'), 'at': utc_now().isoformat()}
        # Settled closes do not depend on the band, and a library band has no row for a target it did not seal.
        settled_rows = fetch_receipts(sym, token, base_url=args.api_url, horizon=h) if band else receipts
        newly = settle_ledger(args.ledger_dir, model_name, sym, settled_rows, horizon=h)
        if newly:
            print(f'  {sym}: settled {newly} sealed +{h}h forecast(s)')
    print_scorecard(args.ledger_dir, model_name, assets, horizon=h)
    return seen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Sealed 1h, 4h or daily forward-grading timer against PriceRanger.')
    parser.add_argument('--model', default='tree', help='tree, neural, or path to your own Python model script')
    parser.add_argument('--assets', default='BTC,ETH,SOL', help='Comma-separated symbols to run forward')
    parser.add_argument('--horizon', type=int, choices=HORIZONS, default=1, help='Forecast horizon in hours: 1, 4, or 24 for '
                        'stocks (one 4pm New York close to the next; run it between 4:25pm and 6pm New York)')
    parser.add_argument('--ledger-dir', type=Path, default=Path('./forward_ledger'), help='Where SHA-256 sealed receipts are saved')
    parser.add_argument('--watch', action='store_true', help='Keep running every --interval-minutes (default: one tick)')
    parser.add_argument('--interval-minutes', type=int, default=15, help='Polling cadence in --watch mode')
    parser.add_argument('--fee-bps', type=float, help='Cost per side for trades your model returns (default: 25 '
                        'for crypto, 2 otherwise); sealed with each trade')
    parser.add_argument('--band', type=band_id, help='Grade against a band from /api/band-library instead of the '
                        'published baseline, e.g. pulse_qr; its forward track is kept apart as MODEL@BAND')
    parser.add_argument('--timestamp', action='store_true', help='Have an outside authority sign the time of each new '
                        'seal (sends only a hash; needs seal_timestamps.py beside this file)')
    parser.add_argument('--public-record', action='store_true', help='--timestamp, and also post each hash to a public '
                        'log (Sigstore) under one key for this ledger. Entries are permanent: nobody can remove one')
    parser.add_argument('--token', help='Personal PriceRanger token (prefer PRICERANGER_TOKEN env var)')
    parser.add_argument('--api-url', default=API_URL)
    parser.add_argument('--mcp-url', default=MCP_URL)
    args = parser.parse_args(argv)

    args.timestamp = args.timestamp or args.public_record
    if args.timestamp:
        import seal_timestamps
    token = resolve_token(args.token)
    model_name, model_mod = load_model_module(args.model)
    if args.band:
        model_name = f'{model_name}@{args.band}'
    assets = [a.strip().upper() for a in args.assets.split(',') if a.strip()]

    key, interval = ledger_key(model_name, args.horizon), max(1, args.interval_minutes)
    try:
        while True:
            heartbeat(args.ledger_dir, key, args.watch, interval)
            try:
                seen = run_cycle(args, model_name, model_mod, assets, token)
            finally:
                # Also after a cycle that failed part way: the seals it did write are still open.
                line = seal_timestamps.describe(seal_timestamps.stamp(
                    args.ledger_dir, key, public=args.public_record)) if args.timestamp else None
                if line:
                    print(f'  {line}')
            heartbeat(args.ledger_dir, key, args.watch, interval, seen)
            if not args.watch or (track_status(args.ledger_dir, key) == 'deleted'
                                  and not any(pending(args.ledger_dir, key, sym) for sym in assets)):
                break
            print(f'\nSleeping {args.interval_minutes} min until next check (Ctrl+C to stop)...')
            time.sleep(max(60, args.interval_minutes * 60))
    except BaseException as err:
        heartbeat(args.ledger_dir, key, args.watch, interval, ended=ending(err))
        raise
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
