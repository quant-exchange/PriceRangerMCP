"""The solo workflow: test health, finish lines, the text written for an AI, comparisons and backups."""
import argparse
import contextlib
import gzip
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

import lab_workspace as ws
import priceranger_lab as lab
import starter_forward_timer as timer

HOUR = timedelta(hours=1)


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def clock(asset, issued, horizon=1):
    return {'asset': asset, 'horizon': horizon, 'recent': [{'issued': issued.isoformat()}]}


def beat(at, **fields):
    return {'at': at.isoformat(), 'watch': True, 'interval_minutes': 15, 'assets': {}, 'ended': None, **fields}


class HealthTests(unittest.TestCase):
    def test_market_hours_follow_new_york_evenings_weekends_and_holidays(self):
        for moment, is_open in [
            (utc(2026, 12, 28, 0), False), (utc(2026, 12, 28, 1), True),    # Sunday 19:00 / 20:00 in New York
            (utc(2026, 12, 26, 1), False), (utc(2026, 12, 25, 15), False),  # Friday night; Christmas
            (utc(2026, 7, 6, 0), True), (utc(2026, 7, 5, 23), False),       # an hour earlier in summer
            (utc(2026, 7, 3, 15), False), (utc(2026, 4, 3, 15), False),     # July 4 observed; Good Friday
            (utc(2027, 11, 25, 15), False), (utc(2027, 12, 31, 15), True),  # Thanksgiving; no Friday off for a Saturday
        ]:
            self.assertEqual(ws.market_open('stock', moment), is_open, moment)
            self.assertTrue(ws.market_open('crypto', moment))

    def test_a_closed_market_is_not_a_stopped_test(self):
        holiday_seal, sunday = utc(2026, 12, 24, 21, 25), utc(2026, 12, 27, 20)     # as sealed that half day
        state = lambda clocks, now, b=None: ws.test_health(clocks, b or {}, now)['state']  # noqa: E731
        self.assertEqual(state([clock('NVDA', holiday_seal)], sunday), 'closed')
        self.assertEqual(state([clock('NVDA', utc(2026, 12, 24, 18), 4)], utc(2026, 12, 28, 2)), 'running')
        self.assertEqual(state([clock('NVDA', holiday_seal)], utc(2026, 12, 28, 18)), 'stopped')
        self.assertEqual(state([clock('BTC', sunday - 6 * HOUR)], sunday), 'stopped')
        # Crypto never closes, so a closed stock beside it does not excuse it.
        self.assertEqual(state([clock('BTC', sunday - 6 * HOUR), clock('NVDA', holiday_seal)], sunday), 'stopped')
        mixed = ws.test_health([clock('BTC', sunday - HOUR), clock('ETH', sunday - 90 * HOUR)], {}, sunday)
        self.assertEqual((mixed['state'], mixed['quiet']), ('running', ['ETH']))

    def test_a_heartbeat_outranks_recent_seals(self):
        now = utc(2026, 12, 16, 12)
        recent = [clock('BTC', now - 2 * HOUR)]
        self.assertEqual(ws.test_health(recent, beat(now - HOUR), now)['state'], 'stopped')
        crashed = beat(now - HOUR, ended={'at': (now - HOUR).isoformat(), 'reason': 'URLError: timed out'})
        self.assertEqual(ws.test_health(recent, crashed, now)['why'], 'URLError: timed out')
        self.assertEqual(ws.test_health(recent, beat(now - HOUR, watch=False), now)['state'], 'manual')
        self.assertEqual(ws.test_health(recent, beat(now - 3 * HOUR), now)['state'], 'running')  # another runner took over
        stuck = beat(now, assets={'BTC': {'status': 'no_live_band'}})
        health = ws.test_health([clock('BTC', now - 9 * HOUR)], stuck, now)
        self.assertEqual((health['state'], health['why']), ('stuck', 'It is running, but its live data is not ready.'))

    def test_a_crashed_watcher_leaves_its_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(model=lab.HERE / 'lab_volatility.py', band=None, horizon=1, watch=True, interval_minutes=15,
                                      ledger_dir=Path(tmp) / 'ledger', runs_dir=Path(tmp) / 'runs', assets=['BTC'], exec_dir=None)
            with patch.object(timer, 'resolve_token', return_value='x'), patch('sys.stderr'), \
                    patch.object(lab, 'forward_tick', side_effect=[{'BTC': {'status': 'sealed', 'class': 'crypto'}}, OSError('offline')]), \
                    patch.object(lab.time, 'sleep'), self.assertRaises(OSError):
                lab.forward(args)
            [saved] = timer.heartbeats(args.ledger_dir).values()
            self.assertEqual(saved['ended']['reason'], 'OSError: offline')
            self.assertEqual(saved['assets']['BTC']['status'], 'sealed')


class EdgeTests(unittest.TestCase):
    FORECAST = {'days': 29, 't': 4.2, 'bar_t': 3.6}
    TRADES = {**FORECAST, 'mean_net_bps': 12.0, 'mean_gross_bps': 40.0, 'exposure_bps': 5.0}

    def earned(self, kind='forecast', coverage=90.0, goal=None, demo=False, **changes):
        proof = (self.FORECAST if kind == 'forecast' else self.TRADES) | changes
        return ws.edge(kind, proof, coverage, goal and {'state': goal, 'measure': 'forecast'}, demo)['earned']

    def test_only_a_complete_forward_record_earns_the_badge(self):
        self.assertTrue(self.earned())
        self.assertTrue(self.earned('trading'))
        for wrong in ({'days': 9}, {'t': None}, {'t': 3.5}, {'coverage': 80.0}, {'coverage': 97.0}, {'coverage': None},
                      {'goal': 'failed'}, {'goal': 'expired'}, {'demo': True}):
            self.assertFalse(self.earned(**wrong), wrong)
        for wrong in ({'mean_net_bps': -1.0}, {'mean_net_bps': None, 'mean_gross_bps': None, 'exposure_bps': None},
                      {'exposure_bps': 41.0}):      # a fixed holding would have made as much
            self.assertFalse(self.earned('trading', **wrong), wrong)

    def test_later_attempts_cannot_undo_a_passed_finish_line_but_a_lost_lead_can(self):
        self.assertTrue(self.earned(t=3.0, goal='passed'))
        self.assertFalse(self.earned(t=1.0, goal='passed'))
        self.assertFalse(self.earned(t=3.0, goal='running'))

    def test_a_proven_lead_says_whether_it_is_still_there(self):
        def state(daily, proven=True):
            return ws.freshness(daily, proven)['state']
        good, bad = [4.0, 2.0] * 10, [-3.0, -1.0]
        self.assertEqual(state(good), 'holding')
        self.assertEqual(state(good, proven=False), 'unproven')
        self.assertEqual(state(good[:12]), 'early')
        self.assertEqual(state(good + [-2.0] * 7), 'holding', 'one bad week is not two')
        self.assertEqual(state(good + bad * 7), 'fading')
        self.assertEqual(state(good + bad * 14), 'gone')
        self.assertEqual(state(good + bad * 14 + good[:14]), 'holding', 'ahead over 28 days again')
        self.assertEqual(ws.fresh_line(ws.freshness(good + bad * 7, True)), 'fading: -2.00% on an average day over the last 14')
        self.assertEqual(ws.fresh_line(ws.freshness([5.0] * 3 + [-9.0] * 17, True)), 'gone: behind over its whole record')
        self.assertEqual(ws.fresh_line(ws.freshness(good, True, 'bps'), 'bps'), 'holding: +3.0 bps on an average day over the last 14')
        self.assertEqual(ws.fresh_line(ws.freshness(good, False)), '')

    def test_a_lead_counts_as_proven_once_it_cleared_its_bar_even_if_it_later_lost_it(self):
        won, bar = [4.0, 2.0] * 8, lambda days: 3.5
        self.assertTrue(ws.once_proven(won, bar))
        self.assertTrue(ws.once_proven(won + [-6.0] * 20, bar))
        self.assertFalse(ws.once_proven(won[:9], bar), 'ten days at least')
        self.assertFalse(ws.once_proven([4.0, -4.0] * 15, bar))

    def test_a_replay_says_how_many_days_it_won_even_when_saved_before_the_lab_kept_that(self):
        def rows(scores):
            return [{'target': f'2026-01-{i + 1:02d} 0{h}:00:00', 'band_is': 1.0, 'model_is': s} for i, s in enumerate(scores) for h in (1, 2)]
        lucky = {'summary': {}, 'assets': {'X': {'summary': {}, 'series': rows([1.02] * 8 + [.3, .5])}}}
        lab.add_daily(lucky)
        self.assertEqual((lucky['summary']['daily']['days_better'], lucky['summary']['daily']['days']), (2, 10))
        self.assertIn('2 of 10 days, could easily be luck', ws.past_days(lucky['summary']['daily']))
        self.assertEqual(lucky['assets']['X']['summary']['daily'], lucky['summary']['daily'])
        # Days that kept the band are ties, not losses, including in a run saved before the Lab counted them.
        picky = {'summary': {'daily': {'days': 10, 'days_better': 3, 't': 1.0}},
                 'assets': {'X': {'summary': {}, 'series': rows([.7, .8, .9, 1.1, 1.1] + [1.0] * 5)}}}
        lab.add_daily(picky)
        self.assertIn('won 3, lost 2, tied 5 days', ws.past_days(picky['summary']['daily']))


class GoalTests(unittest.TestCase):
    BAR = {'count': 5}

    def pairs(self, start, days, model=0.8, inside=1):
        out = []
        for i in range(days * 10):
            target = start + timedelta(days=i // 10) + (i % 10) * HOUR
            issue = {'issued_at_utc': (target - HOUR).isoformat(), 'target_time_utc': target.strftime(timer.FMT), 'horizon_hours': 1}
            score = model + .01 * (i // 10 % 3)
            out.append((issue, {'model_covered': inside if i % 10 == 0 else 1, 'model_score': score, 'band_score': 1.0}, None))
        return out

    def result(self, pairs, now, **changes):
        goal = {'set_at': utc(2026, 1, 5).isoformat(), 'days': 10, 'measure': 'forecast', 'min_improvement': 0.0,
                'coverage': [88, 92], 'bar_t': 2.0, 'already_running': False, **changes}
        return ws.goal_result(goal, ws.goal_days(goal, [pairs], list), now)

    def test_it_is_judged_once_on_later_forecasts_only(self):
        before = self.pairs(utc(2025, 12, 20), 10, model=5)     # terrible, but sealed before the finish line
        good = self.pairs(utc(2026, 1, 6), 10, inside=0)
        self.assertEqual(self.result(before + good[:50], utc(2026, 1, 12))['done'], 5)
        done = self.result(before + good, utc(2026, 1, 17))
        self.assertEqual((done['state'], done['ended']), ('passed', '2026-01-15'))
        # A bad stretch after the finish cannot undo it, and a good one cannot rescue a miss.
        self.assertEqual(self.result(good + self.pairs(utc(2026, 1, 16), 9, model=9), utc(2026, 2, 1))['checks'], done['checks'])
        bad = self.pairs(utc(2026, 1, 6), 10, model=1.2, inside=0)
        self.assertEqual(self.result(bad + self.pairs(utc(2026, 1, 16), 9, model=.1), utc(2026, 1, 25))['state'], 'failed')
        # Every close inside means the range was too wide, however good the score.
        self.assertEqual(self.result(self.pairs(utc(2026, 1, 6), 10), utc(2026, 1, 17))['state'], 'failed')
        self.assertEqual(self.result(good, utc(2026, 1, 17), min_improvement=50.0)['state'], 'failed')

    def test_stopping_early_runs_out_of_time_and_open_forecasts_delay_the_verdict(self):
        good = self.pairs(utc(2026, 1, 6), 10, inside=0)
        self.assertEqual(self.result(good[:40], utc(2026, 1, 20))['state'], 'running')
        self.assertEqual(self.result(good[:40], utc(2026, 3, 1))['state'], 'expired')
        waiting = good[:-1] + [(good[-1][0], None, None)]
        self.assertEqual(self.result(waiting, utc(2026, 1, 17))['state'], 'running')
        self.assertEqual(self.result(waiting, utc(2026, 1, 20))['state'], 'passed')

    def test_a_finish_line_locks_with_the_first_forecast_sealed_against_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp)
            folder = ledger / 'm-1' / 'issues' / 'BTC'
            folder.mkdir(parents=True)

            def seal(at):
                (folder / f'{at:%Y%m%dT%H}.json').write_text(json.dumps({'issued_at_utc': at.isoformat()}))
            seal(utc(2026, 1, 1))
            self.assertTrue(ws.set_goal(ledger, 'm-1', self.BAR, 28, now=utc(2026, 1, 2))['already_running'])
            ws.set_goal(ledger, 'm-1', self.BAR, 20, now=utc(2026, 1, 3))      # nothing sealed since: still correctable
            seal(utc(2026, 1, 4))
            with self.assertRaisesRegex(ValueError, 'locked'):
                ws.set_goal(ledger, 'm-1', self.BAR, 10, now=utc(2026, 1, 5))
            self.assertEqual(ws.goals(ledger)['m-1']['days'], 20)
            self.assertAlmostEqual(ws.goals(ledger)['m-1']['bar_t'], ws.attempt_bar(5, 20))
            for bad in ({'days': 9}, {'days': True}, {'improvement': -1}, {'improvement': float('nan')}, {'measure': 'vibes'}):
                with self.assertRaises(ValueError):
                    ws.set_goal(ledger, 'other', self.BAR, **bad)
            for escape in ('../m-1', 'a/b', '', '..'):
                with self.assertRaisesRegex(ValueError, 'Not a track name'):
                    ws.set_goal(ledger, escape, self.BAR)
            path = ledger / ws.GOALS / 'm-1.json'
            path.write_text(path.read_text().replace('"days": 20', '"days": 10'))
            with self.assertRaises(ValueError):
                ws.goals(ledger)


class NameTests(unittest.TestCase):
    @staticmethod
    def identified(book, *runs, tracks=()):
        state = {'runs': [{'model': m, 'track': t, 'note': note, 'at': str(i)} for i, (m, t, note) in enumerate(runs)],
                 'tracks': {t: {'graded': n, 'status': status} for t, n, status in tracks}}
        return ws.identify(state, book)

    def test_a_note_is_a_title_only_when_it_reads_like_one(self):
        track = 'btc_two_sided_qr-' + '0' * 12
        for note, title, about in [
            ('Gold, both sides', 'Gold, both sides', ''),
            ('', 'BTC two sided QR', ''),
            ('See notes/plan.md', 'BTC two sided QR', 'See notes/plan.md'),
            ('Run 2026-01-02', 'BTC two sided QR', 'Run 2026-01-02'),
            ('btc_two_sided_qr: again', 'BTC two sided QR', 'btc_two_sided_qr: again'),
            ('long ' * 20, 'BTC two sided QR', 'long ' * 20)]:
            run = self.identified({}, ('btc_two_sided_qr', track, note))['runs'][0]
            self.assertEqual((run['title'], run['about']), (title, about))

    def test_a_replay_points_at_the_forward_test_of_the_same_model(self):
        old, new, other = 'm-' + 'a' * 12, 'm-' + 'b' * 12, 'n-' + 'c' * 12
        runs = [('m', old, ''), ('n', other, '')]
        names = self.identified({}, *runs, tracks=[(new, 5, 'active'), (old + '_h4', 9, 'active')])['names']
        self.assertEqual((names[old]['forward'], names[other]['forward']), (new, None), 'same model and horizon')
        self.assertEqual((names[old]['version'], names[new]['version'], names[old]['versions']), (1, 2, 2))
        names = self.identified({'n': {'forward': new}, 'm': {'forward': 'none'}}, *runs, tracks=[(new, 5, 'active')])['names']
        self.assertEqual((names[old]['forward'], names[other]['forward']), (None, new), 'names.json decides')
        self.assertIsNone(self.identified({}, *runs, tracks=[(new, 5, 'deleted')])['names'][old]['forward'])


class DemoWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.args = argparse.Namespace(runs_dir=root / 'lab_runs', ledger_dir=root / 'forward_ledger', exec_dir=root / 'executions')
        lab.seed_demo(cls.args)
        lab.event(cls.args, 'agent.note', 'Hypothesis: overnight ranges are too wide')
        cls.common = ['--runs-dir', str(cls.args.runs_dir), '--ledger-dir', str(cls.args.ledger_dir)]
        cls.state = ws.slim(lab.dashboard_state(lab.load_state(cls.args)))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch('sys.stderr'):
            lab.main([argv[0], *argv[1:], *self.common] + ([] if argv[0] == 'manage' else ['--exec-dir', str(self.args.exec_dir)]))
        return out.getvalue()

    def test_text_for_an_ai_remembers_failures_and_carries_no_prices(self):
        brief = self.run_cli('brief')
        miss = next(r for r in self.state['runs'] if not r['summary']['pass'])
        self.assertIn(f'`{miss["track"]}`', brief)
        self.assertIn('ange too narrow', brief)
        self.assertIn('Hypothesis: overnight ranges are too wide', brief)
        self.assertIn('never tested forward', brief)
        self.assertIn('passed its replay (edge unknown)', brief)
        self.assertFalse(any(t['edge'] and t['edge']['earned'] for t in ws.today(self.state, self.args.ledger_dir, self.args.runs_dir)['tests']))
        review = self.run_cli('review', '--run', miss['id'])
        self.assertIn(miss['model_sha256'][:12], review)
        full = lab.load_state(self.args)
        prices = {f'{v:.4f}' for r in full['runs'] for a in r['assets'].values() for p in a['series'] for v in (p['close'], p['anchor'])}
        prices |= {f'{v:.2f}' for r in full['runs'] for a in r['assets'].values() for p in a['series'][:5] for v in p['candidate']}
        for text in (brief, review):
            numbers = set(re.findall(r'\d+\.\d+', text))
            self.assertFalse(numbers & prices)
            self.assertFalse(re.search(r'\d+\.\d{3,}', text))

    def test_a_comparison_uses_only_shared_hours(self):
        runs = [r for r in self.state['runs'] if r['horizon'] == 4 and not r.get('band')]
        found = ws.load_runs(self.args.runs_dir, {runs[0]['id'], runs[1]['id']})
        a, b = found[runs[0]['id']], found[runs[1]['id']]
        whole = ws.compare(a, b)
        self.assertEqual(whole['n'], 60)
        self.assertAlmostEqual(whole['a']['score'], a['summary']['model_is'])
        self.assertAlmostEqual(whole['a_better_pct'], 100 * (1 - a['summary']['model_is'] / b['summary']['model_is']))
        b['assets']['SIM']['series'] = b['assets']['SIM']['series'][20:]
        b['assets']['SIM']['series'][0]['close'] *= 1.01        # the same hour on a different price is not shared
        self.assertEqual(ws.compare(a, b)['n'], 39)
        with self.assertRaisesRegex(ValueError, 'share no hours'):
            ws.compare(a, b, 'BTC')
        with self.assertRaisesRegex(ValueError, 'same forecast length'):
            ws.compare(a, dict(b, horizon=1))

    def test_the_dashboard_answers_small_questions_and_guards_the_finish_line(self):
        track = next(r['track'] for r in self.state['runs'] if r['model'] == 'lab_quantile' and r['horizon'] == 4)
        for readonly in (True, False):
            cmd = [sys.executable, str(lab.HERE / 'priceranger_lab.py'), 'serve', '--port', '0', *self.common]
            with subprocess.Popen(cmd + ['--read-only'] * readonly, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as server:
                try:
                    base = server.stdout.readline().strip().split()[-1]

                    def read(name):
                        with urlopen(urljoin(base, name), timeout=10) as answer:
                            return json.load(answer)
                    while 'loading' in read('state'):
                        pass
                    self.assertTrue(read('today')['tests'])
                    self.assertIn('Model Lab brief', read('brief')['text'])
                    # Prices are read one replay at a time, so the page never carries every replay's rows.
                    run = read('state')['runs'][-1]
                    self.assertNotIn('series', run['assets']['SIM'])
                    rows = read(f'rows?run={run["id"]}&asset=SIM')
                    self.assertEqual((len(rows), rows[0]['target']), (run['assets']['SIM']['summary']['n'], run['assets']['SIM']['span'][0]))
                    with urlopen(Request(base + 'state', headers={'Accept-Encoding': 'gzip'}), timeout=10) as answer:
                        self.assertEqual(json.loads(gzip.decompress(answer.read())), read('state'))
                    for bad in ('review?run=../x', 'compare?a=1&b=2', 'compare', 'rows', f'rows?run={run["id"]}&asset=../x'):
                        with self.assertRaises(HTTPError) as refused:
                            read(bad)
                        self.assertEqual(refused.exception.code, 400)

                    def post(**changes):
                        body = {'action': 'goal', 'confirm': True, 'track': track, 'days': 14, 'improvement': 0, 'measure': 'forecast', **changes}
                        request = Request(base + 'manage', json.dumps(body).encode(), {
                            'Content-Type': 'application/json', 'X-Lab-Action': 'manage', 'Origin': urljoin(base, '/').rstrip('/')})
                        with urlopen(request, timeout=10) as answer:
                            return json.load(answer)
                    for wrong in ({'confirm': False}, {'track': '../../x'}, {'days': 3}, {'extra': 1}):
                        with self.assertRaises(HTTPError):
                            post(**wrong)
                    if readonly:
                        with self.assertRaises(HTTPError):
                            post()
                        self.assertNotIn(track, ws.goals(self.args.ledger_dir))
                    else:
                        self.assertEqual(post()['days'], 14)
                        self.assertEqual(ws.goals(self.args.ledger_dir)[track]['days'], 14)
                        # A finish line is a plan, not a forward test.
                        after = ws.today(self.state | {'goals': {}}, self.args.ledger_dir, self.args.runs_dir)
                        self.assertIn(track, [w['track'] for w in after['waiting']])
                finally:
                    server.terminate()

    def test_a_plain_name_shows_everywhere_and_never_touches_the_evidence(self):
        history = (self.args.runs_dir / 'history.jsonl').read_bytes()
        self.addCleanup((self.args.runs_dir / ws.NAMES).unlink, missing_ok=True)
        named = json.loads(self.run_cli('name', 'lab_quantile', ' Calm or  busy ', '--about', 'Sizes the range from similar hours.'))
        self.assertEqual(named['name'], 'Calm or busy')
        self.run_cli('name', 'lab_quantile', 'Calm or busy market')    # a new name keeps what the model is about
        state = lab.dashboard_state(lab.load_state(self.args))
        for run in state['runs']:
            if run['model'] == 'lab_quantile':
                self.assertEqual((run['title'], run['about']), ('Calm or busy market', 'Sizes the range from similar hours.'))
        self.assertIn('"Calm or busy market"', self.run_cli('brief'))
        self.assertEqual((self.args.runs_dir / 'history.jsonl').read_bytes(), history)
        for bad in (('nope', 'x'), ('lab_quantile', 'x' * 61), ('lab_quantile', 'x', '--forward', 'nope')):
            with self.assertRaises(SystemExit):
                self.run_cli('name', *bad)
        self.assertEqual(json.loads(self.run_cli('name', 'lab_quantile', ''))['name'], 'Quantile')
        (self.args.runs_dir / ws.NAMES).write_text('[]')
        self.assertIn(ws.NAMES, lab.load_state(self.args)['errors'][0], 'a damaged names file is reported, not fatal')

    def test_a_backup_round_trip_is_complete_and_refuses_damage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / 'models'
            models.mkdir()
            # A replay is matched to its exact file, whatever the file is called now.
            (models / 'renamed.py').write_bytes((lab.HERE / 'lab_quantile.py').read_bytes())
            (models / 'lab_volatility.py').write_text('# edited since')
            (models / '.env').write_text('PRICERANGER_TOKEN=secret')
            (models / 'notes.txt').write_text('skip')
            timer.heartbeat(self.args.ledger_dir, 'x', True, 15)
            self.addCleanup((self.args.ledger_dir / timer.HEARTBEATS / 'x.json').unlink)
            made = json.loads(self.run_cli('backup', '--to', str(root / 'out'), '--models', str(models), str(self.args.runs_dir / 'notes')))
            path = Path(made['path'])
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            self.assertEqual([m.rsplit('-', 1)[0] for m in made['models_not_found']], ['lab_trend_trade', 'lab_volatility'])
            names = zipfile.ZipFile(path).namelist()
            self.assertFalse([n for n in names if '.env' in n or 'heartbeat' in n or n.endswith(('.lock', '.txt'))])
            self.assertEqual(ws.last_backup(self.args.runs_dir)['path'], str(path))
            with contextlib.redirect_stdout(io.StringIO()):
                lab.main(['restore', str(path), '--to', str(root / 'back')])
            for kind, source in (('lab_runs/history.jsonl', self.args.runs_dir / 'history.jsonl'),
                                 *((f'forward_ledger/{p.relative_to(self.args.ledger_dir)}', p) for p in self.args.ledger_dir.glob('*/issues/*/*.json'))):
                self.assertEqual((root / 'back' / kind).read_bytes(), source.read_bytes())
            with self.assertRaisesRegex(ValueError, 'not empty'):
                ws.restore(path, root / 'back')
            for name, contents, message in (('models/1-models/renamed.py', b'# theirs', 'checksum'), ('../escape.py', b'x', 'Unsafe')):
                broken = root / 'broken.zip'
                with zipfile.ZipFile(path) as old, zipfile.ZipFile(broken, 'w') as new:
                    manifest = json.loads(old.read(ws.MANIFEST))
                    if name.startswith('..'):
                        manifest['files'][name] = ws.hashlib.sha256(contents).hexdigest()
                        new.writestr(name, contents)
                    for item in old.namelist():
                        new.writestr(item, json.dumps(manifest) if item == ws.MANIFEST else contents if item == name else old.read(item))
                with self.assertRaisesRegex(ValueError, message):
                    ws.restore(broken, root / 'never')
                self.assertFalse((root / 'never').exists() or (root / 'escape.py').exists())


if __name__ == '__main__':
    unittest.main()
