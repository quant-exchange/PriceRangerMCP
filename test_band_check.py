from __future__ import annotations

import contextlib
import csv
import http.server
import importlib.util
import io
import json
import math
import os
import random
import statistics
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import priceranger_band_check as check

START = datetime(2026, 9, 1)


def synthetic_payload(name: str, seed: int, days: int = 40, thin: bool = False, band: float = 0.005) -> dict:
    """A stock trading 04:00-19:00 New York with a volatile open bar, receipts for every traded bar
    plus one closed hour a day, and (thin=True) a no-trade hour every third day."""
    rng = random.Random(seed)
    bars, price = [], 100.0
    for day in range(days):
        for hour in range(8, 24):
            if thin and hour == 10 and day % 3 == 0:
                continue
            price *= 1 + rng.gauss(0, 0.006 if hour == 13 else 0.002)
            bars.append((START + timedelta(days=day, hours=hour), price))
    rows = []
    for k in range(1, len(bars)):
        target, anchor = bars[k][0], bars[k - 1][1]
        rows.append([(target - timedelta(hours=1)).strftime(check.FMT), target.strftime(check.FMT),
                     anchor, anchor, anchor * (1 - band), anchor * (1 + band), anchor * 0.996, anchor * 1.004,
                     bars[k][1], True, 'persistence'])
        if target.hour == 23:
            closed = target + timedelta(hours=1)
            rows.append([target.strftime(check.FMT), closed.strftime(check.FMT), bars[k][1], bars[k][1],
                         bars[k][1] * (1 - band), bars[k][1] * (1 + band), None, None, bars[k][1], False,
                         'persistence'])
    return {'schema_version': 1, 'asset': name, 'asset_class': 'stock', 'columns': [
        'anchor_bar_utc', 'target_bar_utc', 'anchor_close', 'anchor_close_settled', 'band90_lo', 'band90_hi',
        'ewma90_lo', 'ewma90_hi', 'realized_close', 'target_bar_traded', 'band_method'], 'rows': rows,
        'bar_columns': ['bar_utc', 'close'], 'bars': [[t.strftime(check.FMT), c] for t, c in bars]}


class FakeApi(http.server.BaseHTTPRequestHandler):
    """The login, 2FA and receipt routes, with the production cookie's path and flags (minus Secure)."""
    payloads: dict = {}

    def log_message(self, *_args):
        pass

    def reply(self, code: int, body: dict, cookie: str | None = None):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path == '/api/auth/login' and body == {'email': 'pe@example.com', 'password': 'secret'}:
            return self.reply(200, {'requires2FA': True, 'pendingToken': 'pending'})
        if self.path == '/api/auth/2fa-verify' and body == {'pendingToken': 'pending', 'code': '123456'}:
            return self.reply(200, {'success': True},
                              cookie='priceranger_token=session; Path=/api; HttpOnly; SameSite=Strict')
        return self.reply(401, {'error': 'Invalid email or password'})

    def do_GET(self):
        signed_in = 'priceranger_token=session' in (self.headers.get('Cookie') or '')
        if not signed_in and self.headers.get('Authorization') != 'Bearer personal-token':
            return self.reply(401, {'error': 'Access token required'})
        if self.path == '/api/band-receipts':
            return self.reply(200, {'assets': [{'asset': name} for name in self.payloads]})
        name = self.path.rsplit('/', 1)[-1]
        if self.path.startswith('/api/band-receipts/') and name in self.payloads:
            return self.reply(200, self.payloads[name])
        return self.reply(404, {'error': 'Asset not found'})


class BaselineTests(unittest.TestCase):
    def test_baselines_end_on_the_published_anchor_like_their_textbook_recursions(self):
        asset = check.Asset(synthetic_payload('AAA', 1, thin=True))
        i = len(asset.closes) - 5
        anchor = asset.closes[i - 1] * 1.001
        path = asset.closes[:i - 1] + [anchor]
        simple = [b / a - 1 for a, b in zip(path, path[1:])]

        total, var = 0.0, None
        for n, r in enumerate(simple, 1):
            total += r * r
            var = total / n if var is None else 0.05 * total / n + 0.10 * r * r + 0.85 * var
        self.assertAlmostEqual(asset.garch_sigma(i, anchor), math.sqrt(var), places=15)

        logs = [math.log(b / a) for a, b in zip(path, path[1:])]
        var = statistics.pvariance(logs[:60])
        for r in logs[60:]:
            var = 0.94 * var + 0.06 * r * r
        lo, hi = asset.riskmetrics_band(i, anchor)
        self.assertAlmostEqual(lo, anchor * math.exp(-check.Z * math.sqrt(var)), places=10)
        self.assertAlmostEqual(hi, anchor * math.exp(check.Z * math.sqrt(var)), places=10)

        settled = asset.closes
        s2 = statistics.pvariance([settled[j] / settled[j - 1] - 1 for j in range(1, len(settled)) if asset.within[j]][:30])
        for j in range(1, i):
            if asset.within[j]:
                s2 = 0.94 * s2 + 0.06 * simple[j - 1] ** 2
        self.assertAlmostEqual(asset.tod_base_sigma(i, anchor), math.sqrt(s2), places=15)

    def test_hour_profile_is_built_from_earlier_days_only(self):
        payloads = [synthetic_payload('AAA', 1), synthetic_payload('BBB', 2)]
        profile = check.hour_profiles([check.Asset(p) for p in payloads])['stock']
        day = max(profile)
        self.assertGreater(profile[day][9], 2 * profile[day][12])

        shock = random.Random(3)
        for payload in payloads:
            for bar in payload['bars']:
                if check.ny(datetime.strptime(bar[0], check.FMT)).date() >= day:
                    bar[1] *= shock.uniform(0.9, 1.1)
        self.assertEqual(check.hour_profiles([check.Asset(p) for p in payloads])['stock'][day], profile[day])


class TestStatisticsTests(unittest.TestCase):
    def test_positive_skill_and_t_mean_the_band_scored_lower(self):
        rows = [{'target_time': START + timedelta(hours=h), 'band': 1.0 + 0.1 * math.sin(h),
                 'ewma': 1.2 + 0.1 * math.cos(h)} for h in range(240)]
        result = check.paired(rows, 'ewma')
        mean_band = statistics.fmean(r['band'] for r in rows)
        mean_ewma = statistics.fmean(r['ewma'] for r in rows)
        self.assertAlmostEqual(result['skill_pct'], (1 - mean_band / mean_ewma) * 100)
        self.assertGreater(result['t'], 5)

    def test_benjamini_yekutieli_verdicts(self):
        screens = [{'p': 0.001, 'mean_difference': -1.0}, {'p': 0.02, 'mean_difference': -1.0},
                   {'p': 0.5, 'mean_difference': 1.0}, {'p': 0.004, 'mean_difference': 2.0},
                   {'p': None, 'mean_difference': -3.0}]
        check.by_correct(screens)
        harmonic = 1 + 1 / 2 + 1 / 3 + 1 / 4 + 1 / 5
        self.assertAlmostEqual(screens[0]['p_adjusted'], 0.001 * harmonic * 5)
        self.assertAlmostEqual(screens[3]['p_adjusted'], 0.004 * harmonic * 5 / 2)
        self.assertAlmostEqual(screens[1]['p_adjusted'], 0.02 * harmonic * 5 / 3)
        self.assertEqual([s['verdict'] for s in screens], ['better', 'undecided', 'undecided', 'worse', 'undecided'])


@unittest.skipUnless(importlib.util.find_spec('resvg_py') or importlib.util.find_spec('matplotlib'),
                     'no chart renderer installed')
class EndToEndTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('resvg_py'), 'resvg-py is not installed')
    def test_crypto_only_chart_escapes_labels_and_needs_no_matplotlib(self):
        payload = synthetic_payload('A&B', 1)
        payload['asset_class'] = 'crypto'
        with tempfile.TemporaryDirectory() as tmp, patch.dict('sys.modules', {'matplotlib': None, 'PIL': None}), \
                contextlib.redirect_stdout(io.StringIO()):
            out = Path(tmp) / 'check.png'
            check.run([payload], 'saved <receipts> & notes', out)
            self.assertTrue(out.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'))
            self.assertGreater(out.stat().st_size, 20_000)

    def test_grades_saved_receipts_and_writes_png_csv_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            payloads = [synthetic_payload('AAA', 1), synthetic_payload('BBB', 2, thin=True)]
            for payload in payloads:
                (tmp / f"{payload['asset']}.json").write_text(json.dumps(payload))
            out = tmp / 'check.png'
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                check.main(['--from-dir', str(tmp), '--end', '2026-10-08', '--out', str(out)])

            result = json.loads(out.with_suffix('.json').read_text())
            untraded = sum(not row[9] for payload in payloads for row in payload['rows'])
            self.assertEqual(result['meta']['skipped']['target bar did not trade'], untraded)
            self.assertLessEqual(result['meta']['last'], '2026-10-07')
            sessions = result['classes']['stock']['baselines']['tod_ewma']['sessions']
            self.assertGreater(sessions['first_after_gap']['hours'], 0)
            self.assertEqual(sum(sessions[k]['hours'] for k in sessions if k != 'all'), sessions['all']['hours'])
            with out.with_suffix('.csv').open() as fh:
                self.assertEqual(len(list(csv.DictReader(fh))), 2 * len(check.BASELINES))
            self.assertGreater(out.stat().st_size, 20_000)

    def test_logs_in_through_2fa_downloads_every_asset_and_prints_plain_ascii(self):
        # A band ten times too wide loses to every baseline, so the summary is full of minus signs.
        FakeApi.payloads = {p['asset']: p for p in (synthetic_payload('AAA', 1, band=0.05),
                                                    synthetic_payload('BBB', 2, thin=True, band=0.05))}
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeApi)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            tmp, stdout = Path(tmp), io.StringIO()
            environment = {'PRICERANGER_PASSWORD': 'secret', **{name: '' for name in check.TOKEN_VARIABLES}}
            with patch.dict(os.environ, environment), patch('builtins.input', return_value='123456') as code, \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
                check.main(['--api', f'http://127.0.0.1:{server.server_port}', '--email', 'pe@example.com',
                            '--save-dir', str(tmp / 'receipts'), '--end', '2026-10-08', '--out', str(tmp / 'check.png')])

            code.assert_called_once()
            for name, payload in FakeApi.payloads.items():
                self.assertEqual(json.loads((tmp / 'receipts' / f'{name}.json').read_text()), payload)
            result = json.loads((tmp / 'check.json').read_text())
            self.assertLess(result['classes']['stock']['baselines']['ewma']['median_skill_pct'], 0)
            self.assertIn('stock: 2 assets', stdout.getvalue())
            stdout.getvalue().encode('ascii')

    def test_personal_token_from_settings_needs_no_sign_in(self):
        FakeApi.payloads = {p['asset']: p for p in (synthetic_payload('AAA', 1), synthetic_payload('BBB', 2))}
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeApi)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for variable in ('PRICERANGER_API_TOKEN', 'PRICERANGER_MCP_TOKEN'):
            with self.subTest(variable=variable), tempfile.TemporaryDirectory() as tmp:
                environment = {**{name: '' for name in check.TOKEN_VARIABLES}, variable: ' personal-token '}
                with patch.dict(os.environ, environment), patch('builtins.input') as prompt, \
                        patch('getpass.getpass') as password, \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    check.main(['--api', f'http://127.0.0.1:{server.server_port}', '--end', '2026-10-08',
                                '--out', str(Path(tmp) / 'check.png')])
                prompt.assert_not_called()
                password.assert_not_called()
                self.assertEqual(json.loads((Path(tmp) / 'check.json').read_text())['meta']['assets'], 2)


if __name__ == '__main__':
    unittest.main()
