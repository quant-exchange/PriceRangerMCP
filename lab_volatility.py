"""First Lab attempt: a Gaussian range from the most recent 24 observed returns."""
import math


def recent_sigma(bars, anchor):
    closes = [float(close) for _, close in bars[-24:]] + [anchor]
    returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    if not returns:
        raise ValueError('Need settled bars to estimate volatility')
    return max(1e-8, math.sqrt(sum(r * r for r in returns) / len(returns)))


def predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc):
    h = receipts_payload['horizon_hours']
    width = 1.64485 * recent_sigma(receipts_payload['bars'], live_anchor) * math.sqrt(h)
    return {'lo': live_anchor * math.exp(-width), 'hi': live_anchor * math.exp(width),
            'multiplier': width / (0.5 * math.log(live_band_hi / live_band_lo)),
            'backend': 'recent_volatility', 'train_rows': 0}
