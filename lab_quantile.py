"""Second Lab attempt: a small quantile model trained on a seeded volatility simulation.

Learn a width correction in three regimes: the published band looks narrow,
about right, or wide relative to recent volatility. No market data is used to
fit these coefficients. Live inputs and the forecast stay on the user's machine.
"""
import math
import random
from functools import lru_cache

from lab_volatility import recent_sigma


def regime(recent_width, published_width):
    ratio = recent_width / published_width
    return 0 if ratio < 0.8 else (2 if ratio > 1.25 else 1)


@lru_cache(maxsize=2)
def fit(horizon):
    rng = random.Random(812 + horizon)
    returns = []
    sigma = 0.004
    for _ in range(6000 + horizon):
        if rng.random() < 0.04:
            sigma = rng.choice((0.002, 0.004, 0.009))
        returns.append(rng.gauss(0, sigma))
    bins = [[], [], []]
    for t in range(96, len(returns) - horizon):
        def width(window):
            var = sum(r * r for r in returns[t - window:t]) / window
            return 1.64485 * math.sqrt(var * horizon)
        published = width(96)
        bins[regime(width(24), published)].append(abs(sum(returns[t:t + horizon])) / published)
    # Shrink each empirical 90th percentile halfway toward the published band.
    return tuple((1 + sorted(values)[math.ceil(0.90 * len(values)) - 1]) / 2 for values in bins)


def predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc):
    h = receipts_payload['horizon_hours']
    width = 0.5 * math.log(live_band_hi / live_band_lo)
    recent = 1.64485 * recent_sigma(receipts_payload['bars'], live_anchor) * math.sqrt(h)
    multiplier = fit(h)[regime(recent, width)]
    return {'lo': live_anchor * (live_band_lo / live_anchor) ** multiplier,
            'hi': live_anchor * (live_band_hi / live_anchor) ** multiplier,
            'multiplier': multiplier, 'backend': 'synthetic_trained_regime_quantile',
            'train_rows': 6000 - 96}
