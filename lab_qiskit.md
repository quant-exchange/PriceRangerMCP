# Qiskit: direct circuit forecast

## Plain English

This model predicts the width of a price range without blending in the band it is
trying to beat. A two-qubit circuit combines how quickly volatility is changing
with the size of the latest move. We try nine final rotations and keep the one
that best predicted large moves on recently settled forecasts for this asset
and horizon. Each new forecast repeats that selection using only the history
available at the time.

Qiskit simulates the circuit exactly on your CPU. Input preparation, fitting and
conversion back to prices are classical. No hardware job, sampling, IBM account
or trading decision is involved. A short history gives an explicit fallback to
the supplied band. Sudden jumps can exceed the model's maximum width; overlapping
training outcomes also make the sample less independent than it looks.

## The math

Append the **issued** anchor $A$ to the previous 24 observed closes. Let $r_i$
be the resulting log returns, $s$ their RMS floored at $10^{-8}$, and $f$ the
RMS of the last six. Prepare two qubits in zero, then apply
$R_y(2\arctan(f/s))$ on qubit 0, $R_y(2\arctan(|r_{24}|/s))$ on qubit 1,
and a controlled $R_y(\pi/4)$ from 1 to 0. Apply $R_y(k\pi/12)$ to qubit 0,
for integers $k=-4,\ldots,4$. Read the exact marginal probability $p_k$ of
qubit 0 being one. The one-hour log half-width is $w_k=s(0.5+2.5p_k)$.

Use at most the last 96 traded receipts whose targets precede today's anchor
and whose own anchors have 24 prior closes. With fewer than 24, return the
benchmark as a flagged fallback. Otherwise minimize summed 90th-percentile
pinball loss over $k$ (lowest $k$ breaks ties), using each row's own $w_k$,
issued anchor and realized close $Y$:

$$u=|\log(Y/A)|/\sqrt h-w_k,\qquad L=0.9\max(u,0)+0.1\max(-u,0).$$

The new range is $[A\exp(-\sqrt h\,w_k), A\exp(\sqrt h\,w_k)]$ for horizon
$h$ in hours. This assumes square-root scaling and treats observed bars across
gaps as adjacent. Check coverage and interval score on later seals; the
training loss is not evidence of a quantum advantage.
