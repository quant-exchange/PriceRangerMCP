"""Blend recent volatility with the selected band using a locally simulated swap test."""
import math

import qiskit
from qiskit.quantum_info import Statevector


BACKEND = f'qiskit_{qiskit.__version__}_statevector_hybrid'


def similarity(moves, reference):
    circuit = qiskit.QuantumCircuit(3)
    for qubit, block in enumerate((moves[:12], moves[12:]), start=1):
        rms = math.sqrt(sum(r*r for r in block) / 12)
        direction = sum(block) / max(1e-12, sum(abs(r) for r in block))
        circuit.ry(2 * math.atan(rms / reference), qubit)
        circuit.rz(math.pi * direction / 2, qubit)
    circuit.h(0)
    circuit.cswap(0, 1, 2)
    circuit.h(0)
    p_zero = float(Statevector.from_instruction(circuit).probabilities([0])[0])
    return min(1., max(0., 2 * p_zero - 1))


def predict_live(receipts_payload, live_anchor, live_band_lo, live_band_hi, target_time_utc):
    bars = sorted(receipts_payload['bars'], key=lambda b: b[0])
    if len(bars) < 24:
        return {'lo': live_band_lo, 'hi': live_band_hi, 'multiplier': 1., 'train_rows': 0,
                'backend': f'fallback_short_history_{BACKEND}', 'fallback': True}
    closes = [float(b[1]) for b in bars[-24:]] + [live_anchor]
    moves = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    scale = 1.64485 * math.sqrt(receipts_payload['horizon_hours'])
    published = 0.5 * math.log(live_band_hi / live_band_lo)
    recent = scale * max(1e-8, math.sqrt(sum(r*r for r in moves) / 24))
    weight = 0.75 * similarity(moves, published / scale)
    # Keep the selected band's asymmetry in the benchmark part of the blend.
    lower = (1 - weight) * math.log(live_anchor / live_band_lo) + weight * recent
    upper = (1 - weight) * math.log(live_band_hi / live_anchor) + weight * recent
    return {'lo': live_anchor * math.exp(-lower), 'hi': live_anchor * math.exp(upper),
            'multiplier': (lower + upper) / (2 * published), 'backend': BACKEND, 'train_rows': 0}
