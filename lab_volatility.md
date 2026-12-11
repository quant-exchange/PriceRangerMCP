# Recent volatility (`lab_volatility.py`)

## Plain English

This is the simplest honest range you can build. It asks one question: how much has the price
been moving lately? It looks at the last 24 settled hourly closes, measures how big the typical
hourly move was, and draws a range around the current price wide enough to hold the next close
about 90% of the time, if the next few hours move like the last day did.

It ignores the published band completely. That makes it a useful first opponent: if your clever
model cannot beat "the last 24 hours, scaled", the clever part is not doing anything.

Where it should do well:

- Calm stretches that stay calm. Yesterday's movement is a good guess for the next hour.

Where it fails, and why:

- **A quiet day before a busy one.** It only looks back, so the band is narrowest right before
  news, an open, or a breakout. Misses come in clusters.
- **Markets that close.** For a stock, 24 traded bars can straddle a night or a weekend. The
  move across the gap is counted as one hour, which widens the band for the next day.
- **Symmetry.** The range is the same distance above and below. Real moves are often lopsided.
- **Fat tails.** It assumes moves follow a bell curve. Real hourly moves have more large surprises,
  so at the same width it covers less than 90% when markets get rough.

## The math

Let $P_0$ be the published anchor close and $c_{1},\dots,c_{24}$ the last 24 settled closes strictly
before the anchor bar. Append the anchor and take log returns

$$r_i = \log\frac{c_{i+1}}{c_i}, \qquad c_{25} := P_0, \qquad i = 1,\dots,24.$$

The volatility estimate is the zero-mean root mean square (no drift is estimated), floored for safety:

$$\hat\sigma = \max\left(10^{-8},\ \sqrt{\tfrac{1}{24}\textstyle\sum_{i=1}^{24} r_i^2}\right).$$

Assume $h$-hour log returns are i.i.d. Gaussian with mean $0$ and variance $h\hat\sigma^2$. The central
90% interval uses $z_{0.95} = \Phi^{-1}(0.95) \approx 1.64485$:

$$w = z_{0.95}\,\hat\sigma\,\sqrt{h}, \qquad [L, U] = \left[P_0 e^{-w},\ P_0 e^{w}\right].$$

The reported multiplier compares this half-width with the published band's log half-width
$w_{\text{pub}} = \tfrac12 \log(U_{\text{pub}} / L_{\text{pub}})$, so $m = w / w_{\text{pub}}$.

**How it is graded.** For realized close $y$ and $\alpha = 0.10$, the Winkler interval score as a
percentage of the anchor is

$$S(L, U; y) = \frac{(U - L) + \tfrac{2}{\alpha}\left[(L - y)^+ + (y - U)^+\right]}{P_0} \times 100.$$

Lower is better. A miss costs 20 times its distance, so a band cannot win by being narrow and wrong.
`vs_band_pct` $= 100\left(1 - \sum S_{\text{model}} / \sum S_{\text{band}}\right)$.

**Assumptions to test.** Zero drift; constant variance over the 24-hour window and the horizon;
Gaussian tails; the $\sqrt{h}$ scaling rule (no autocorrelation); traded bars equally spaced in time.
