"""Direct 1H/4H range forecast from a two-qubit circuit, simulated locally."""
import math
from bisect import bisect_left
from functools import lru_cache

import qiskit
from qiskit.circuit.library import RYGate
from qiskit.quantum_info import Statevector


ANGLES = tuple(k * math.pi / 12 for k in range(-4, 5))
BACKEND = f'qiskit_{qiskit.__version__}_statevector_direct'


@lru_cache(maxsize=512)
def widths(closes):
    """All candidate one-hour widths for this exact 24-return window, not its outcome."""
    moves = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    sigma = max(1e-8, math.sqrt(sum(r*r for r in moves) / 24))
    fast = math.sqrt(sum(r*r for r in moves[-6:]) / 6)
    circuit = qiskit.QuantumCircuit(2)
    circuit.ry(2 * math.atan(fast / sigma), 0)
    circuit.ry(2 * math.atan(abs(moves[-1]) / sigma), 1)
    circuit.cry(math.pi / 4, 1, 0)
    state = Statevector.from_instruction(circuit)
    return tuple(sigma * (0.5 + 2.5 * float(state.evolve(RYGate(a), [0]).probabilities([0])[1]))
                 for a in ANGLES)


def predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc):
    h = receipts_payload['horizon_hours']
    bars = sorted(receipts_payload['bars'], key=lambda b: b[0])
    stamps = [b[0] for b in bars]
    closes = [float(b[1]) for b in bars]
    cols = receipts_payload['columns']
    ai, ti, pi, yi, traded = (cols.index(k) for k in (
        'anchor_bar_utc', 'target_bar_utc', 'anchor_close', 'realized_close', 'target_bar_traded'))
    losses = [0.] * len(ANGLES)
    count = 0
    for row in sorted(receipts_payload['rows'], key=lambda r: r[ti], reverse=True):
        if not row[traded]:
            continue
        i = bisect_left(stamps, row[ai])
        if i < 24:
            continue
        # Historical inputs end at the issued price, not a subsequently revised anchor bar.
        anchor = float(row[pi])
        move = abs(math.log(float(row[yi]) / anchor)) / math.sqrt(h)
        for k, width in enumerate(widths(tuple(closes[i-24:i]) + (anchor,))):
            losses[k] += 0.9 * max(move - width, 0) + 0.1 * max(width - move, 0)
        count += 1
        if count == 96:
            break
    if count < 24:
        return {'lo': live_band_lo, 'hi': live_band_hi, 'multiplier': 1., 'train_rows': count,
                'backend': f'fallback_short_history_{BACKEND}', 'fallback': True}
    best = min(range(len(losses)), key=losses.__getitem__)
    width = math.sqrt(h) * widths(tuple(closes[-24:]) + (live_anchor,))[best]
    return {'lo': live_anchor * math.exp(-width), 'hi': live_anchor * math.exp(width),
            'multiplier': width / (0.5 * math.log(live_band_hi / live_band_lo)),
            'backend': BACKEND, 'train_rows': count}
