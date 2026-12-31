import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

import priceranger_lab as lab
import starter_forward_timer as timer


class ModelLabTests(unittest.TestCase):
    def lifecycle_workspace(self, root):
        args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock', assets=['SIM'],
                                  horizon=4, band='sim_tight', points=3, warmup_days=7, note='', fee_bps=None)
        path = lab.HERE / 'lab_volatility.py'
        model, digest = lab.model_file(path)
        lab.attach_notes(args, path, model, digest)
        p = lab.library_payload(lab.synthetic_payload(4), lab.DEMO_BAND)
        end = datetime(2025, 2, 1, tzinfo=timezone.utc)
        replay = lab.save_run(args, model, digest, [p], end, 'Synthetic replay')
        key = f'{model.__name__}-{digest[:12]}@sim_tight'
        a, t, price, _, lo, hi, *_ = p['rows'][-2]
        live = dict(target_utc=timer.parse_utc(t), anchor=price, band_lo=lo, band_hi=hi, band=args.band)
        issued = timer.parse_utc(a) + lab.HOUR
        status, seal = timer.issue_sealed_forecast(args.ledger_dir, key, model, 'SIM', p, live, now_utc=issued, horizon=4)
        self.assertEqual(status, 'sealed')
        return args, model, digest, p, replay, key, seal, live, issued, end

    def test_last_active_replay_pauses_only_its_track_and_existing_issues_can_settle(self):
        with tempfile.TemporaryDirectory() as tmp:
            args, model, digest, p, first, key, seal, live, issued, end = self.lifecycle_workspace(Path(tmp))
            second = lab.save_run(args, model, digest, [p], end, 'Synthetic replay')
            original = seal.read_bytes()
            history = (args.runs_dir / 'history.jsonl').read_bytes()
            track = key + '_h4'
            feed = lab.Feed(args.runs_dir, args.ledger_dir, False)
            feed.refresh()
            attempts = json.loads(feed.body)['attempts']
            lab.manage(args, 'archive', run_id=first['id'], confirm=True)
            self.assertEqual(timer.track_status(args.ledger_dir, track), 'active')
            lab.manage(args, 'delete', run_id=second['id'], confirm=True)
            feed.refresh(full=False)
            state = json.loads(feed.body)
            self.assertEqual([(r['id'], r['status']) for r in state['runs']], [(first['id'], 'archived')])
            self.assertEqual(state['tracks'][track]['status'], 'archived')
            for other in (key, key.split('@')[0] + '_h4', 'lab_volatility-aaaaaaaaaaaa@sim_tight_h4'):
                self.assertEqual(timer.track_status(args.ledger_dir, other), 'active')
            with patch.object(lab, 'receipts', return_value=p), patch('sys.stdout'), \
                    patch.object(timer, 'fetch_live_band', side_effect=AssertionError('no new live lookup')), \
                    patch.object(model, 'predict_live', side_effect=AssertionError('no inference')):
                lab.forward_tick(args, model, key, digest, 'unused')
                self.assertFalse(timer.pending(args.ledger_dir, track, 'SIM'))
                self.assertEqual(timer.issue_sealed_forecast(args.ledger_dir, key, model, 'OTHER', p, live,
                                                            now_utc=issued, horizon=4), ('archived', None))
            lab.manage(args, 'restore', track=track, confirm=True)
            self.assertEqual(timer.track_status(args.ledger_dir, track), 'active')
            with self.assertRaisesRegex(ValueError, 'Deleted'):
                lab.manage(args, 'restore', run_id=second['id'], confirm=True)
            lab.manage(args, 'delete', run_id=first['id'], confirm=True)
            feed.refresh(full=False)
            state = json.loads(feed.body)
            self.assertEqual((state['runs'], state['clocks'], state['tracks'], state['notes']), ([], [], {}, {}))
            self.assertEqual(state['attempts'], attempts)
            self.assertEqual(seal.read_bytes(), original)
            self.assertEqual((args.runs_dir / 'history.jsonl').read_bytes(), history)
            proof = lab.snapshot(args.runs_dir, args.ledger_dir, lab.inventory(args.runs_dir, args.ledger_dir))
            self.assertEqual(proof['tracks'][track]['graded'], 1)
            self.assertEqual(proof['tracks'][track]['status'], 'deleted')
            with self.assertRaisesRegex(ValueError, 'deleted'):
                lab.save_run(args, model, digest, [p], end, 'Synthetic replay')

    def test_retiring_a_track_during_inference_blocks_the_in_flight_seal(self):
        with tempfile.TemporaryDirectory() as tmp:
            args, model, _, p, _, key, _, live, issued, _ = self.lifecycle_workspace(Path(tmp))
            def retire(*_):
                lab.manage(args, 'delete', track=key + '_h4', confirm=True)
                return {'lo': live['band_lo'], 'hi': live['band_hi']}
            with patch.object(model, 'predict_live', side_effect=retire):
                self.assertEqual(timer.issue_sealed_forecast(args.ledger_dir, key, model, 'OTHER', p, live,
                                                            now_utc=issued, horizon=4), ('deleted', None))
            self.assertEqual(len(list(args.ledger_dir.glob('*/issues/*/*.json'))), 1)
            (args.ledger_dir / timer.LIFECYCLE).write_text('{}')
            with self.assertRaisesRegex(ValueError, 'lifecycle'):
                timer.issue_sealed_forecast(args.ledger_dir, key, model, 'OTHER', p, live, now_utc=issued, horizon=4)

    def test_dashboard_changes_need_private_url_origin_confirmation_and_writable_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            args, _, _, _, run, key, *_ = self.lifecycle_workspace(Path(tmp))
            options = ['--runs-dir', str(args.runs_dir), '--ledger-dir', str(args.ledger_dir)]
            for readonly in (True, False):
                cmd = [sys.executable, str(lab.HERE / 'priceranger_lab.py'), 'serve', '--port', '0', *options]
                with subprocess.Popen(cmd + (['--read-only'] if readonly else []), stdout=subprocess.PIPE, text=True) as server:
                    try:
                        base = server.stdout.readline().strip().split()[-1]
                        origin = urljoin(base, '/').rstrip('/')
                        def post(host=origin, confirm=True, destination=base, target=run['id']):
                            req = Request(destination + 'manage', json.dumps({
                                'run': target, 'action': 'archive', 'confirm': confirm}).encode(),
                                {'Content-Type': 'application/json', 'X-Lab-Action': 'manage', 'Origin': host})
                            with urlopen(req, timeout=5) as response:
                                return json.load(response)
                        with self.assertRaises(HTTPError):
                            post(host='https://unrelated.example')
                        with self.assertRaises(HTTPError):
                            post(destination=origin + '/')
                        with self.assertRaises(HTTPError):
                            post(confirm=False)
                        with self.assertRaises(HTTPError):
                            post(target='../unknown')
                        if readonly:
                            with self.assertRaises(HTTPError):
                                post()
                        self.assertEqual(timer.track_status(args.ledger_dir, key + '_h4'), 'active')
                        if not readonly:
                            self.assertEqual(post()['track_status'], 'archived')
                    finally:
                        server.terminate()
            command = ['manage', 'restore', '--track', key + '_h4', *options]
            with patch('sys.stdout'), patch('sys.stderr'):
                lab.main(command)
                self.assertEqual(timer.track_status(args.ledger_dir, key + '_h4'), 'archived')
                lab.main([*command, '--yes'])
                self.assertEqual(timer.track_status(args.ledger_dir, key + '_h4'), 'active')

    def test_attempt_family_is_declared_or_inferred_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', horizon=1, points=2, warmup_days=7,
                                      note='Compare to a neural net', band='sim_tight')
            payload = lab.library_payload(lab.synthetic_payload(1), lab.DEMO_BAND)
            model, digest = lab.model_file(lab.HERE / 'lab_volatility.py')
            end = datetime(2025, 2, 1, tzinfo=timezone.utc)
            lab.save_run(args, model, digest, [payload], end, 'Synthetic replay')
            model.MODEL_FAMILY = 'tree'
            lab.save_run(args, model, digest, [payload], end, 'Synthetic replay')
            history = args.runs_dir / 'history.jsonl'
            original = history.read_bytes()
            state = lab.snapshot(args.runs_dir, root / 'clock', lab.inventory(args.runs_dir, root / 'clock'))
            first, second = state['runs']
            self.assertEqual((first['model_family'], first['family_inferred']), ('statistical', True))
            self.assertEqual(second['model_family'], 'tree')
            self.assertNotIn('family_inferred', second)
            model.MODEL_FAMILY = 'typo'
            with self.assertRaisesRegex(ValueError, 'MODEL_FAMILY'):
                lab.save_run(args, model, digest, [payload], end, 'Synthetic replay')
            self.assertEqual(history.read_bytes(), original)

    def test_badges_distinguish_hybrids_and_do_not_match_substrings(self):
        self.assertEqual(lab.infer_family('lab_qiskit_hybrid'), 'quantum_hybrid')
        self.assertEqual(lab.infer_family('lab_qiskit'), 'quantum')
        self.assertEqual(lab.infer_family('starter_neural_model'), 'neural')
        self.assertEqual(lab.infer_family('starter_tree_model'), 'tree')
        self.assertEqual(lab.infer_family('street_network'), 'custom')

    @unittest.skipUnless(importlib.util.find_spec('qiskit'), 'requires the Lab research stack')
    def test_qiskit_demo_seals_and_grades_both_models_after_matched_replay(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(lab, 'serve') as serve:
            def inspect(args, demo):
                self.assertTrue(demo)
                files = lab.inventory(args.runs_dir, args.ledger_dir)
                state = lab.snapshot(args.runs_dir, args.ledger_dir, files, demo=True)
                self.assertEqual(state['errors'], [])
                self.assertEqual(len(state['clocks']), 6)
                for h in (1, 4):
                    runs = {r['model']: r for r in state['runs'] if r['horizon'] == h}
                    self.assertEqual(set(runs), {'lab_volatility', 'lab_qiskit', 'lab_qiskit_hybrid'})
                    targets = [r['target'] for r in runs['lab_volatility']['assets']['SIM']['series']]
                    for name in ('lab_qiskit', 'lab_qiskit_hybrid'):
                        run = runs[name]
                        self.assertEqual([r['target'] for r in run['assets']['SIM']['series']], targets)
                        self.assertEqual(run['summary']['fallbacks'], 0)
                        key = f"{name}-{run['model_sha256'][:12]}"
                        self.assertEqual(lab.check_notes(state['notes'][key]['text']), [])
                        clock = next(c for c in state['clocks'] if c['model'] == timer.ledger_key(key, h))
                        self.assertEqual((clock['sealed'], clock['graded']), (1, 1))
                        issued = clock['recent'][0]
                        self.assertIn('statevector', issued['backend'])
                        self.assertIsNone(issued['trade'])
                        self.assertGreater(datetime.fromisoformat(issued['issued']), timer.parse_utc(targets[-1]))

            serve.side_effect = inspect
            self.assertEqual(lab.main(['serve', '--demo', '--qiskit', '--ledger-dir', tmp, '--runs-dir', tmp]), 0)
            serve.assert_called_once()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    @unittest.skipUnless(importlib.util.find_spec('qiskit'), 'requires the Lab research stack')
    def test_qiskit_models_replay_the_sealed_forecast_and_declare_short_history(self):
        p = lab.library_payload(lab.synthetic_payload(1), lab.DEMO_BAND)
        _, t, price, _, lo, hi, *_ = p['rows'][-3]
        target = timer.parse_utc(t)
        predictions = {}
        for name in ('lab_qiskit', 'lab_qiskit_hybrid'):
            model, digest = lab.model_file(lab.HERE / f'{name}.py')
            short = model.predict_live(dict(p, rows=[], bars=[]), price, lo, hi, target)
            self.assertTrue(short['fallback'])
            self.assertEqual((short['lo'], short['hi']), (lo, hi))
            replay = lab.evaluate(p, model, target + lab.HOUR, 1, 7)[0]
            self.assertFalse(replay['unchanged'])
            baseline = lab.evaluate(lab.synthetic_payload(1), model, target + lab.HOUR, 1, 7)[0]
            if name == 'lab_qiskit':
                self.assertEqual(replay['candidate'], baseline['candidate'])
            else:
                self.assertNotEqual(replay['candidate'], baseline['candidate'])
            with tempfile.TemporaryDirectory() as tmp:
                live = dict(target_utc=target, anchor=price, band_lo=lo, band_hi=hi, band='sim_tight')
                key = f'{name}-{digest[:12]}@sim_tight'
                status, path = timer.issue_sealed_forecast(Path(tmp), key, model, 'SIM', p, live, now_utc=target)
                self.assertEqual(status, 'sealed')
                issue = timer.verify_sealed(path)
                self.assertEqual(issue['candidate_band'], replay['candidate'])
                self.assertEqual(issue['band'], 'sim_tight')
                predictions[name] = replay['candidate']
        self.assertNotEqual(predictions['lab_qiskit'], predictions['lab_qiskit_hybrid'])

    def test_a_kept_url_key_survives_a_restart_and_an_unsafe_one_is_refused(self):
        self.assertNotEqual(lab.url_key(None), lab.url_key(None))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'key'
            first = lab.url_key(path)
            self.assertEqual((lab.url_key(path), len(first)), (first, 32))
            if os.name != 'nt':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                path.chmod(0o644)
                with self.assertRaisesRegex(ValueError, 'other users'):
                    lab.url_key(path)
                path.chmod(0o600)
            path.write_text('../short')
            with self.assertRaisesRegex(ValueError, 'does not hold'):
                lab.url_key(path)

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
                for element_id in ('loop', 'loop-steps', 'loop-next', 'planner-section', 'plan-side', 'plan-roi', 'plan-entry', 'plan-stop', 'plan-cost', 'plan-dd'):
                    self.assertIn(f'id="{element_id}"', html_body)
                self.assertIn('function renderLoop(', html_body)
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

    def test_a_named_host_can_reach_the_dashboard_without_disabling_the_check(self):
        # A NAS or home server serves the dashboard to another machine by naming its host header;
        # everything unnamed must still be refused, because that refusal is the anti-rebinding guard.
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, str(lab.HERE / 'priceranger_lab.py'), 'serve', '--demo',
             '--allow-hosts', 'nas.local', '--port', '0'],
            cwd=tmp, stdout=subprocess.PIPE, text=True,
        ) as server:
            try:
                url = server.stdout.readline().strip().split()[-1]
                with urlopen(Request(url, headers={'Host': 'nas.local'}), timeout=5) as page:
                    self.assertEqual(page.status, 200)
                with self.assertRaises(HTTPError) as refused:
                    urlopen(Request(url, headers={'Host': 'elsewhere.example'}), timeout=5)
                self.assertEqual(refused.exception.code, 403)
            finally:
                server.terminate()

    def test_request_host_normalises_names_ports_and_literals(self):
        self.assertEqual(lab.request_host('NAS.local:8765'), 'nas.local')
        self.assertEqual(lab.request_host('nas.local'), 'nas.local')
        self.assertEqual(lab.request_host('[fe80::1]:8765'), '[fe80::1]')
        self.assertEqual(lab.request_host('[fe80::1]'), '[fe80::1]')
        self.assertEqual(lab.request_host(None), '')

    def test_allowed_hosts_are_matched_case_insensitively(self):
        # Browsers send the host as typed, so a name given in one case must match the other.
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, str(lab.HERE / 'priceranger_lab.py'), 'serve', '--demo',
             '--allow-hosts', 'NAS.local', '--port', '0'],
            cwd=tmp, stdout=subprocess.PIPE, text=True,
        ) as server:
            try:
                url = server.stdout.readline().strip().split()[-1]
                for sent in ('nas.local', 'NAS.LOCAL', 'Nas.Local:8765'):
                    with urlopen(Request(url, headers={'Host': sent}), timeout=5) as page:
                        self.assertEqual(page.status, 200)
            finally:
                server.terminate()

    def test_an_ipv6_host_literal_can_be_allowed(self):
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, str(lab.HERE / 'priceranger_lab.py'), 'serve', '--demo',
             '--allow-hosts', '[fe80::1]', '--port', '0'],
            cwd=tmp, stdout=subprocess.PIPE, text=True,
        ) as server:
            try:
                url = server.stdout.readline().strip().split()[-1]
                with urlopen(Request(url, headers={'Host': '[fe80::1]:8765'}), timeout=5) as page:
                    self.assertEqual(page.status, 200)
                with self.assertRaises(HTTPError) as refused:
                    urlopen(Request(url, headers={'Host': '[fe80::2]:8765'}), timeout=5)
                self.assertEqual(refused.exception.code, 403)
            finally:
                server.terminate()

    def test_a_container_can_listen_on_all_interfaces_and_still_print_the_loopback_url(self):
        # Inside Docker the published port arrives on the container's own interface, not its loopback.
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, str(lab.HERE / 'priceranger_lab.py'), 'serve', '--demo', '--bind', '0.0.0.0', '--port', '0'],
            cwd=tmp, stdout=subprocess.PIPE, text=True,
        ) as server:
            try:
                url = server.stdout.readline().strip().split()[-1]
                self.assertTrue(url.startswith('http://127.0.0.1:'))
                with urlopen(url, timeout=5) as page:
                    self.assertEqual(page.status, 200)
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

    def test_a_model_that_hands_back_the_published_band_is_reported_as_unchanged(self):
        # Keeping the band is a legitimate answer (a "keep the band, decide the trade" model does exactly
        # that), so an exact copy is not a fallback: it is reported as unchanged, and a run where every
        # row is one says so instead of leaving a 0.00% tie to be read as a result.
        end = datetime(2025, 1, 18, tzinfo=timezone.utc)
        p = lab.synthetic_payload(4)

        class Echo:
            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                return {'lo': lo, 'hi': hi}

        rows = lab.evaluate(p, Echo, end, 1000, 7)
        self.assertTrue(rows)
        self.assertTrue(all(r['unchanged'] for r in rows))
        self.assertFalse(any(r['fallback'] for r in rows))
        s = lab.summary(rows)
        self.assertEqual(s['unchanged'], s['n'])
        self.assertEqual(s['fallbacks'], 0)
        self.assertFalse(s['pass'])
        self.assertIn('measured nothing', s['note'])

    def test_a_declared_fallback_is_still_counted_as_one(self):
        end = datetime(2025, 1, 18, tzinfo=timezone.utc)
        p = lab.synthetic_payload(4)

        class Declared:
            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                return {'lo': lo, 'hi': hi, 'backend': 'fallback_short_history'}

        rows = lab.evaluate(p, Declared, end, 1000, 7)
        self.assertTrue(rows)
        self.assertTrue(all(r['fallback'] for r in rows))
        self.assertEqual(lab.summary(rows)['fallbacks'], len(rows))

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
            self.assertEqual(len(state['runs']), 7)
            self.assertEqual([r.get('band') for r in state['runs'] if r['horizon'] == 4], ['sim_tight', None, None, None],
                             'one attempt is graded against a library band; the baseline is the default')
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

    def test_an_unchanged_seal_is_remembered_but_an_edited_moved_or_deleted_one_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs, ledger = Path(tmp) / 'runs', Path(tmp) / 'ledger'
            record = {'model': 'm-1', 'asset': 'BTC', 'horizon_hours': 1, 'target_time_utc': '2026-12-01 10:00:00',
                      'target_end_utc': '2026-12-01 11:00:00', 'issued_at_utc': '2026-12-01T10:05:00+00:00', 'anchor': 100.0,
                      'published_band': [99.0, 101.0], 'candidate_band': [99.5, 100.5]}
            path = ledger / 'm-1' / 'issues' / 'BTC' / '20261201T10.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(timer.seal(record)))

            def look():
                state = lab.snapshot(runs, ledger, lab.inventory(runs, ledger))
                return sum(c['sealed'] for c in state['clocks']), state['errors']
            self.assertEqual(look(), (1, []))
            with patch.object(timer, 'verify_sealed', side_effect=AssertionError('read again')):
                self.assertEqual(look(), (1, []))
            wrong = ledger / 'm-1' / 'issues' / 'ETH' / path.name
            wrong.parent.mkdir()
            wrong.write_bytes(path.read_bytes())
            self.assertEqual((look()[0], 'identity mismatch' in look()[1][0]), (1, True))
            wrong.unlink()
            written = path.stat().st_mtime_ns
            path.write_text(path.read_text().replace('100.5', '100.9'))
            os.utime(path, ns=(written, written + 10**9))   # as any later edit; this one can land in the same clock tick
            self.assertEqual((look()[0], len(look()[1])), (0, 1))
            path.unlink()
            self.assertEqual(look(), (0, []))

    def test_a_slow_rebuild_rests_longer_and_a_quick_one_does_not(self):
        feed = lab.Feed(Path('runs'), Path('ledger'), True)
        waits = []
        for feed.took in (0.05, 1.5, 9.0):
            waits.append(feed.rest())
        self.assertEqual(waits, [2.0, 15.0, 30.0])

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
            for name in ('lab_volatility', 'lab_quantile', 'lab_trend_trade'):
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
            # Every day weighs the same, so a day still in progress must not move the test.
            last = max(t['last_day'] for t in state['tracks'].values())
            with patch.object(lab.timer, 'utc_now', return_value=lab.timer.parse_utc(f'{last} 23:00:00')):
                early = lab.snapshot(args.runs_dir, args.ledger_dir, lab.inventory(args.runs_dir, args.ledger_dir))
            for track in early['tracks'].values():
                self.assertEqual((track['days'], track['strategy']['days'], track['last_day']), (0, 0, None))
                self.assertTrue(track['graded'])

    def test_trades_fill_after_the_seal_and_exits_are_settled_conservatively(self):
        decided = datetime(2026, 12, 1, 10, 0, 30, tzinfo=timezone.utc)

        def bars(*ohlc):
            # The 10:00 bar opened before the decision, so every window starts at 11:00.
            return [[f'2026-12-01 {10 + i:02d}:00:00', *row, 1.0] for i, row in enumerate([(99, 100, 98, 99), *ohlc])]

        long = {'side': 'long', 'entry': None, 'take_profit': 103.0, 'stop': 97.0}
        hit = timer.settle_trade(long, bars((100, 101, 99, 100.5), (100.5, 103.5, 100, 103.2)), decided, 2, 5)
        self.assertEqual((hit['entry_bar_utc'], hit['entry_price'], hit['exit_reason']), ('2026-12-01 11:00:00', 100, 'take_profit'))
        self.assertAlmostEqual(hit['net_bps'], 300 - 10)
        both = timer.settle_trade(long, bars((100, 104, 96, 101)), decided, 1, 5)
        self.assertEqual((both['exit_reason'], both['exit_price']), ('stop', 97.0), 'a bar reaching both counts the stop')
        gap = timer.settle_trade(long, bars((100, 100.5, 99.5, 100), (95, 96, 94, 95.5)), decided, 2, 5)
        self.assertEqual((gap['exit_reason'], gap['exit_price']), ('stop', 95), 'a gap through the stop exits at the open')
        self.assertIsNone(timer.settle_trade(long, bars((100, 101, 99, 100.5)), decided, 2, 5), 'waits for every bar')

        limit = {'side': 'long', 'entry': 99.0, 'take_profit': 102.0, 'stop': 97.0}
        missed = timer.settle_trade(limit, bars((100, 101, 99.5, 100.5), (100.5, 102, 99.2, 101)), decided, 2, 5)
        self.assertEqual((missed['filled'], missed['net_bps']), (False, 0.0))
        mid = timer.settle_trade(limit, bars((100, 102.5, 98.8, 101), (101, 101.5, 100, 101.2)), decided, 2, 5)
        self.assertEqual((mid['entry_price'], mid['exit_reason'], mid['exit_price']), (99.0, 'time', 101.2),
                         'no take-profit in the bar a limit filled in: the order inside the bar is unknown')
        opened = timer.settle_trade(limit, bars((98.5, 99.5, 98, 99)), decided, 1, 0)
        self.assertEqual(opened['entry_price'], 98.5, 'a bar opening through the limit fills at its open')
        held = timer.settle_trade(limit, bars((98.5, 103, 98, 99)), decided, 1, 0)
        self.assertEqual((held['exit_reason'], held['exit_price']), ('take_profit', 102.0),
                         'filled at the open, the whole bar is after the fill, as for a market order')
        sold = timer.settle_trade({'side': 'short', 'entry': 101.0, 'take_profit': 98.0, 'stop': 103.0},
                                  bars((100, 101.5, 99, 100.5)), decided, 1, 0)
        self.assertEqual((sold['entry_price'], sold['exit_reason']), (101.0, 'time'), 'a short limit filled mid-bar too')
        aged = bars((100, 101, 99, 100.5), (100.5, 103.5, 100, 103.2))[2:]
        self.assertIsNone(timer.settle_trade(long, aged, decided, 1, 5),
                          'bars that no longer reach back to the decision are not the order’s bars')

        short = timer.settle_trade({'side': 'short', 'entry': None, 'take_profit': 97.0, 'stop': 103.0},
                                   bars((100, 100.5, 96.5, 97.5)), decided, 1, 0)
        self.assertEqual(short['exit_reason'], 'take_profit')
        self.assertAlmostEqual(short['net_bps'], 300)
        self.assertEqual(timer.settle_trade({'side': 'flat'}, [], decided, 1, 5)['net_bps'], 0.0)
        for bad in ({'side': 'buy'}, {'side': 'long', 'stop': 101.0}, {'side': 'short', 'take_profit': 101.0},
                    {'side': 'long', 'entry': float('nan')}, {'side': 'long', 'stop': True}):
            with self.assertRaises(ValueError):
                timer.check_trade(bad, 100.0)

    def test_a_rolling_trade_is_held_while_each_later_seal_moves_its_sell(self):
        def at(hour, minute=57):
            return datetime(2026, 12, 1, hour, minute, tzinfo=timezone.utc)

        def bars(*ohlc):
            return [[f'2026-12-01 {10 + i:02d}:00:00', *row, 1.0] for i, row in enumerate([(100, 100, 100, 100), *ohlc])]

        order = timer.check_trade({'side': 'long', 'entry': 99, 'take_profit': 102, 'roll_until': '2026-12-01 14:00:00'}, 100.0)
        day = bars((100, 103, 98, 99), (99, 101, 98, 100), (100, 100.5, 97, 98))
        moved = timer.settle_trade(order, day, at(10), 1, 0, [(at(11), 100.8), (at(12), 99.5)])
        self.assertEqual((moved['exit_bar_utc'], moved['exit_price']), ('2026-12-01 12:00:00', 100.8),
                         'not sold in the hour it was bought, nor at the first target, but at the one sealed before 12:00')
        late = timer.settle_trade(order, day, at(10), 1, 0, [(at(12, 1), 100.8), (at(12), 100.4)])
        self.assertEqual((late['exit_bar_utc'], late['exit_price']), ('2026-12-01 13:00:00', 100.4),
                         'a seal made after a bar opened cannot sell in that bar')
        kept = timer.settle_trade(order, day, at(10), 1, 0)
        self.assertEqual((kept['exit_reason'], kept['exit_price']), ('time', 98), 'closed at the last bar before roll_until')
        self.assertIsNone(timer.settle_trade(order, day[:-1], at(10), 1, 0), 'waits for the whole hold')
        missed = timer.settle_trade(order, bars((100, 101, 99.5, 100), (100, 100, 90, 95), (95, 95, 95, 95)), at(10), 1, 0)
        self.assertEqual((missed['filled'], missed['drift_bps']), (False, 0.0), 'the entry only works in its own hour')
        moves = [(at(9), 'long', 1.0), (at(11), 'flat', 2.0), (at(12), 'short', 3.0), (at(12), 'long', 4.0), (at(14, 0), 'long', 5.0)]
        self.assertEqual(timer.rolls_after(order, at(10), moves), [(at(11), 2.0), (at(12), 4.0)])
        self.assertEqual(timer.check_trade({'side': 'flat', 'take_profit': 101}, 100.0), {'side': 'flat', 'take_profit': 101.0})
        for bad in ({'side': 'long', 'roll_until': '2026-12-01 14:00:00'},
                    {'side': 'long', 'take_profit': 102, 'roll_until': '2026-12-01 14:30:00'}):
            with self.assertRaises(ValueError):
                timer.check_trade(bad, 100.0)

    def test_a_daily_stock_range_spans_one_trading_day_over_weekends_and_half_days(self):
        # Closes at 16:00 New York (21:00 UTC), and at 13:00 on 24 December. No bar on Christmas or a weekend.
        stamps = [f'2026-12-{day} {17 if day == "24" else 20}:00:00' for day in ('21', '22', '23', '24', '28', '29', '30', '31')]
        ohlcv = [[s, 100 + i, 103 + i, 98 + i, 101.0 + i, 1.0] for i, s in enumerate(stamps)]
        rows = [[a[0], b[0], a[4], a[4], a[4] * .97, a[4] * 1.03, None, None, b[4], True, 'plain'] for a, b in zip(ohlcv, ohlcv[1:])]
        p = {'asset': 'UNH', 'asset_class': 'stock', 'horizon_hours': 24, 'columns': lab.synthetic_payload(4)['columns'], 'rows': rows,
             'bar_columns': ['bar_utc', 'close'], 'bars': [[b[0], b[4]] for b in ohlcv],
             'ohlcv_columns': list(timer.OHLCV_COLUMNS), 'ohlcv': ohlcv}
        seen = []

        class Daily:
            __name__ = 'daily'

            @staticmethod
            def predict_live(view, anchor, lo, hi, target):
                seen.append((view['ohlcv'][-1][0], view['decided_at_utc'], view['rows'][-1][1] if view['rows'] else None))
                return {'lo': lo, 'hi': hi, 'trade': {'side': 'long', 'take_profit': anchor * 1.5, 'stop': anchor * .5}}
        series = lab.evaluate(p, Daily, datetime(2027, 1, 1, tzinfo=timezone.utc), 60, 0, fee_bps=0)
        self.assertEqual([r['target'] for r in series], stamps[2:], 'every trading day after the first is graded, half days included')
        self.assertEqual(seen[2], (stamps[3], '2026-12-24 18:00:00', stamps[3]), 'it sees the day that just closed, and nothing later')
        self.assertEqual((series[2]['trade']['entry_bar_utc'], series[2]['trade']['exit_bar_utc']), (stamps[4], stamps[4]), 'one day')

        live = {'band': {'id': 'baseline'}, 'anchor_bar_utc': stamps[-1], 'target_bar_utc': '2027-01-04 20:00:00', 'anchor': 108.0,
                'band_lo': 105.0, 'band_hi': 111.0, 'issued_at_utc': '2026-12-31T21:20:00+00:00'}
        with tempfile.TemporaryDirectory() as tmp, patch.object(timer.urllib.request, 'urlopen') as opened:
            opened.return_value.__enter__.return_value.read.return_value = json.dumps(live).encode()
            row = timer.fetch_live('UNH', 'token', None, 24)
            self.assertIn('/api/band-live/UNH?band=baseline&horizon=24', opened.call_args.args[0].full_url)

            def seal(at):
                return timer.issue_sealed_forecast(Path(tmp), 'daily', Daily, 'UNH', p, row, now_utc=at, horizon=24)
            self.assertEqual(seal(datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc))[0], 'skipped_past_cutoff')
            status, path = seal(datetime(2026, 12, 31, 21, 26, tzinfo=timezone.utc))
            issue = json.loads(path.read_text())
            self.assertEqual((status, issue['hold_bars'], issue['target_end_utc'], 'band' in issue),
                             ('sealed', 1, '2027-01-04 21:00:00', False))
            monday = ['2027-01-04 20:00:00', 109.0, 112.0, 107.0, 110.0, 1.0]
            p['ohlcv'], p['bars'] = ohlcv + [monday], p['bars'] + [[monday[0], 110.0]]
            p['rows'] = rows + [[stamps[-1], monday[0], 108.0, 108.0, 105.0, 111.0, None, None, 110.0, True, 'plain']]
            self.assertEqual(timer.settle_ledger(Path(tmp), 'daily', 'UNH', p, horizon=24), 2)
            trade = json.loads((Path(tmp) / 'daily_h24/trades/UNH/20270104T20.json').read_text())
            self.assertEqual((trade['entry_price'], trade['exit_price']), (109.0, 110.0))
        workspace = lab.workspace
        self.assertEqual([(workspace.horizon_of(k), workspace.version_of(k)) for k in ('m-1', 'm-1@b_h4', 'm-1_h24')],
                         [(1, 'm-1'), (4, 'm-1'), (24, 'm-1')])

    def test_forward_trades_are_sealed_with_their_cost_and_settled_once_bars_have_ohlcv(self):
        class Trader:
            __name__ = 'trader'

            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                return {'lo': lo, 'hi': hi, 'trade': {'side': 'long', 'take_profit': anchor * 1.5, 'stop': anchor * 0.5}}

        p = lab.synthetic_payload(1)
        a, t, price, _, low, high, *_ = p['rows'][-3]
        past = dict(p, bars=[b for b in p['bars'] if b[0] < a], rows=[r for r in p['rows'] if r[1] < a], **lab.as_of(p, a))
        self.assertTrue(all(b[0] < a for b in past['ohlcv']))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = root / 'clock'
            issued = timer.parse_utc(a) + lab.HOUR + timedelta(seconds=75)
            status, path = timer.issue_sealed_forecast(
                ledger, 'trader', Trader, 'SIM', past,
                {'target_utc': timer.parse_utc(t), 'anchor': price, 'band_lo': low, 'band_hi': high},
                now_utc=issued, horizon=1, fee_bps=10)
            self.assertEqual(status, 'sealed')
            issue = timer.verify_sealed(path)
            self.assertEqual((issue['trade']['side'], issue['fee_bps_per_side'], issue['hold_bars']), ('long', 10.0, 1))
            closes_only = {k: v for k, v in p.items() if not k.startswith('ohlcv')}
            self.assertEqual(timer.settle_ledger(ledger, 'trader', 'SIM', closes_only, horizon=1), 1, 'grade only')
            self.assertEqual(timer.settle_ledger(ledger, 'trader', 'SIM', p, horizon=1), 1, 'then the trade')
            trade = timer.verify_sealed(ledger / 'trader' / 'trades' / 'SIM' / path.name)
            bar = next(b for b in p['ohlcv'] if timer.parse_utc(b[0]) > issued)
            self.assertEqual((trade['entry_bar_utc'], trade['entry_price'], trade['exit_price']), (bar[0], bar[1], bar[4]))
            self.assertEqual(trade['entry_bar_utc'], (timer.parse_utc(a) + 2 * lab.HOUR).strftime(timer.FMT))
            self.assertAlmostEqual(trade['net_bps'], (bar[4] / bar[1] - 1) * 1e4 - 20)
            self.assertEqual(trade['issue_sha256'], issue['sha256'])
            state = lab.snapshot(root / 'runs', ledger, lab.inventory(root / 'runs', ledger))
            self.assertEqual(state['errors'], [])
            self.assertEqual(state['tracks']['trader']['strategy']['filled'], 1)
            self.assertEqual(state['clocks'][0]['recent'][0]['trade_result']['net_bps'], trade['net_bps'])
            forged = dict(trade, issue_sha256='another issue')
            (ledger / 'trader' / 'trades' / 'SIM' / path.name).write_text(json.dumps(timer.seal(forged)))
            state = lab.snapshot(root / 'runs', ledger, lab.inventory(root / 'runs', ledger))
            self.assertIn('trade settlement does not match issue', state['errors'][0])
            self.assertEqual(state['tracks']['trader']['strategy']['filled'], 0)

    def test_replayed_trades_see_only_earlier_bars_and_trade_from_the_bar_after_the_anchor_closes(self):
        class Probe:
            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                cutoff = (target - lab.HOUR).strftime(timer.FMT)
                assert payload['ohlcv_columns'] == timer.OHLCV_COLUMNS
                assert payload['ohlcv'] and all(b[0] < cutoff for b in payload['ohlcv'])
                return {'lo': lo, 'hi': hi, 'trade': {'side': 'long', 'take_profit': anchor * 2, 'stop': anchor / 2}}

        p = lab.synthetic_payload(1)
        end = datetime(2025, 1, 20, tzinfo=timezone.utc)
        rows = lab.evaluate(p, Probe, end, 1000, 7)
        opens = {b[0]: b for b in p['ohlcv']}
        settled = [r for r in rows if r['trade']]
        self.assertGreater(len(settled), 100)
        for r in settled[:5]:
            entry = (timer.parse_utc(r['target']) + lab.HOUR).strftime(timer.FMT)
            bar = opens[entry]
            self.assertEqual(r['trade']['entry_bar_utc'], entry)
            self.assertAlmostEqual(r['trade']['net_bps'], (bar[4] / bar[1] - 1) * 1e4 - 2 * timer.OTHER_FEE_BPS)
        self.assertIsNone(rows[-1]['trade'], 'the last target trades in a bar that is past the end date')
        strategy = lab.summary(rows)['strategy']
        self.assertEqual((strategy['filled'], strategy['pending'], strategy['long_pct']), (len(settled), 1, 100))

        # Closed hours stretch a window of traded bars into the next one's: no hour of exposure is counted twice.
        h4 = lab.synthetic_payload(4)
        h4['ohlcv'] = [b for i, b in enumerate(h4['ohlcv']) if i % 24 not in (20, 21, 22)]
        trades = [r['trade'] for r in lab.evaluate(h4, Probe, end, 1000, 7) if r['trade']]
        kept = [(t['entry_bar_utc'], t['exit_bar_utc']) for t in trades if t['filled'] and not t.get('overlaps')]
        self.assertTrue(any(t.get('overlaps') for t in trades))
        self.assertTrue(all(b[0] > a[1] for a, b in zip(kept, kept[1:])), 'kept fills hold disjoint bars')
        self.assertEqual(lab.trade_summary(trades)['filled'], len(kept))

    def test_only_fills_holding_the_same_bars_are_left_out(self):
        def fill(entry, exit_):
            return {'side': 'long', 'filled': True, 'entry_bar_utc': f'2026-12-01 {entry:02d}:00:00',
                    'exit_bar_utc': f'2026-12-01 {exit_:02d}:00:00', 'net_bps': 1.0, 'drift_bps': 0.0, 'fee_bps_per_side': 2.0}
        flat = {'side': 'flat', 'filled': False, 'net_bps': 0.0, 'fee_bps_per_side': 2.0}
        unfilled = dict(flat, side='long', exit_bar_utc=None)
        marks = [t.get('overlaps', False) for t in lab.exposure_filter(
            [fill(4, 7), flat, unfilled, fill(5, 6), fill(8, 9), fill(2, 3), fill(9, 10)])]
        self.assertEqual(marks, [False, False, False, True, False, False, True],
                         'flat and unfilled orders hold no bars; a later decision filled earlier is kept when disjoint')

    def test_replay_and_forward_hand_a_model_the_same_as_of_view(self):
        p = lab.synthetic_payload(4)
        seen = []

        class Probe:
            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                seen.append((target, payload))
                return {'lo': lo, 'hi': hi}

        lab.evaluate(p, Probe, datetime(2025, 1, 18, tzinfo=timezone.utc), 30, 7)
        for target, payload in seen:
            anchor = target - 4 * lab.HOUR
            self.assertEqual(payload, timer.as_of_payload(p, anchor.strftime(timer.FMT),
                                                          (anchor + lab.HOUR).strftime(timer.FMT)))
        # Forward gets the whole fetched payload, later rows and bars included, and must cut it to the same view.
        target, replayed = seen[-1]
        a, _, price, _, low, high, *_ = next(r for r in p['rows'] if timer.parse_utc(r[1]) == target)
        issued = timer.parse_utc(a) + lab.HOUR + timedelta(seconds=75)
        seen.clear()
        with tempfile.TemporaryDirectory() as tmp:
            status, path = timer.issue_sealed_forecast(
                Path(tmp), 'probe', Probe, 'SIM', p, {'target_utc': target, 'anchor': price, 'band_lo': low, 'band_hi': high},
                now_utc=issued, horizon=4)
            self.assertEqual(status, 'sealed')
            live = seen[0][1]
            self.assertEqual(live, dict(replayed, decided_at_utc=issued.strftime(timer.FMT)))
            self.assertEqual(timer.verify_sealed(path)['inputs'],
                             {'rows': len(live['rows']), 'bars': len(live['bars']), 'ohlcv': len(live['ohlcv'])})

    def test_the_gross_splits_into_exposure_timing_and_order_rules(self):
        def fill(side, drift, gross, day):
            return {'side': side, 'filled': True, 'entry_bar_utc': f'2026-12-0{day} 14:00:00', 'drift_bps': drift,
                    'net_bps': gross - 4.0, 'fee_bps_per_side': 2.0}

        def split(trades):
            s = lab.trade_summary(trades)
            return [round(s[k], 9) for k in ('mean_gross_bps', 'exposure_bps', 'timing_bps', 'order_rules_bps')]

        # Short every time in a falling market, held to the close: all of it is the market's move.
        self.assertEqual(split([fill('short', -40, 40, 1), fill('short', -60, 60, 2)]), [50, 50, 0, 0])
        # Long before rises and short before falls: none of it is exposure.
        self.assertEqual(split([fill('long', 30, 30, 1), fill('short', -30, 30, 2)]), [30, 0, 30, 0])
        # A take-profit that caps an 80 bps rise at 50 cost 30 against holding to the close.
        self.assertEqual(split([fill('long', 80, 50, 1)]), [50, 80, 0, -30])
        self.assertIsNone(lab.trade_summary([])['timing_bps'])

    def test_a_model_is_replayed_and_sealed_against_a_library_band_on_its_own_track(self):
        class Narrow:
            __name__ = 'narrow'

            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                assert payload['band']['id'] == 'sim_tight' and 'baseline90_lo' in payload['columns']
                return {'lo': anchor * (lo / anchor) ** 0.9, 'hi': anchor * (hi / anchor) ** 0.9}

        base = lab.synthetic_payload(1)
        library = lab.library_payload(base, lab.DEMO_BAND)
        a, t, price, _, low, high, *_ = library['rows'][-3]
        self.assertLess(high - low, base['rows'][-3][5] - base['rows'][-3][4], 'the library band is the tighter one')
        asked = []

        def fetch(sym, token, base_url=None, horizon=1, band=None):
            asked.append(band)
            return library if band else base

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock', assets=['SIM'], horizon=1,
                                      band='sim_tight', fee_bps=None, points=30, warmup_days=7, note='')
            live = {'horizon': 1, 'target_utc': timer.parse_utc(t), 'anchor': price, 'band_lo': low, 'band_hi': high,
                    'band': 'sim_tight'}
            key = 'narrow-0123456789ab@sim_tight'
            with patch.object(timer, 'fetch_receipts', fetch), patch('sys.stdout'), \
                    patch.object(timer, 'fetch_live_horizon_mcp', side_effect=AssertionError('the baseline live band')), \
                    patch.object(timer, 'utc_now', return_value=timer.parse_utc(a) + lab.HOUR + timedelta(seconds=75)), \
                    patch.object(timer, 'fetch_live_band', return_value=live) as live_band:
                lab.forward_tick(args, Narrow, key, 'digest', 'token')
                live_band.assert_called_once_with('SIM', 'token', 'sim_tight', horizon=1, base_url=timer.API_URL)
                self.assertEqual(asked, ['sim_tight', None], 'the band to build on, then the baseline to settle with')
                issue = timer.verify_sealed(root / 'clock' / key / 'issues' / 'SIM' / f'{timer.parse_utc(t):%Y%m%dT%H}.json')
                self.assertEqual((issue['band'], issue['published_band']), ('sim_tight', [low, high]))
                with patch.object(timer, 'utc_now', return_value=datetime(2025, 2, 1, tzinfo=timezone.utc)), \
                        patch.object(timer, 'fetch_live_band', return_value=None):
                    lab.forward_tick(args, Narrow, key, 'digest', 'token')
            state = lab.snapshot(args.runs_dir, args.ledger_dir, lab.inventory(args.runs_dir, args.ledger_dir))
            self.assertEqual(state['errors'], [])
            self.assertEqual((state['tracks'][key]['band'], state['tracks'][key]['graded'], state['clocks'][0]['band']),
                             ('sim_tight', 1, 'sim_tight'))
            # Replay against the same band records it on the run; a baseline answer to a band request is refused.
            run = lab.save_run(args, Narrow, 'd' * 64, [library], datetime(2025, 2, 1, tzinfo=timezone.utc), 'Synthetic replay')
            self.assertEqual(run['band'], 'sim_tight')
            with patch.object(timer, 'fetch_receipts', return_value=base), self.assertRaisesRegex(ValueError, "not for band 'sim_tight'"):
                lab.receipts('SIM', 1, 'token', 'sim_tight')

    def test_band_requests_name_the_band_and_a_band_not_yet_sealed_is_no_live_band(self):
        self.assertEqual([timer.band_id(v) for v in ('', 'baseline', 'pulse_qr', None)], [None, None, 'pulse_qr', None])
        for bad in ('Pulse QR', '../pulse_qr', 'x', 'band&horizon=4'):
            with self.assertRaises(argparse.ArgumentTypeError):
                timer.band_id(bad)
        urls = []

        class Reply:
            def __init__(self, body):
                self.body = body

            def read(self):
                return json.dumps(self.body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        row = {'band': {'id': 'pulse_qr'}, 'target_bar_utc': '2026-12-16 00:00:00', 'anchor': 100.0, 'band_lo': 99.0,
               'band_hi': 101.0, 'issued_at_utc': '2026-12-16T00:22:36+00:00'}

        def urlopen(request, timeout=None):
            urls.append(request.full_url)
            if 'ETH' in request.full_url:
                raise HTTPError(request.full_url, 404, 'Not Found', {}, None)
            return Reply(dict(row, band={'id': 'other'}) if 'XRP' in request.full_url else row)

        with patch.object(timer.urllib.request, 'urlopen', urlopen):
            timer.fetch_receipts('btc', 'token', 'https://x')
            timer.fetch_receipts('BTC', 'token', 'https://x', horizon=4, band='pulse_qr')
            live = timer.fetch_live_band('btc', 'token', 'pulse_qr', base_url='https://x')
            self.assertIsNone(timer.fetch_live_band('ETH', 'token', 'pulse_qr', base_url='https://x'), 'not sealed yet')
            self.assertIsNone(timer.fetch_live_band('XRP', 'token', 'pulse_qr', base_url='https://x'), 'another band')
        self.assertEqual(urls[:3], ['https://x/api/band-receipts/BTC', 'https://x/api/band-receipts/BTC?horizon=4&band=pulse_qr',
                                    'https://x/api/band-live/BTC?band=pulse_qr&horizon=1'])
        self.assertEqual((live['target_utc'], live['anchor'], live['band_lo'], live['band_hi'], live['band']),
                         (datetime(2026, 12, 16, tzinfo=timezone.utc), 100.0, 99.0, 101.0, 'pulse_qr'))

    def test_runs_saved_before_the_split_get_it_on_load_without_another_eval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock')
            lab.seed_demo(args)

            def loaded():
                return lab.snapshot(args.runs_dir, args.ledger_dir, lab.inventory(args.runs_dir, args.ledger_dir))['runs']

            fresh = loaded()
            self.assertTrue(any('strategy' in r['summary'] for r in fresh))
            history = args.runs_dir / 'history.jsonl'
            older = [json.loads(line) for line in history.read_text().splitlines()]
            for run in older:
                for s in [run['summary']] + [a['summary'] for a in run['assets'].values()]:
                    for key in lab.GROSS_SPLIT:
                        (s.get('strategy') or {}).pop(key, None)
            history.write_text(''.join(json.dumps(run) + '\n' for run in older))
            self.assertEqual(loaded(), fresh)

    def test_forward_fills_sealed_an_hour_apart_on_a_4h_clock_count_once(self):
        class Trader:
            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                return {'lo': lo, 'hi': hi, 'trade': {'side': 'long', 'take_profit': anchor * 1.5, 'stop': anchor * 0.5}}

        p = lab.synthetic_payload(4)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for row in p['rows'][-8:-6]:
                a, t, price, _, low, high, *_ = row
                past = dict(p, bars=[b for b in p['bars'] if b[0] < a], rows=[r for r in p['rows'] if r[1] < a],
                            **lab.as_of(p, a))
                timer.issue_sealed_forecast(root / 'clock', 'trader', Trader, 'SIM', past,
                                            {'target_utc': timer.parse_utc(t), 'anchor': price, 'band_lo': low, 'band_hi': high},
                                            now_utc=timer.parse_utc(a) + lab.HOUR, horizon=4)
            self.assertEqual(timer.settle_ledger(root / 'clock', 'trader', 'SIM', p, horizon=4), 4)
            state = lab.snapshot(root / 'runs', root / 'clock', lab.inventory(root / 'runs', root / 'clock'))
            strategy = state['tracks']['trader_h4']['strategy']
            self.assertEqual((strategy['orders'], strategy['filled'], strategy['overlapping']), (1, 1, 1))

    def test_band_only_ledgers_settle_as_before_once_receipts_carry_ohlcv(self):
        class Legacy:
            @staticmethod
            def predict_live(payload, anchor, lo, hi, target):
                return {'lo': lo, 'hi': hi, 'backend': 'trade'}

        p = lab.synthetic_payload(1)
        a, t, price, _, low, high, *_ = p['rows'][-3]
        past = dict(p, bars=[b for b in p['bars'] if b[0] < a], rows=[r for r in p['rows'] if r[1] < a])
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)
            timer.issue_sealed_forecast(ledger, 'trade', Legacy, 'SIM', past,
                                        {'target_utc': timer.parse_utc(t), 'anchor': price, 'band_lo': low, 'band_hi': high},
                                        now_utc=timer.parse_utc(a) + lab.HOUR, horizon=1)
            self.assertEqual(timer.settle_ledger(ledger, 'trade', 'SIM', p, horizon=1), 1)
            self.assertFalse((ledger / 'trade' / 'trades').exists())

    def test_attempts_raise_the_bar_a_track_must_clear(self):
        # Student t tables: few days need a higher bar, and many days approach the normal value.
        for attempts, days, expected in ((1, 10, 1.833), (1, 11, 1.812), (5, 10, 2.821), (10, 29, 2.763), (41, 10 ** 5, 3.03)):
            self.assertAlmostEqual(lab.workspace.attempt_bar(attempts, days), expected, places=2)
        self.assertEqual([lab.verdict(*args) for args in ((None, 1, 2), (3.1, 12, 3.03), (3.1, 5, 3.03),
                                                          (2.5, 12, 3.03), (1.0, 12, 3.03), (-1.0, 12, 3.03))],
                         ['collecting', 'proven', 'early', 'below_bar', 'unproven', 'negative'])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'runs', ledger_dir=root / 'clock')
            lab.seed_demo(args)
            state = lab.snapshot(args.runs_dir, args.ledger_dir, lab.inventory(args.runs_dir, args.ledger_dir))
            self.assertEqual(state['attempts']['count'], 7, 'every eval run counts; tracks of evaluated models do not')
            self.assertAlmostEqual(state['attempts']['bar_t'], lab.workspace.attempt_bar(7, 10))
            with patch('sys.stdout') as out:
                self.assertEqual(lab.main(['proof', '--runs-dir', str(args.runs_dir), '--ledger-dir', str(args.ledger_dir)]), 0)
            printed = json.loads(''.join(call.args[0] for call in out.write.call_args_list))
            self.assertEqual(set(printed), {'attempts', 'tracks', 'executions', 'errors'})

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
