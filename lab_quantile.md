# Regime quantiles (`lab_quantile.py`)

## Plain English

Instead of drawing its own range, this model **adjusts the published band**. It compares two
numbers: how wide the published band is, and how wide a band built from only the last 24 hours
would be. That comparison puts the market in one of three situations:

1. The last day was much calmer than the published band expects: the band may be too wide.
2. About the same.
3. The last day was much wilder: the band may be too narrow.

For each situation it has learned one stretch factor, and it stretches or shrinks the published
band by that factor. It keeps the band's own shape, so a band that leans up stays leaning up.

The stretch factors were learned on **simulated prices**, not market data. A random-number
generator produced a price series whose volatility jumps between calm, normal and stormy, and the
model measured how far prices actually moved in each situation. That keeps market data out of
the fitting, so nothing can leak, but it also means the model only knows the world it was shown.
It also moves each factor halfway back toward "no change", because three numbers learned from a
toy world deserve some doubt.

Where it fails:

- When real markets do not switch regimes the way the simulation did.
- When the 24-hour window is too short to notice a regime change in time.
- Near the edges between regimes, where a tiny change in input flips the factor.

## The math

**Inputs.** Published log half-width $w_{\text{pub}} = \tfrac12\log(U_{\text{pub}}/L_{\text{pub}})$ and the
recent-volatility half-width from `lab_volatility.py`, $w_{\text{rec}} = z_{0.95}\,\hat\sigma_{24}\sqrt{h}$.

**Regime.** With $\rho = w_{\text{rec}} / w_{\text{pub}}$,

$$k(\rho) = \begin{cases} 0 & \rho < 0.8 \quad \text{(published looks wide)}\\ 1 & 0.8 \le \rho \le 1.25 \\ 2 & \rho > 1.25 \quad \text{(published looks narrow)}\end{cases}$$

**Training data (synthetic, seeded).** For horizon $h$, simulate $N = 6000 + h$ returns
$r_t \sim \mathcal N(0, \sigma_t^2)$ where $\sigma_t$ keeps its value with probability $0.96$ and otherwise
jumps to a uniform draw from $\{0.002, 0.004, 0.009\}$. At each $t$, form a "published" width from the
last 96 returns and a "recent" width from the last 24:

$$\tilde w_{96} = z_{0.95}\sqrt{h\,\overline{r^2}_{[t-96,t)}}, \qquad \tilde w_{24} = z_{0.95}\sqrt{h\,\overline{r^2}_{[t-24,t)}}.$$

The target is the realized $h$-step move as a multiple of the published width,
$x_t = \left|\sum_{j=0}^{h-1} r_{t+j}\right| / \tilde w_{96}$, binned by $k(\tilde w_{24}/\tilde w_{96})$.

**Estimator.** In each bin take the empirical 90% quantile (order statistic $\lceil 0.9 n_k\rceil$) and
shrink it halfway to $1$:

$$m_k = \tfrac12\left(1 + \hat q_{0.90}(x \mid k)\right).$$

**Forecast.** Scale the published band's log distances from the anchor by $m_{k(\rho)}$:

$$L = P_0\left(\frac{L_{\text{pub}}}{P_0}\right)^{m}, \qquad U = P_0\left(\frac{U_{\text{pub}}}{P_0}\right)^{m}.$$

Graded with the 90% Winkler interval score described in `lab_volatility.md`.

**Assumptions to test.** The simulated regime process resembles the market's; a 24-versus-96 hour
volatility ratio identifies the regime; one multiplier per regime is enough (no dependence on time
of day or asset); the published band's shape is right and only its scale needs correcting.
