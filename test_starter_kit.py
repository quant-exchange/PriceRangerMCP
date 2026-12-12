"""Tests for the PriceRanger Get Started kit (tree, neural, and forward timer)."""
from __future__ import annotations

import json
import math
import random
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import starter_forward_timer as timer
import starter_neural_model as neural
import starter_tree_model as tree

START = datetime(2026, 9, 1, 0, 0, 0, tzinfo=timezone.utc)


def make_payload(asset: str = 'BTC', asset_class: str = 'crypto', days: int = 25, seed: int = 7, horizon: int = 1) -> dict:
    rng = random.Random(seed)
    bars, price = [], 50000.0
    for h in range(days * 24):
        ts = START + timedelta(hours=h)
        sigma = 0.008 if (h % 24 in (13, 14)) else 0.0035
        price *= math.exp(rng.gauss(0.0, sigma))
        bars.append((ts, price))

    rows = []
    band_hw = 0.0085 * math.sqrt(horizon)
    ewma_hw = 0.008 * math.sqrt(horizon)
    for i in range(48 + horizon, len(bars)):
        target_ts, y = bars[i]
        anchor_ts, anchor = bars[i - horizon]
        rows.append([
            anchor_ts.strftime(tree.FMT),
            target_ts.strftime(tree.FMT),
            anchor,
            anchor,
            anchor * math.exp(-band_hw),
            anchor * math.exp(band_hw),
            anchor * math.exp(-ewma_hw),
            anchor * math.exp(ewma_hw),
            y,
            True,
            'persistence',
        ])

    return {
        'schema_version': 1,
        'asset': asset,
        'asset_class': asset_class,
        'horizon_hours': horizon,
        'columns': [
            'anchor_bar_utc', 'target_bar_utc', 'anchor_close', 'anchor_close_settled',
            'band90_lo', 'band90_hi', 'ewma90_lo', 'ewma90_hi',
            'realized_close', 'target_bar_traded', 'band_method',
        ],
        'rows': rows,
        'bar_columns': ['bar_utc', 'close'],
        'bars': [[ts.strftime(tree.FMT), c] for ts, c in bars],
    }


class StarterKitTests(unittest.TestCase):
    def test_features_are_strictly_causal(self):
        payload = make_payload(days=12, seed=11)
        mutated = deepcopy(payload)
        # Wildly corrupt the target bar and every bar after it for index 200.
        target_str = payload['rows'][120][1]
        for bar in mutated['bars']:
            if bar[0] >= target_str:
                bar[1] *= 9.5

        for mod in (tree, neural):
            ds_clean = {r['target_utc'].strftime(tree.FMT): r['x'] for r in mod.extract_dataset(payload)}
            ds_mut = {r['target_utc'].strftime(tree.FMT): r['x'] for r in mod.extract_dataset(mutated)}
            self.assertEqual(ds_clean[target_str], ds_mut[target_str], f'{mod.__name__} leaked future bar data')

    def test_tree_walk_forward_and_live_predict(self):
        payload = make_payload(days=25, seed=3)
        for backend in ('xgboost', 'sklearn'):
            res = tree.walk_forward_eval(payload, backend=backend, warmup_days=10)
            self.assertIsNotNone(res)
            self.assertEqual(res['backend'], backend)
            self.assertGreater(res['rows'], 100)
            self.assertTrue(math.isfinite(res['model_is']) and res['model_is'] > 0)

        last_ts = tree._parse_utc(payload['bars'][-1][0])
        live_target = last_ts + timedelta(hours=1)
        anchor = payload['bars'][-1][1]
        pred = tree.predict_live(payload, anchor, anchor * 0.99, anchor * 1.01, live_target)
        self.assertLess(pred['lo'], anchor)
        self.assertGreater(pred['hi'], anchor)
        self.assertGreater(pred['train_rows'], 120)

    def test_neural_walk_forward_and_live_predict(self):
        payload = make_payload(days=25, seed=5)
        res = neural.walk_forward_eval(payload, hidden=12, epochs=80, warmup_days=10)
        self.assertIsNotNone(res)
        self.assertGreater(res['rows'], 100)
        self.assertTrue(math.isfinite(res['model_is']) and res['model_is'] > 0)
        self.assertGreater(res['cov_model_pct'], 60.0)

        last_ts = neural._parse_utc(payload['bars'][-1][0])
        live_target = last_ts + timedelta(hours=1)
        anchor = payload['bars'][-1][1]
        pred = neural.predict_live(payload, anchor, anchor * 0.99, anchor * 1.01, live_target, hidden=12, epochs=80)
        self.assertLess(pred['lo'], anchor)
        self.assertGreater(pred['hi'], anchor)

    def test_forward_timer_seals_refuses_late_and_settles(self):
        payload = make_payload(days=20, seed=19)
        last_row = payload['rows'][-1]
        target_utc = timer.parse_utc(last_row[1])
        # History available before target_utc settles
        pre_payload = deepcopy(payload)
        pre_payload['rows'] = payload['rows'][:-1]
        pre_payload['bars'] = payload['bars'][:-1]
        live_h1 = {
            'target_utc': target_utc,
            'anchor': last_row[2],
            'band_lo': last_row[4],
            'band_hi': last_row[5],
        }

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)
            # 1. Refuses to issue within 60s of bar close (anti-backdating)
            late_status, late_path = timer.issue_sealed_forecast(
                ledger, 'starter_neural_model', neural, 'BTC', pre_payload, live_h1,
                now_utc=target_utc + timedelta(minutes=59, seconds=10),
            )
            self.assertEqual(late_status, 'skipped_past_cutoff')
            self.assertIsNone(late_path)

            # 2. Issues cleanly before cutoff and is write-once
            status, issue_path = timer.issue_sealed_forecast(
                ledger, 'starter_neural_model', neural, 'BTC', pre_payload, live_h1,
                now_utc=target_utc + timedelta(minutes=5),
            )
            self.assertEqual(status, 'sealed')
            self.assertIsNotNone(issue_path)
            first_bytes = issue_path.read_bytes()

            status2, _ = timer.issue_sealed_forecast(
                ledger, 'starter_neural_model', neural, 'BTC', pre_payload, live_h1,
                now_utc=target_utc + timedelta(minutes=10),
            )
            self.assertEqual(status2, 'already_sealed')
            self.assertEqual(issue_path.read_bytes(), first_bytes)

            # 3. Settles once the realized close appears in /api/band-receipts
            settled_count = timer.settle_ledger(
                ledger, 'starter_neural_model', 'BTC', payload,
                now_utc=target_utc + timedelta(hours=2),
            )
            self.assertEqual(settled_count, 1)
            settle_path = ledger / 'starter_neural_model' / 'settlements' / 'BTC' / issue_path.name
            settled = timer.verify_sealed(settle_path)
            self.assertEqual(settled['realized_close'], last_row[8])
            self.assertGreater(settled['model_score'], 0.0)

            # 4. Tamper detection catches edits to a sealed issue
            tampered = json.loads(issue_path.read_text())
            tampered['anchor'] += 1.0
            issue_path.write_text(json.dumps(tampered))
            with self.assertRaises(ValueError):
                timer.verify_sealed(issue_path)

    def test_horizon4_causality_non_overlapping_and_forward_timer(self):
        payload = make_payload(days=25, seed=23, horizon=4)
        mutated = deepcopy(payload)
        row = payload['rows'][120]
        anchor_str, target_str = row[0], row[1]
        # Corrupt every bar STRICTLY AFTER the 4h anchor bar (including intermediate t+1h, t+2h, t+3h bars).
        for bar in mutated['bars']:
            if bar[0] > anchor_str:
                bar[1] *= 8.0
        for mod in (tree, neural):
            ds_clean = {r['target_utc'].strftime(tree.FMT): r['x'] for r in mod.extract_dataset(payload)}
            ds_mut = {r['target_utc'].strftime(tree.FMT): r['x'] for r in mod.extract_dataset(mutated)}
            self.assertEqual(ds_clean[target_str], ds_mut[target_str], f'{mod.__name__} leaked intermediate 4h bars')

        res_tree = tree.walk_forward_eval(payload, backend='xgboost', warmup_days=10)
        res_nn = neural.walk_forward_eval(payload, hidden=12, epochs=60, warmup_days=10)
        self.assertEqual(res_tree['horizon_hours'], 4)
        self.assertEqual(res_nn['horizon_hours'], 4)
        # Non-overlapping spacing means ~1/4 as many evaluated rows as total hourly bars in eval window.
        self.assertLess(res_tree['rows'], 110)
        self.assertGreater(res_tree['rows'], 60)

        last_row = payload['rows'][-1]
        target_utc = timer.parse_utc(last_row[1])
        anchor_utc = timer.parse_utc(last_row[0])
        pre = deepcopy(payload)
        pre['rows'] = [r for r in payload['rows'] if r[1] <= last_row[0]]
        pre['bars'] = [b for b in payload['bars'] if b[0] <= last_row[0]]
        live_h4 = {
            'horizon': 4,
            'target_utc': target_utc,
            'anchor': last_row[2],
            'band_lo': last_row[4],
            'band_hi': last_row[5],
        }
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)
            # Refuses sealing after the anchor+1h issuance window closes (2 hours into the 4h forecast)
            late, _ = timer.issue_sealed_forecast(
                ledger, 'starter_tree_model', tree, 'BTC', pre, live_h4,
                now_utc=anchor_utc + timedelta(hours=2, minutes=1), horizon=4,
            )
            self.assertEqual(late, 'skipped_past_cutoff')

            # Seals cleanly inside anchor+1h window into separate _h4 ledger namespace
            status, issue_path = timer.issue_sealed_forecast(
                ledger, 'starter_tree_model', tree, 'BTC', pre, live_h4,
                now_utc=anchor_utc + timedelta(hours=1, minutes=5), horizon=4,
            )
            self.assertEqual(status, 'sealed')
            self.assertIn('starter_tree_model_h4', str(issue_path))
            settled = timer.settle_ledger(
                ledger, 'starter_tree_model', 'BTC', payload,
                now_utc=target_utc + timedelta(hours=2), horizon=4,
            )
            self.assertEqual(settled, 1)


if __name__ == '__main__':
    unittest.main()
