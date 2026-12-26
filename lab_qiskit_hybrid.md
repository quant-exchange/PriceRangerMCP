# Qiskit: hybrid volatility forecast

## Plain English

The model compares two consecutive blocks of price moves using a three-qubit
swap test. If the blocks look alike in volatility and direction, it trusts
a simple recent-volatility forecast more. When they disagree, it leans back
toward the band you chose to beat. It always keeps at least a quarter of that
band's contribution, including any difference between its upper and lower sides.

This is local statevector simulation, not IBM hardware. It fits no parameters,
uses no random shots and returns a forecast only. Similar blocks can both be
stale before an unexpected jump. Compare with recent volatility alone to test
whether the circuit adds anything.

## The math

Use the 24 closes strictly before the anchor and the issued price $A$ to
form 24 consecutive log returns. With fewer closes, report a fallback to
the benchmark $[L,U]$. For $h$ hours, let $z=1.64485\sqrt h$ and
$b=\log(U/L)/(2z)$. For each successive 12-return block compute its RMS $s$
and $d=\sum r/\max(10^{-12},\sum|r|)$. Encode the block as

$$|\psi\rangle=R_z(\pi d/2) R_y(2\arctan(s/b))|0\rangle.$$

Apply a Hadamard, controlled swap of the two blocks and another Hadamard
on the control. Its exact zero probability gives fidelity
$F=2P(0)-1=|\langle\psi_1|\psi_2\rangle|^2$, clipped to $[0,1]$ for roundoff.
Set $w=0.75F$ and $v=z\max(10^{-8},\mathrm{RMS}_{24})$. The output edges are

$$A\exp((1-w)\log(L/A)-wv),\qquad A\exp((1-w)\log(U/A)+wv).$$

The blend is fixed, not optimized. The Gaussian scale and square-root time
assumption can fail with fat tails or gaps. Grade both coverage and interval score.
