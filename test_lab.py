import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import urlopen

import priceranger_lab as lab
import starter_forward_timer as timer


class ModelLabTests(unittest.TestCase):
    def test_header_wordmark_is_served_locally_under_the_private_url(self):
        class Logo(HTMLParser):
            src = None
            icon = None

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'img' and attrs.get('alt') == 'PriceRangerAI':
                    self.src = attrs.get('src')
                if tag == 'link' and attrs.get('rel') == 'icon':
                    self.icon = attrs.get('href')

        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, str(lab.HERE / 'priceranger_lab.py'), 'serve', '--port', '0'],
            cwd=tmp, stdout=subprocess.PIPE, text=True,
        ) as server:
            try:
                base = server.stdout.readline().strip().split()[-1]
                logo = Logo()
                with urlopen(base, timeout=5) as page:
                    html_body = page.read().decode()
                    logo.feed(html_body)
                self.assertIsNotNone(logo.src)
                for element_id in ('planner-section', 'plan-side', 'plan-roi', 'plan-entry', 'plan-stop', 'plan-cost', 'plan-dd'):
                    self.assertIn(f'id="{element_id}"', html_body)
                self.assertIn('function planOrder(', html_body)
                self.assertIn('function replayStrategy(', html_body)
                image_url = urljoin(base, logo.src)
                self.assertTrue(image_url.startswith(base))
                with urlopen(image_url, timeout=5) as image:
                    self.assertEqual(image.headers.get_content_type(), 'image/png')
                    self.assertEqual(image.read(), (lab.HERE / 'pricerangerai-wordmark.png').read_bytes())
                with self.assertRaises(HTTPError) as refused:
                    urlopen(urljoin(base, '/' + logo.src), timeout=5)
                self.assertEqual(refused.exception.code, 404)
                self.assertEqual(logo.icon, 'favicon.svg')
                with urlopen(urljoin(base, logo.icon), timeout=5) as fav:
                    self.assertEqual(fav.headers.get_content_type(), 'image/svg+xml')
                    self.assertEqual(fav.read(), (lab.HERE / 'favicon.svg').read_bytes())
                with self.assertRaises(HTTPError) as fav_refused:
                    urlopen(urljoin(base, '/' + logo.icon), timeout=5)
                self.assertEqual(fav_refused.exception.code, 404)
            finally:
                server.terminate()

    def test_model_only_sees_settled_prefix_and_scores_non_overlapping_traded_targets(self):
        end = datetime(2025, 1, 18, tzinfo=timezone.utc)
        p = lab.synthetic_payload(4)
        p['rows'][300][9] = False
        entered = []

        class Probe:
            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                cutoff = target - 4 * lab.HOUR
                assert all(timer.parse_utc(b[0]) < cutoff for b in payload['bars'])
                assert all(timer.parse_utc(r[1]) < cutoff for r in payload['rows'])
                assert 'generated_at_utc' not in payload
                entered.append(target)
                return {'lo': lo, 'hi': hi}

        before = lab.evaluate(p, Probe, end, 1000, 7)
        changed = deepcopy(p)
        for r in changed['rows']:
            if timer.parse_utc(r[1]) >= end:
                r[8] *= 100
        self.assertEqual(lab.evaluate(changed, Probe, end, 1000, 7), before)
        times = [timer.parse_utc(r['target']) for r in before]
        self.assertGreater(len(times), 24)
        self.assertLess(max(times), end)
        self.assertNotIn(timer.parse_utc(p['rows'][300][1]), times)
        self.assertTrue(all(b - a >= 4 * lab.HOUR for a, b in zip(times, times[1:])))
        self.assertTrue(all(row['model_is'] == row['band_is'] for row in before))
        self.assertEqual(lab.summary(before)['vs_band_pct'], 0)
        self.assertFalse(lab.summary(before)['pass'])

    def test_missing_ewma_uses_only_paired_rows_and_bad_prediction_is_not_a_pass(self):
        p = lab.synthetic_payload(1)
        p['rows'][-1][6:8] = [None, None]
        model, _ = lab.model_file(lab.HERE / 'lab_volatility.py')
        end = datetime(2025, 2, 1, tzinfo=timezone.utc)
        rows = lab.evaluate(p, model, end, 2, 1)
        s = lab.summary(rows)
        self.assertEqual(s['ewma_n'], 1)
        self.assertAlmostEqual(s['vs_ewma_pct'], 100 * (1 - rows[0]['model_is'] / rows[0]['ewma_is']))
        with patch.object(model, 'predict_live', return_value={'lo': float('nan'), 'hi': 999}):
            with self.assertRaisesRegex(ValueError, 'finite'):
                lab.evaluate(p, model, end, 1, 1)

    def test_watch_detects_appends_and_checks_both_local_seals_and_their_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock')
            feed = lab.Feed(args.runs_dir, args.ledger_dir, True)
            feed.refresh()
            lab.seed_demo(args)
            feed.refresh()
            state = json.loads(feed.body)
            self.assertEqual(len(state['runs']), 4)
            self.assertEqual(state['errors'], [])
            self.assertEqual([(c['graded'], c['settled']) for c in state['clocks']], [(1, 1), (1, 1)])
            old_revision = feed.revision
            lab.event(args, 'agent.note', 'Model saved')
            feed.refresh()
            self.assertGreater(feed.revision, old_revision)
            self.assertEqual(json.loads(feed.body)['events'][-1]['message'], 'Model saved')
            path = next(args.ledger_dir.glob('*/settlements/*/*.json'))
            bad = timer.verify_sealed(path)
            bad['issue_sha256'] = 'wrong parent'
            path.write_text(json.dumps(timer.seal(bad)))
            feed.refresh()
            state = json.loads(feed.body)
            self.assertIn('does not match issue', state['errors'][0])
            self.assertEqual(sum(c['graded'] for c in state['clocks']), 1)
            bad['sha256'] = 'wrong checksum'
            path.write_text(json.dumps(bad))
            feed.refresh()
            self.assertIn('corrupted seal', json.loads(feed.body)['errors'][0])

    def test_unchanged_seals_are_verified_once_and_new_ones_are_seen_by_the_cheap_poll(self):
        # A long-running forward clock holds tens of thousands of seals; re-hashing all of them every two seconds
        # kept the dashboard busy for over a minute per pass.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock')
            lab.seed_demo(args)
            feed = lab.Feed(args.runs_dir, args.ledger_dir, True)
            with patch.object(timer, 'verify_sealed', wraps=timer.verify_sealed) as checks:
                feed.refresh()
                first = checks.call_count
                self.assertGreater(first, 0)
                lab.event(args, 'agent.note', 'Touch the runs only')
                feed.refresh()
                self.assertEqual(checks.call_count, first, 'an unchanged seal is not re-hashed')
            revision = feed.revision
            feed.refresh(full=False)
            self.assertEqual(feed.revision, revision, 'an idle poll does not rebuild')
            issue = next(args.ledger_dir.glob('*/issues/*/*.json'))
            extra = timer.verify_sealed(issue)
            extra['target_time_utc'] = '2025-02-03 00:00:00'
            extra.pop('sha256')
            tmp_file = issue.with_name('incoming.tmp')
            tmp_file.write_text(json.dumps(timer.seal(extra)))
            tmp_file.replace(issue.with_name('20250203T00.json'))
            feed.refresh(full=False)
            self.assertGreater(feed.revision, revision, 'an atomic write is seen without a full sweep')
            self.assertEqual(sum(c['sealed'] for c in json.loads(feed.body)['clocks']), 3)
            bad = timer.verify_sealed(issue)
            bad['anchor'] = 1.0
            issue.write_text(json.dumps(bad))
            feed.swept -= lab.Feed.FULL_SWEEP_SECONDS
            feed.refresh(full=False)
            self.assertIn('corrupted seal', json.loads(feed.body)['errors'][0], 'the periodic sweep still re-verifies')

    def test_model_notes_need_plain_english_and_the_math_and_are_pinned_to_the_model_version(self):
        self.assertEqual(lab.check_notes('## Plain English\nIt widens.\n\n## The math\n$w = z\\sigma$'), [])
        self.assertEqual(lab.check_notes('## plain english\nIt widens.'), ['needs a non-empty "## The math" section'])
        self.assertEqual(len(lab.check_notes('# Title only')), 2)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock')
            lab.seed_demo(args)
            feed = lab.Feed(args.runs_dir, args.ledger_dir, True)
            feed.refresh()
            state = json.loads(feed.body)
            for name in ('lab_volatility', 'lab_quantile'):
                _, digest = lab.model_file(lab.HERE / f'{name}.py')
                text = state['notes'][f'{name}-{digest[:12]}']['text']
                self.assertEqual(lab.check_notes(text), [], f'{name}.md is the example every member copies')
            model = root / 'my_model.py'
            model.write_text((lab.HERE / 'lab_volatility.py').read_text())
            runs = ['--runs-dir', str(args.runs_dir)]
            with patch('sys.stdout'):
                self.assertEqual(lab.main(['notes', '--model', str(model), *runs]), 1, 'no notes file is a failure')
            model.with_suffix('.md').write_text('## Plain English\nRecent moves, scaled.\n')
            with patch('sys.stdout'):
                self.assertEqual(lab.main(['notes', '--model', str(model), *runs]), 1, 'the math is required too')
            model.with_suffix('.md').write_text('## Plain English\nRecent moves, scaled.\n\n## The math\n$$w = z\\hat\\sigma\\sqrt{h}$$\n')
            with patch('sys.stdout'):
                self.assertEqual(lab.main(['notes', '--model', str(model), *runs]), 0)
            _, digest = lab.model_file(model)
            feed.refresh(full=False)
            self.assertIn('$$w', json.loads(feed.body)['notes'][f'my_model-{digest[:12]}']['text'])
            model.write_text(model.read_text() + '\n# changed\n')
            _, changed = lab.model_file(model)
            self.assertNotEqual(changed[:12], digest[:12], 'edited code gets its own pinned notes, not the old ones')

    def test_forward_tracks_carry_a_day_level_test_against_the_band(self):
        self.assertEqual(lab.day_proof({'2026-12-01': [10.0, 9.0]})['t'], None, 'one day is not a test')
        days = {f'2026-12-{d:02d}': [10.0, 10.0 - 0.5 - 0.1 * (d % 3)] for d in range(1, 13)}
        proof = lab.day_proof(days)
        self.assertEqual((proof['days'], proof['days_better']), (12, 12))
        self.assertGreater(proof['t'], 2)
        mixed = lab.day_proof({f'2026-12-{d:02d}': [10.0, 10.0 + (1 if d % 2 else -1)] for d in range(1, 13)})
        self.assertLess(abs(mixed['t']), 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock')
            lab.seed_demo(args)
            state = lab.snapshot(args.runs_dir, args.ledger_dir, lab.inventory(args.runs_dir, args.ledger_dir))
            self.assertEqual({t['days'] for t in state['tracks'].values()}, {1})
            self.assertEqual(set(state['tracks']), {c['model'] for c in state['clocks']})

    def test_connection_status_requires_successful_reads_not_token_presence(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(runs_dir=Path(tmp))
            with patch.object(timer, 'resolve_token', return_value='fixture-secret'), \
                    patch.object(lab, 'read_index', return_value=['BTC', 'ETH']), \
                    patch.object(timer, '_mcp_call_stdlib', side_effect=ValueError('bad fixture-secret')):
                self.assertEqual(lab.connect(args), 1)
            saved = (args.runs_dir / 'connection.json').read_text()
            self.assertNotIn('fixture-secret', saved)
            self.assertTrue(json.loads(saved)['REST']['ok'])
            self.assertFalse(json.loads(saved)['MCP']['ok'])


if __name__ == '__main__':
    unittest.main()
