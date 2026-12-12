#!/usr/bin/env python3
"""Starter neural-network model for PriceRanger 1-hour and 4-hour 90% price bands.

Pure-NumPy 2-layer quantile MLP (12 -> 16 tanh -> 1) trained with Adam on the
exact 90% pinball loss for the log width multiplier relative to PriceRanger's
published persistence band. Zero PyTorch or GPU dependencies — runs in a few
seconds on any laptop so you (or your LLM) can inspect every line and iterate.

Multi-hour horizons (--horizon 4) use strictly causal features at or before
each forecast's anchor bar and evaluate on non-overlapping blocks spaced at
least horizon hours apart.

Also exposes ``predict_live(...)`` so ``starter_forward_timer.py`` can run this
neural net forward on live 1h or 4h closes without editing a line.

Usage:
    export PRICERANGER_TOKEN="pr_..."
    python3 starter_neural_model.py --assets BTC,ETH,SOL
    python3 starter_neural_model.py --assets BTC,ETH,SOL --horizon 4
    python3 starter_neural_model.py --assets NVDA,AAPL,SPY --hidden 24 --epochs 180

Dependencies:
    pip install numpy
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import statistics
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

API_URL = os.environ.get('PRICERANGER_API_URL', 'https://priceranger.ai').rstrip('/')
TOKEN_ENV_VARS = ('PRICERANGER_TOKEN', 'PRICERANGER_API_TOKEN', 'PRICERANGER_MCP_TOKEN')
FMT = '%Y-%m-%d %H:%M:%S'
NY = ZoneInfo('America/New_York')
ALPHA = 0.10
QUANTILE = 1.0 - ALPHA
Z90 = 1.6448536269514722
EWMA_LAMBDA = 0.94
MIN_LOG_MULT, MAX_LOG_MULT = math.log(0.35), math.log(3.0)
MIN_TRAIN_ROWS = 120
REFIT_EVERY_DAYS = 7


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


def fetch_json(url: str, token: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            'Accept': 'application/json',
            'Authorization': f'Bearer {token}',
            'User-Agent': 'priceranger-starter-neural/1',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        detail = err.read().decode(errors='replace')[:300]
        raise SystemExit(f'GET {url} returned HTTP {err.code}: {detail}') from None


def fetch_receipts(assets: list[str], token: str, base_url: str = API_URL, horizon: int = 1) -> list[dict]:
    suffix = '' if int(horizon) == 1 else f'?horizon={int(horizon)}'
    return [fetch_json(f'{base_url}/api/band-receipts/{sym.upper()}{suffix}', token) for sym in assets]


def load_receipts_dir(directory: Path, assets: list[str] | None = None) -> list[dict]:
    wanted = {a.upper() for a in assets} if assets else None
    out = []
    for path in sorted(directory.glob('*.json')):
        data = json.loads(path.read_text())
        if isinstance(data, dict) and data.get('rows') and data.get('asset'):
            if wanted is None or data['asset'].upper() in wanted:
                out.append(data)
    return out


def interval_score(lo: float, hi: float, y: float, anchor: float) -> float:
    """Winkler 90% interval score in percent of anchor. Lower is better."""
    miss = (lo - y) if y < lo else (y - hi) if y > hi else 0.0
    return ((hi - lo) + (2.0 / ALPHA) * miss) / anchor * 100.0


def _parse_utc(stamp: str) -> datetime:
    cleaned = stamp.strip().replace('T', ' ').replace('Z', '').split('+')[0]
    return datetime.strptime(cleaned[:19], FMT).replace(tzinfo=timezone.utc)


def _ewma_sigma(log_returns: list[float]) -> float | None:
    if len(log_returns) < 24:
        return None
    seed = log_returns[: min(60, len(log_returns))]
    mean = sum(seed) / len(seed)
    var = sum((r - mean) ** 2 for r in seed) / len(seed)
    for r in log_returns[len(seed):]:
        var = EWMA_LAMBDA * var + (1.0 - EWMA_LAMBDA) * r * r
    return math.sqrt(max(var, 1e-12))


def build_feature_vector(
    bar_stamps: list[datetime],
    bar_closes: list[float],
    anchor: float,
    band_lo: float,
    band_hi: float,
    target_utc: datetime,
    asset_class: str,
    horizon: int = 1,
    anchor_utc: datetime | None = None,
) -> list[float] | None:
    """Strictly causal features using only settled bars at or before the forecast anchor bar."""
    if not (0.0 < band_lo < anchor < band_hi):
        return None
    band_hw = 0.5 * math.log(band_hi / band_lo)
    if band_hw <= 1e-8:
        return None

    cutoff = anchor_utc if anchor_utc is not None else (target_utc - timedelta(hours=int(horizon)))
    idx = bisect.bisect_right(bar_stamps, cutoff)
    closes = bar_closes[:idx]
    if len(closes) < 30:
        return None

    log_rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0 and closes[i] > 0]
    if len(log_rets) < 24:
        return None

    sigma_ewma = _ewma_sigma(log_rets)
    if sigma_ewma is None or sigma_ewma <= 1e-10:
        return None
    sigma_h = sigma_ewma * math.sqrt(max(1, int(horizon)))

    def rv_ratio(window: int) -> float:
        tail = log_rets[-min(window, len(log_rets)):]
        rv = math.sqrt(max(sum(r * r for r in tail) / len(tail), 1e-12))
        return math.log(rv / sigma_ewma)

    ny_local = target_utc.astimezone(NY)
    hour_angle = 2.0 * math.pi * ny_local.hour / 24.0
    dow_angle = 2.0 * math.pi * ny_local.weekday() / 7.0
    is_open = 1.0 if (asset_class == 'stock' and ny_local.hour == 9) else 0.0

    return [
        math.log(band_hw),
        math.log((Z90 * sigma_h) / band_hw),
        rv_ratio(6),
        rv_ratio(24),
        rv_ratio(168),
        abs(log_rets[-1]) / sigma_ewma,
        abs(log_rets[-2]) / sigma_ewma,
        abs(log_rets[-3]) / sigma_ewma,
        math.sin(hour_angle),
        math.cos(hour_angle),
        math.sin(dow_angle),
        is_open,
    ]


def extract_dataset(payload: dict) -> list[dict]:
    cols = payload['columns']
    asset_class = payload.get('asset_class') or 'unknown'
    horizon = max(1, int(payload.get('horizon_hours') or 1))
    bars_raw = sorted((_parse_utc(ts), float(c)) for ts, c in (payload.get('bars') or []))
    bar_stamps = [t for t, _ in bars_raw]
    bar_closes = [c for _, c in bars_raw]

    dataset = []
    for values in payload.get('rows', []):
        row = dict(zip(cols, values))
        if not row.get('target_bar_traded'):
            continue
        target_utc = _parse_utc(row['target_bar_utc'])
        anchor_utc = _parse_utc(row['anchor_bar_utc']) if row.get('anchor_bar_utc') else (target_utc - timedelta(hours=horizon))
        anchor = float(row['anchor_close'])
        lo, hi = float(row['band90_lo']), float(row['band90_hi'])
        y = float(row['realized_close'])
        if not (0.0 < lo < anchor < hi and y > 0.0):
            continue
        feats = build_feature_vector(
            bar_stamps, bar_closes, anchor, lo, hi, target_utc, asset_class,
            horizon=horizon, anchor_utc=anchor_utc,
        )
        if feats is None:
            continue
        band_hw = 0.5 * math.log(hi / lo)
        ratio = max(1e-4, abs(math.log(y / anchor)) / band_hw)
        dataset.append({
            'asset': payload['asset'],
            'asset_class': asset_class,
            'horizon': horizon,
            'anchor_utc': anchor_utc,
            'target_utc': target_utc,
            'anchor': anchor,
            'band_lo': lo,
            'band_hi': hi,
            'band_hw': band_hw,
            'y': y,
            'x': feats,
            'target_ratio': ratio,
        })
    dataset.sort(key=lambda r: r['target_utc'])
    return dataset


class QuantileMLP:
    """Compact 2-layer tanh neural network trained on 90% quantile pinball loss."""

    def __init__(self, in_dim: int, hidden: int = 16, seed: int = 42):
        rng = np.random.default_rng(seed)
        self.w1 = rng.normal(0.0, math.sqrt(1.0 / in_dim), size=(in_dim, hidden))
        self.b1 = np.zeros(hidden, dtype=np.float64)
        self.w2 = rng.normal(0.0, 0.05, size=(hidden, 1))
        self.b2 = np.zeros(1, dtype=np.float64)
        self.mean = np.zeros(in_dim, dtype=np.float64)
        self.std = np.ones(in_dim, dtype=np.float64)

    def fit(self, X_raw: np.ndarray, y_ratio: np.ndarray, epochs: int = 160, lr: float = 0.015, l2: float = 5e-3) -> 'QuantileMLP':
        # Training-only standardization so validation/future features never leak scale.
        self.mean = X_raw.mean(axis=0)
        self.std = np.maximum(X_raw.std(axis=0), 1e-6)
        X = np.clip((X_raw - self.mean) / self.std, -6.0, 6.0)
        y = y_ratio.reshape(-1, 1)

        # Initialize output bias at the empirical 90% log-multiplier so epoch 0 starts near calibration.
        q90 = float(np.quantile(y_ratio, QUANTILE))
        self.b2 = np.array([math.log(min(3.0, max(0.35, q90)))], dtype=np.float64)

        params = [self.w1, self.b1, self.w2, self.b2]
        m = [np.zeros_like(p) for p in params]
        v = [np.zeros_like(p) for p in params]
        beta1, beta2, eps = 0.9, 0.999, 1e-8
        n = float(len(X))

        for step in range(1, epochs + 1):
            z1 = X @ self.w1 + self.b1
            h1 = np.tanh(z1)
            log_mult = np.clip(h1 @ self.w2 + self.b2, MIN_LOG_MULT, MAX_LOG_MULT)
            pred_ratio = np.exp(log_mult)

            # Pinball loss derivative w.r.t. pred_ratio: (1 - tau) when pred > y, -tau when pred < y.
            err = y - pred_ratio
            d_pred = np.where(err > 0.0, -QUANTILE, 1.0 - QUANTILE) / n
            d_log = d_pred * pred_ratio  # chain rule through exp(log_mult)

            gw2 = h1.T @ d_log + l2 * self.w2
            gb2 = d_log.sum(axis=0)
            dh1 = (d_log @ self.w2.T) * (1.0 - h1 * h1)
            gw1 = X.T @ dh1 + l2 * self.w1
            gb1 = dh1.sum(axis=0)

            for i, (p, g) in enumerate(zip(params, (gw1, gb1, gw2, gb2))):
                m[i] = beta1 * m[i] + (1.0 - beta1) * g
                v[i] = beta2 * v[i] + (1.0 - beta2) * (g * g)
                m_hat = m[i] / (1.0 - beta1 ** step)
                v_hat = v[i] / (1.0 - beta2 ** step)
                p -= lr * m_hat / (np.sqrt(v_hat) + eps)

        return self

    def predict_multiplier(self, features: list[float]) -> float:
        x = np.clip((np.asarray(features, dtype=np.float64) - self.mean) / self.std, -6.0, 6.0)
        h1 = np.tanh(x @ self.w1 + self.b1)
        log_mult = float(np.clip((h1 @ self.w2 + self.b2)[0], MIN_LOG_MULT, MAX_LOG_MULT))
        return math.exp(log_mult)


def predict_band(model: QuantileMLP, features: list[float], anchor: float, band_lo: float, band_hi: float) -> tuple[float, float, float]:
    band_hw = 0.5 * math.log(band_hi / band_lo)
    mult = model.predict_multiplier(features)
    q = min(0.80, max(1e-6, band_hw * mult))
    return anchor * math.exp(-q), anchor * math.exp(q), mult


def predict_live(
    receipts_payload: dict,
    live_anchor: float,
    live_band_lo: float,
    live_band_hi: float,
    target_time_utc: datetime,
    hidden: int = 16,
    epochs: int = 160,
    horizon: int | None = None,
) -> dict:
    """Train causally on settled receipts and return a live 90% band for target_time_utc."""
    h = max(1, int(horizon if horizon is not None else (receipts_payload.get('horizon_hours') or 1)))
    anchor_bar = target_time_utc - timedelta(hours=h)
    dataset = extract_dataset(receipts_payload)
    train = [r for r in dataset if r['target_utc'] + timedelta(hours=1) <= anchor_bar + timedelta(hours=1)]
    if len(train) < MIN_TRAIN_ROWS:
        return {
            'lo': live_band_lo,
            'hi': live_band_hi,
            'multiplier': 1.0,
            'backend': 'fallback_published_band',
            'train_rows': len(train),
        }

    bars_raw = sorted((_parse_utc(ts), float(c)) for ts, c in (receipts_payload.get('bars') or []))
    if not bars_raw or bars_raw[-1][0] < anchor_bar:
        bars_raw.append((anchor_bar, live_anchor))
    bar_stamps = [t for t, _ in bars_raw]
    bar_closes = [c for _, c in bars_raw]

    feats = build_feature_vector(
        bar_stamps, bar_closes, live_anchor, live_band_lo, live_band_hi,
        target_time_utc, receipts_payload.get('asset_class') or 'unknown',
        horizon=h, anchor_utc=anchor_bar,
    )
    if feats is None:
        return {
            'lo': live_band_lo,
            'hi': live_band_hi,
            'multiplier': 1.0,
            'backend': 'fallback_published_band',
            'train_rows': len(train),
        }

    X = np.asarray([r['x'] for r in train], dtype=np.float64)
    y = np.asarray([r['target_ratio'] for r in train], dtype=np.float64)
    model = QuantileMLP(in_dim=X.shape[1], hidden=hidden).fit(X, y, epochs=epochs)
    lo, hi, mult = predict_band(model, feats, live_anchor, live_band_lo, live_band_hi)
    return {
        'lo': lo,
        'hi': hi,
        'multiplier': mult,
        'backend': f'numpy_mlp_{hidden}h',
        'train_rows': len(train),
    }


def walk_forward_eval(payload: dict, hidden: int = 16, epochs: int = 160, warmup_days: int = 14) -> dict | None:
    dataset = extract_dataset(payload)
    if len(dataset) < MIN_TRAIN_ROWS + 24:
        return None

    horizon = max(1, int(payload.get('horizon_hours') or 1))
    start_eval = dataset[0]['target_utc'] + timedelta(days=warmup_days)
    model, last_fit, last_eval_target = None, None, None
    scored = []

    for row in dataset:
        if row['target_utc'] < start_eval:
            continue
        if horizon > 1 and last_eval_target is not None and row['target_utc'] < last_eval_target + timedelta(hours=horizon):
            continue
        if model is None or (row['target_utc'] - last_fit) >= timedelta(days=REFIT_EVERY_DAYS):
            train = [r for r in dataset if r['target_utc'] + timedelta(hours=1) <= row['anchor_utc']]
            if len(train) < MIN_TRAIN_ROWS:
                continue
            X = np.asarray([r['x'] for r in train], dtype=np.float64)
            y = np.asarray([r['target_ratio'] for r in train], dtype=np.float64)
            model = QuantileMLP(in_dim=X.shape[1], hidden=hidden).fit(X, y, epochs=epochs)
            last_fit = row['target_utc']

        lo, hi, _mult = predict_band(model, row['x'], row['anchor'], row['band_lo'], row['band_hi'])
        last_eval_target = row['target_utc']
        scored.append({
            'model': interval_score(lo, hi, row['y'], row['anchor']),
            'band': interval_score(row['band_lo'], row['band_hi'], row['y'], row['anchor']),
            'cov_model': int(lo <= row['y'] <= hi),
            'cov_band': int(row['band_lo'] <= row['y'] <= row['band_hi']),
        })

    if not scored:
        return None

    m_mean = statistics.fmean(r['model'] for r in scored)
    b_mean = statistics.fmean(r['band'] for r in scored)
    cov_m = 100.0 * statistics.fmean(r['cov_model'] for r in scored)
    return {
        'asset': payload['asset'],
        'horizon_hours': horizon,
        'arch': f'mlp_{hidden}h',
        'rows': len(scored),
        'model_is': m_mean,
        'band_is': b_mean,
        'vs_band_pct': 100.0 * (1.0 - m_mean / b_mean),
        'cov_model_pct': cov_m,
        'passes_coverage_gate': 88.0 <= cov_m <= 92.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Walk-forward starter neural net vs PriceRanger 1h/4h band.')
    parser.add_argument('--assets', default='BTC,ETH,SOL', help='Comma-separated symbols (e.g. BTC,ETH,SOL or NVDA,AAPL,SPY)')
    parser.add_argument('--horizon', type=int, choices=(1, 4), default=1, help='Forecast horizon in hours (1 or 4)')
    parser.add_argument('--hidden', type=int, default=16, help='Hidden layer width')
    parser.add_argument('--epochs', type=int, default=160, help='Adam optimization epochs per walk-forward refit')
    parser.add_argument('--warmup-days', type=int, default=14)
    parser.add_argument('--from-dir', type=Path, help='Read saved band_receipts JSON files locally instead of the API')
    parser.add_argument('--token', help='Personal PriceRanger token (prefer PRICERANGER_TOKEN env var)')
    parser.add_argument('--api-url', default=API_URL)
    args = parser.parse_args(argv)

    assets = [a.strip().upper() for a in args.assets.split(',') if a.strip()]
    if args.from_dir:
        payloads = load_receipts_dir(args.from_dir, assets)
    else:
        token = resolve_token(args.token)
        payloads = fetch_receipts(assets, token, base_url=args.api_url, horizon=args.horizon)

    spacing = ', non-overlapping' if args.horizon > 1 else ''
    print(f"\nStarter Neural Net (pure NumPy MLP {args.horizon}h{spacing}, 90% pinball loss) — {len(payloads)} asset(s)")
    print(f"{'Asset':<7} {'Arch':<9} {'Rows':>5} {'Band IS':>8} {'Net IS':>8} {'vs Band':>8} {'Cov':>7} {'88-92% Gate':>12}")
    print('-' * 72)
    results = []
    for payload in payloads:
        res = walk_forward_eval(payload, hidden=args.hidden, epochs=args.epochs, warmup_days=args.warmup_days)
        if res is None:
            print(f"{payload['asset']:<7} insufficient history")
            continue
        results.append(res)
        gate = 'PASS' if res['passes_coverage_gate'] else 'MISS'
        print(
            f"{res['asset']:<7} {res['arch']:<9} {res['rows']:>5} "
            f"{res['band_is']:>8.3f} {res['model_is']:>8.3f} {res['vs_band_pct']:>+7.2f}% "
            f"{res['cov_model_pct']:>6.1f}% {gate:>12}"
        )

    if len(results) > 1:
        b = statistics.fmean(r['band_is'] for r in results)
        m = statistics.fmean(r['model_is'] for r in results)
        cov = statistics.fmean(r['cov_model_pct'] for r in results)
        print('-' * 72)
        print(f"{'MEAN':<17} {sum(r['rows'] for r in results):>5} {b:>8.3f} {m:>8.3f} {100.0*(1.0-m/b):>+7.2f}% {cov:>6.1f}%")
    print('\nNote: Walk-forward history is for iteration only. Start starter_forward_timer.py to earn a real sealed forward record.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
