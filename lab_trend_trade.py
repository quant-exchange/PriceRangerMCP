"""Third Lab attempt: a range from each hour's high and low, plus a trade (a worked example of the trade contract)."""
import math

PARKINSON = 1 / (4 * math.log(2))


def range_sigma(payload, anchor):
    """Hourly volatility from the last 24 bars' high-low ranges (Parkinson), or from closes without OHLCV."""
    bars = (payload.get('ohlcv') or [])[-24:]
    if len(bars) >= 12:
        return max(1e-8, math.sqrt(PARKINSON * sum(math.log(high / low) ** 2 for _, _, high, low, *_ in bars) / len(bars)))
    closes = [float(close) for _, close in payload['bars'][-24:]] + [anchor]
    returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    if not returns:
        raise ValueError('Need settled bars to estimate volatility')
    return max(1e-8, math.sqrt(sum(r * r for r in returns) / len(returns)))


def predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc):
    h = receipts_payload['horizon_hours']
    sigma = range_sigma(receipts_payload, live_anchor)
    width = 1.64485 * sigma * math.sqrt(h)
    closes = [float(close) for _, close in receipts_payload['bars'][-24:]]
    trend = math.log(live_anchor / closes[0]) if closes else 0.0
    # Follow the last day's move only when it is bigger than a day of typical noise.
    if abs(trend) < sigma * math.sqrt(24):
        trade = {'side': 'flat'}
    else:
        sign = 1 if trend > 0 else -1
        trade = {'side': 'long' if sign > 0 else 'short',
                 'take_profit': live_anchor * math.exp(sign * width), 'stop': live_anchor * math.exp(-sign * width)}
    return {'lo': live_anchor * math.exp(-width), 'hi': live_anchor * math.exp(width),
            'backend': 'range_trend_trade', 'train_rows': 0, 'trade': trade}
