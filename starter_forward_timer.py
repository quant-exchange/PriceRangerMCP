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
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_URL = os.environ.get('PRICERANGER_API_URL', 'https://priceranger.ai').rstrip('/')
MCP_URL = os.environ.get('PRICERANGER_MCP_URL', 'https://priceranger.ai/mcp')
TOKEN_ENV_VARS = ('PRICERANGER_TOKEN', 'PRICERANGER_API_TOKEN', 'PRICERANGER_MCP_TOKEN')
FMT = '%Y-%m-%d %H:%M:%S'
ALPHA = 0.10
CUTOFF_BUFFER_SECONDS = 60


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


def fetch_receipts(asset: str, token: str, base_url: str = API_URL, horizon: int = 1) -> dict:
    suffix = '' if int(horizon) == 1 else f'?horizon={int(horizon)}'
    url = f'{base_url}/api/band-receipts/{asset.upper()}{suffix}'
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


def ledger_key(model_name: str, horizon: int = 1) -> str:
    return model_name if int(horizon) == 1 else f'{model_name}_h{int(horizon)}'


def issue_sealed_forecast(
    ledger_dir: Path,
    model_name: str,
    model_mod,
    asset: str,
    receipts_payload: dict,
    live_h1: dict,
    now_utc: datetime | None = None,
    horizon: int | None = None,
) -> tuple[str, Path | None]:
    """Seal one forward prediction strictly before its issuance deadline. Never overwrites."""
    now = now_utc or utc_now()
    h = max(1, int(horizon if horizon is not None else live_h1.get('horizon') or receipts_payload.get('horizon_hours') or 1))
    target_utc: datetime = live_h1['target_utc']
    target_end = target_utc + timedelta(hours=1)
    # Seal within the first hour after the anchor bar closes (well before a multi-hour outcome prints).
    seal_deadline = target_utc - timedelta(hours=h - 1) + timedelta(hours=1) - timedelta(seconds=CUTOFF_BUFFER_SECONDS)
    if now >= seal_deadline:
        return 'skipped_past_cutoff', None

    key = ledger_key(model_name, h)
    out_dir = ledger_dir / key / 'issues' / asset.upper()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = target_utc.strftime('%Y%m%dT%H')
    path = out_dir / f'{stamp}.json'
    if path.exists():
        verify_sealed(path)
        return 'already_sealed', path

    pred = model_mod.predict_live(
        receipts_payload,
        live_h1['anchor'],
        live_h1['band_lo'],
        live_h1['band_hi'],
        target_utc,
    )
    lo, hi = float(pred['lo']), float(pred['hi'])
    if not (0.0 < lo < live_h1['anchor'] < hi):
        raise ValueError(f'Model returned invalid band [{lo}, {hi}] around anchor {live_h1["anchor"]}')

    issued_at = now_utc or utc_now()
    if issued_at >= seal_deadline:
        return 'skipped_missed_deadline', None

    record = seal({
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
    })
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
    """Grade all sealed issues whose realized close now appears in /api/band-receipts."""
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
    return newly_settled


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


def run_cycle(args, model_name: str, model_mod, assets: list[str], token: str) -> None:
    h = int(args.horizon)
    print(f"\n[{utc_now().strftime('%Y-%m-%d %H:%M:%S UTC')}] Running {h}h forward-clock tick for {', '.join(assets)}")
    for sym in assets:
        receipts = fetch_receipts(sym, token, base_url=args.api_url, horizon=h)
        live = fetch_live_horizon_mcp(sym, token, horizon=h, mcp_url=args.mcp_url)
        if live is None:
            print(f'  {sym}: live +{h}h band unavailable (outside session hours or near close)')
        else:
            status, path = issue_sealed_forecast(args.ledger_dir, model_name, model_mod, sym, receipts, live, horizon=h)
            target_s = live['target_utc'].strftime('%Y-%m-%d %H:00Z')
            print(f'  {sym} {target_s} (+{h}h): {status}' + (f' ({path.name})' if path else ''))
        newly = settle_ledger(args.ledger_dir, model_name, sym, receipts, horizon=h)
        if newly:
            print(f'  {sym}: settled {newly} sealed +{h}h forecast(s)')
    print_scorecard(args.ledger_dir, model_name, assets, horizon=h)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Sealed 1h or 4h forward-grading timer against PriceRanger.')
    parser.add_argument('--model', default='tree', help='tree, neural, or path to your own Python model script')
    parser.add_argument('--assets', default='BTC,ETH,SOL', help='Comma-separated symbols to run forward')
    parser.add_argument('--horizon', type=int, choices=(1, 4), default=1, help='Forecast horizon in hours (1 or 4)')
    parser.add_argument('--ledger-dir', type=Path, default=Path('./forward_ledger'), help='Where SHA-256 sealed receipts are saved')
    parser.add_argument('--watch', action='store_true', help='Keep running every --interval-minutes (default: one tick)')
    parser.add_argument('--interval-minutes', type=int, default=15, help='Polling cadence in --watch mode')
    parser.add_argument('--token', help='Personal PriceRanger token (prefer PRICERANGER_TOKEN env var)')
    parser.add_argument('--api-url', default=API_URL)
    parser.add_argument('--mcp-url', default=MCP_URL)
    args = parser.parse_args(argv)

    token = resolve_token(args.token)
    model_name, model_mod = load_model_module(args.model)
    assets = [a.strip().upper() for a in args.assets.split(',') if a.strip()]

    while True:
        run_cycle(args, model_name, model_mod, assets, token)
        if not args.watch:
            break
        print(f'\nSleeping {args.interval_minutes} min until next check (Ctrl+C to stop)...')
        time.sleep(max(60, args.interval_minutes * 60))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
