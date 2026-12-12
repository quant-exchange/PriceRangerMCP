# Range band + trend trade (`lab_trend_trade.py`)

## Plain English

This model does two jobs, and the Lab grades them separately.

**The range.** Instead of asking how far the price moved from one close to the next, it asks how
far each of the last 24 hours stretched from its high to its low. An hour can swing wildly and
still close where it opened; the close-to-close view misses that swing, and the high-low view sees it.
The range is drawn the same distance above and below the anchor price.

**The trade.** If the price has moved more over the last day than a normal day's noise, it bets the
move continues: long after a rise, short after a fall, with the take-profit at the far edge of its
range and the stop at the near edge. If the day's move is small, it stays out (`flat`).

It is here to show how a trade is written and graded, not because it is expected to make money.
Read its results with that in mind:

- **Costs come first.** Every trade pays the cost per side twice. On crypto the default is 25 basis
  points a side, so a trade must earn half a percent before it shows a profit. Most hourly moves
  are smaller than that.
- **The order starts late.** A sealed order trades from the first hourly bar that opens after the
  seal, about an hour after the anchor price it was built on. If the move has already happened,
  it is chasing.
- **Trends reverse.** "The last day went up" is weak evidence about the next hour. When the market
  chops sideways it is stopped out on both sides.
- **The market's own drift.** In a rising market a model that is long more often looks good without
  any skill. The Lab prints the market's move over the same windows beside the result.

## The math

**Range.** For the last $n \le 24$ settled bars strictly before the anchor bar, with highs $H_i$ and lows
$L_i$, the Parkinson estimate of hourly volatility is

$$\hat\sigma = \sqrt{\frac{1}{4n\log 2}\sum_{i=1}^{n}\left(\log\frac{H_i}{L_i}\right)^2}$$

(falling back to the root mean square of close-to-close log returns when fewer than 12 OHLCV bars
are available). With anchor $P_0$ and horizon $h$ hours, the band is

$$w = z_{0.95}\,\hat\sigma\sqrt h, \qquad [L, U] = \left[P_0 e^{-w},\ P_0 e^{w}\right], \qquad z_{0.95} \approx 1.64485.$$

**Signal.** With $c_{-24}$ the oldest of the last 24 settled closes, the day's move is
$m = \log(P_0 / c_{-24})$. The side is

$$s = +1 \text{ (long) if } m \ge \hat\sigma\sqrt{24}, \quad s = -1 \text{ (short) if } m \le -\hat\sigma\sqrt{24}, \quad s = 0 \text{ (flat) otherwise,}$$

with take-profit $P_0 e^{s w}$ and stop $P_0 e^{-s w}$.

**Settlement** (the Lab's rule for every trade). The order is filled at the open $O_1$ of the first
traded bar that opens after the seal and held for at most $h$ bars. It exits at the first bar whose
range reaches the take-profit or the stop (the stop is assumed first when one bar reaches both; a
bar that opens beyond either exits at its open), else at the last bar's close $C_h$. With exit
price $X$ and cost $f$ basis points per side, the net return is

$$r_{\text{net}} = 10^4\, s\left(\frac{X}{O_1} - 1\right) - 2f \quad \text{basis points}.$$

The market's move over the same window, $10^4 (C_h / O_1 - 1)$, is reported beside it.

**Assumptions to test.** A day's move above its noise level persists for the next $h$ hours; the
Parkinson estimate (which assumes continuous trading and no drift) is unbiased for hourly bars with
gaps; the exits at one band half-width are well placed relative to the hour of delay before entry.
