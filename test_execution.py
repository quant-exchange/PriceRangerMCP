"""Execution feedback: bot reports in priceranger.execution.v1, the hash-chained ledger, the three-way
reconciliation (replay -> sealed clock -> account) and the read-only Alpaca adapter."""
import argparse
import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import lab_alpaca
import lab_execution as ex
import lab_fees
import priceranger_lab as lab

HERE = Path(__file__).resolve().parent
NOW = datetime(2026, 12, 13, 16, 0, tzinfo=timezone.utc)
SEAL = 'ab' * 32


def event(event_type, event_id, **fields):
    return {'schema': ex.SCHEMA, 'bot': 'bot1', 'event_id': event_id, 'type': event_type, 'account': 'paper',
            'venue': 'Alpaca', 'asset': 'btc', **fields}


def round_trip(prefix='t', seal=None, entry_price=100.0, exit_price=101.0):
    order = {'trade_id': prefix, 'side': 'buy', 'role': 'entry', 'kind': 'limit', 'qty': 2, 'limit_price': 100.0}
    if seal:
        order['seal'] = seal
    return [event('order', f'{prefix}-o1', at_utc='2026-12-13T14:00:00Z', order_id=f'{prefix}-A', **order),
            event('fill', f'{prefix}-f1', at_utc='2026-12-13T14:05:00Z', order_id=f'{prefix}-A', qty=2, price=entry_price,
                  fee=0.5),
            event('order', f'{prefix}-o2', at_utc='2026-12-13T15:00:00Z', order_id=f'{prefix}-B', trade_id=prefix,
                  side='sell', role='exit', kind='market', qty=2, reason='time', **({'seal': seal} if seal else {})),
            event('fill', f'{prefix}-f2', at_utc='2026-12-13T15:00:01Z', order_id=f'{prefix}-B', qty=2, price=exit_price,
                  fee=0.5)]


def write_inbox(root, lines, bot='bot1', tail=''):
    path = Path(root) / bot / 'inbox.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(''.join(json.dumps(line) + '\n' for line in lines) + tail)
    return path


def no_proof(days):
    return {'days': len(days), 'days_positive': 0, 'mean_daily_bps': None, 't': None}


class ExecutionLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def rejected(self):
        path = self.root / 'bot1' / 'rejected.jsonl'
        return [json.loads(line)['error'] for line in path.read_text().splitlines()] if path.exists() else []

    def test_ingest_validates_chains_and_is_idempotent(self):
        bad = [event('fill', 'early', at_utc='2026-12-13T14:00:00Z', order_id='NOPE', qty=1, price=1),
               event('cancel', 'secret', at_utc='2026-12-13T14:00:00Z', order_id='t-A', meta={'apiKey': 'x'}),
               event('order', 'future', at_utc='2026-12-14T14:00:00Z', order_id='F', trade_id='F', side='buy',
                     role='entry', kind='market', qty=1),
               event('order', 'extra', at_utc='2026-12-13T14:00:00Z', order_id='X', trade_id='X', side='buy',
                     role='entry', kind='market', qty=1, leverage=10)]
        write_inbox(self.root, round_trip() + bad, tail='{"half a line')
        counts = ex.ingest(self.root, now=NOW)['bot1']
        self.assertEqual((counts['accepted'], counts['rejected']), (4, 4))
        self.assertEqual(counts['partial_bytes'], len('{"half a line'))
        errors = self.rejected()
        self.assertTrue(any('report the order before' in e for e in errors))
        self.assertTrue(any('credential' in e for e in errors))
        self.assertTrue(any('future' in e for e in errors))
        self.assertTrue(any('unknown field' in e for e in errors))
        events, problem = ex.read_ledger(self.root / 'bot1' / 'ledger.jsonl')
        self.assertIsNone(problem)
        self.assertEqual([(e['venue'], e['asset']) for e in events][0], ('alpaca', 'BTC'))
        # The bot finishes its (still invalid) line, then re-sends one fill: nothing is counted twice.
        with (self.root / 'bot1' / 'inbox.jsonl').open('a', encoding='utf-8') as f:
            f.write('"}\n')
        write_inbox(self.root, [round_trip()[1]])
        again = ex.ingest(self.root, now=NOW)['bot1']
        self.assertEqual((again['accepted'], again['duplicate'], again['rejected']), (0, 1, 1))
        reused = dict(round_trip()[1], price=99)
        self.assertEqual(ex.ingest(self.root, 'bot1', [json.dumps(reused)], now=NOW)['bot1']['rejected'], 1)
        self.assertIn('already used for a different event', self.rejected()[-1])

    def test_a_long_that_paid_its_fee_in_coin_closes(self):
        # Alpaca keeps a crypto buy's fee out of the coin received, so the bot sells what it holds: 25 bps short.
        def trip(prefix, exit_qty, exit_order_qty=None, entry_fee=None):
            fill = {'qty': 2, 'price': 100.0, **({'fee': entry_fee} if entry_fee is not None else {})}
            return [event('order', f'{prefix}-o1', at_utc='2026-12-13T14:00:00Z', order_id=f'{prefix}-A', trade_id=prefix,
                          side='buy', role='entry', kind='limit', qty=2, limit_price=100.0),
                    event('fill', f'{prefix}-f1', at_utc='2026-12-13T14:05:00Z', order_id=f'{prefix}-A', **fill),
                    event('order', f'{prefix}-o2', at_utc='2026-12-13T15:00:00Z', order_id=f'{prefix}-B', trade_id=prefix,
                          side='sell', role='exit', kind='market', qty=exit_order_qty or exit_qty, reason='stop'),
                    event('fill', f'{prefix}-f2', at_utc='2026-12-13T15:00:01Z', order_id=f'{prefix}-B', qty=exit_qty,
                          price=100.0)]
        write_inbox(self.root, trip('coin', 1.995) + trip('half', 1.0) + trip('working', 1.995, exit_order_qty=2)
                    + trip('estimated', 1.995, entry_fee=0.05))
        self.assertEqual(ex.ingest(self.root, now=NOW)['bot1']['rejected'], 0)
        events, _ = ex.read_ledger(self.root / 'bot1' / 'ledger.jsonl')
        trades = {t['trade_id']: t for t in ex.build_trades(events)}
        self.assertEqual(trades['coin']['status'], 'closed')
        self.assertAlmostEqual(trades['coin']['fee_in_kind_qty'], 0.005)
        self.assertIsNone(trades['coin']['net_bps'])  # The unsold coin alone cannot prove the sale fee.
        self.assertEqual(trades['coin']['fee_status'], 'pending')
        self.assertEqual(trades['half']['status'], 'open')         # a real partial exit is not a fee
        self.assertEqual(trades['working']['status'], 'open')      # the exit order can still fill
        self.assertEqual(trades['estimated']['status'], 'closed')
        self.assertAlmostEqual(trades['estimated']['fees'], 0.05)  # the entry's reported fee covers it, not twice

    def test_a_filled_entry_with_no_exit_fill_yet_is_open(self):
        write_inbox(self.root, round_trip()[:2])
        ex.ingest(self.root, now=NOW)
        events, _ = ex.read_ledger(self.root / 'bot1' / 'ledger.jsonl')
        trade = ex.build_trades(events)[0]
        self.assertEqual((trade['status'], trade['problems']), ('open', []))

    def test_a_resent_event_may_carry_its_time_re_serialised_below_a_millisecond(self):
        # Alpaca re-reports an order's created_at with sub-microsecond jitter between reads; that is the same event.
        write_inbox(self.root, round_trip())
        ex.ingest(self.root, now=NOW)
        jitter = dict(round_trip()[0], at_utc='2026-12-13T14:00:00.000001Z')
        moved = dict(round_trip()[0], at_utc='2026-12-13T14:00:02Z')
        counts = ex.ingest(self.root, 'bot1', [json.dumps(jitter), json.dumps(moved)], now=NOW)['bot1']
        self.assertEqual((counts['duplicate'], counts['rejected']), (1, 1))
        self.assertIn('already used for a different event', self.rejected()[-1])

    def test_hostile_lines_are_refused_without_stopping_the_inbox(self):
        good = round_trip()
        hostile = ['{"schema": "priceranger.execution.v1", "bot": "bot1", "event_id": "n", "type": "order", '
                   '"account": "paper", "venue": "v", "asset": "BTC", "at_utc": "2026-12-13T14:00:00Z", '
                   '"order_id": "N", "trade_id": "N", "side": "buy", "role": "entry", "kind": "market", '
                   '"qty": 1, "meta": {"spread": NaN}}',
                   json.dumps(dict(good[0], event_id=['a'])),
                   json.dumps(dict(good[0], event_id='big', order_id='BIG', qty=10 ** 400)),
                   json.dumps(dict(good[0], event_id='tiny', order_id='TINY', qty=1e-200)),
                   '[' * 3000 + ']' * 3000]
        path = self.root / 'bot1' / 'inbox.jsonl'
        path.parent.mkdir(parents=True)
        path.write_text('\n'.join(hostile + [json.dumps(line) for line in good]) + '\n')
        counts = ex.ingest(self.root, now=NOW)['bot1']
        self.assertEqual((counts['accepted'], counts['rejected']), (4, len(hostile)))
        self.assertEqual(int((self.root / 'bot1' / '.inbox.offset').read_text()), path.stat().st_size)
        report = ex.reconcile(self.root, {}, no_proof, lambda t, d: 'collecting')
        json.dumps(report, allow_nan=False)

    def test_one_broken_bot_never_stops_another(self):
        ex.ingest(self.root, 'bot1', [json.dumps(line) for line in round_trip()], now=NOW)
        path = self.root / 'bot1' / 'ledger.jsonl'
        path.write_text(path.read_text().replace('"seq":2', '"seq":7'))
        write_inbox(self.root, [dict(line, bot='bot2') for line in round_trip()], bot='bot2')
        report = ex.ingest(self.root, now=NOW)
        self.assertIn('broken ledger', report['bot1']['error'])
        self.assertEqual(report['bot2']['accepted'], 4)

    def test_a_changed_ledger_is_reported_and_never_extended(self):
        ex.ingest(self.root, 'bot1', [json.dumps(line) for line in round_trip()], now=NOW)
        path = self.root / 'bot1' / 'ledger.jsonl'
        lines = path.read_text().splitlines()
        edited = json.loads(lines[1])
        edited['event']['price'] = 90.0
        lines[1] = json.dumps(edited)
        path.write_text('\n'.join(lines) + '\n')
        _, problem = ex.read_ledger(path)
        self.assertIn('line 2', problem)
        self.assertIn('broken ledger', ex.ingest(self.root, 'bot1', [], now=NOW)['bot1']['error'])
        report = ex.reconcile(self.root, {}, no_proof, lambda t, d: 'collecting')
        self.assertFalse(report['bots']['bot1']['intact'])
        self.assertEqual(len(report['errors']), 1)

    def test_unsealed_trades_are_account_results_not_model_evidence(self):
        ex.ingest(self.root, 'bot1', [json.dumps(line) for line in round_trip()], now=NOW)
        report = ex.reconcile(self.root, {}, no_proof, lambda t, d: 'collecting')
        account = report['bots']['bot1']['accounts']['paper']
        self.assertEqual(account['sealed']['trades'], 0)
        self.assertEqual(account['unsealed']['closed'], 1)
        # +100 bps gross less 1.0 of fees on a 200 entry: +50 bps net.
        self.assertAlmostEqual(account['unsealed']['mean_net_bps'], 50.0)
        unknown = round_trip('u', seal=SEAL)
        ex.ingest(self.root, 'bot1', [json.dumps(line) for line in unknown], now=NOW)
        report = ex.reconcile(self.root, {}, no_proof, lambda t, d: 'collecting')
        self.assertEqual(report['bots']['bot1']['accounts']['paper']['unknown_seals'], 1)

    def test_a_sealed_trade_is_reconciled_against_its_clock(self):
        clock = {'filled': True, 'entry_price': 99.9, 'net_bps': 80.0}
        issue = {'sha256': SEAL, 'issued_at_utc': '2026-12-13T14:00:30+00:00', 'fee_bps_per_side': 25.0,
                 'trade': {'side': 'long', 'entry': 99.95, 'take_profit': None, 'stop': None}}
        ex.ingest(self.root, 'bot1', [json.dumps(line) for line in round_trip(seal=SEAL)], now=NOW)
        report = ex.reconcile(self.root, {SEAL: {'track': 'm-123_h4', 'issue': issue, 'clock': clock}}, no_proof,
                              lambda t, d: 'collecting')
        account = report['bots']['bot1']['accounts']['paper']
        sealed = account['sealed']
        self.assertEqual((sealed['trades'], sealed['closed'], sealed['fill_agreement']), (1, 1, {'both': 1}))
        self.assertAlmostEqual(sealed['entry_slippage_bps'], (100.0 / 99.95 - 1) * 1e4)
        self.assertAlmostEqual(sealed['shortfall_bps'], 80.0 - 50.0)
        self.assertEqual(sealed['fee_assumed_bps'], 25.0)
        # The clock charged 25 a side and beat the account by 30: the account really paid 25 + 30 / 2 a side.
        self.assertEqual(account['costs']['BTC']['trades'], 1)
        self.assertAlmostEqual(account['costs']['BTC']['cost_bps_per_side'], 40.0)
        self.assertEqual(list(account['tracks']), ['m-123_h4'])
        self.assertAlmostEqual(sealed['latency_seconds'], 270.0)

    def test_decisions_count_seals_not_ticks_or_partial_fills(self):
        rows = round_trip(seal=SEAL)
        rows[0]['qty'] = 3
        ex.ingest(self.root, 'bot1', [json.dumps(e) for e in rows], now=NOW)
        issue = {'asset': 'BTC', 'issued_at_utc': '2026-12-13T14:00:30Z'}
        keys = [SEAL, 'cd' * 32, 'ef' * 32]
        seals = {key: {'track': 'm', 'issue': issue} for key in keys}
        def counts():
            report = ex.reconcile(self.root, seals, no_proof, lambda t, d: 'collecting')
            self.assertEqual(report['errors'], [])
            return report['bots']['bot1']['accounts']['paper']['assets']['BTC']
        self.assertIsNone(counts()['skipped'])
        decisions = [('deferred', 0), ('opened', 0), ('opened', 0), ('skipped', 1), ('deferred', 2)]
        with (self.root / 'bot1' / 'opportunities.jsonl').open('w') as stream:
            for kind, i in decisions:
                print(json.dumps(dict(bot='bot1', asset='BTC', event=kind, seal=keys[i], reason='asset_busy')), file=stream)
        out = counts()
        self.assertEqual([out[k] for k in ('eligible', 'attempted', 'skipped', 'deferred', 'partial_entries', 'closed')],
                         [3, 1, 1, 1, 1, 1])
        self.assertEqual(out['skip_reasons'], {'asset_busy': 1})

    def test_a_new_bot_whose_first_orders_are_still_working_does_not_lose_its_panel(self):
        directory = self.root / 'newbot'
        directory.mkdir(parents=True)
        line = json.dumps(dict(bot='newbot', asset='BTC', event='opened', seal=SEAL)) + '\n'
        (directory / 'opportunities.jsonl').write_text(line)
        self.assertEqual(ex.opportunities(directory, {SEAL: {'issue': {'asset': 'BTC'}}}, set()), {})
        self.assertEqual(ex.opportunities(directory, {SEAL: {'issue': {'asset': 'BTC'}}}, {'paper'}),
                         {('paper', SEAL): ('opened', None)})
        (directory / 'opportunities.jsonl').write_text(line.replace('newbot', 'other'))
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            ex.opportunities(directory, {SEAL: {'issue': {'asset': 'BTC'}}}, set())

    def test_the_schema_file_matches_the_validator(self):
        schema = json.loads((HERE / 'execution_v1.schema.json').read_text())
        by_type = {v['properties']['type']['const']: v for v in schema['oneOf']}
        self.assertEqual(set(by_type), set(ex.EVENT_TYPES))
        for kind, (required, optional) in ex.FIELDS.items():
            variant = by_type[kind]
            self.assertEqual(set(variant['required']), set(ex.COMMON) | set(required))
            self.assertEqual(set(variant['properties']), set(ex.COMMON) | set(required) | set(optional))
        self.assertEqual(by_type['order']['properties']['kind']['enum'], list(ex.KINDS))


class LabIntegrationTests(unittest.TestCase):
    def test_demo_bot_and_cli_report_through_the_lab(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'lab_runs', ledger_dir=root / 'forward_ledger',
                                      exec_dir=root / 'executions')
            lab.seed_demo(args)
            state = lab.snapshot(args.runs_dir, args.ledger_dir,
                                 lab.inventory(args.runs_dir, args.ledger_dir, args.exec_dir), True, args.exec_dir)
            self.assertEqual(state['errors'], [])
            bot = state['executions']['bots']['synthetic-demo-bot']
            self.assertTrue(bot['intact'])
            trade = bot['recent'][0]
            self.assertEqual(trade['link'], 'sealed')
            if trade['status'] == 'closed':
                self.assertAlmostEqual(trade['shortfall_bps'], trade['clock_net_bps'] - trade['net_bps'])
            inbox = root / 'bot.jsonl'
            inbox.write_text(''.join(json.dumps({**line, 'at_utc': line['at_utc'].replace('2026-12-13', '2025-01-02')})
                                     + '\n' for line in round_trip()))
            common = ['--runs-dir', str(args.runs_dir), '--exec-dir', str(args.exec_dir)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(lab.main(['exec', 'ingest', '--bot', 'bot1', '--file', str(inbox)] + common), 0)
                self.assertEqual(lab.main(['exec', 'verify'] + common), 0)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(lab.main(['exec', 'report', '--ledger-dir', str(args.ledger_dir)] + common), 0)
            report = json.loads(out.getvalue())
            self.assertEqual(sorted(report['executions']['bots']), ['bot1', 'synthetic-demo-bot'])

    def test_a_replay_takes_costs_from_enough_round_trips_and_never_gets_cheaper(self):
        def cost(trades, measured_bps, fee_bps=None):
            found = {'BTC': {'trades': trades, 'cost_bps_per_side': measured_bps, 'account': 'paper'}}
            fee, record = lab.replay_cost({'asset': 'BTC', 'asset_class': 'crypto'},
                                          argparse.Namespace(fee_bps=fee_bps, costs_from='bot1'), found)
            return fee, record['source']

        self.assertEqual(cost(lab.MIN_COST_TRADES - 1, 60.0), (25.0, 'default'))
        self.assertEqual(cost(lab.MIN_COST_TRADES, 60.0), (60.0, 'measured'))
        self.assertEqual(cost(lab.MIN_COST_TRADES, 10.0), (25.0, 'floor'))
        self.assertEqual(cost(lab.MIN_COST_TRADES, 60.0, fee_bps=80.0), (80.0, 'floor'))

    def test_eval_replays_at_the_cost_the_bot_paid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = argparse.Namespace(runs_dir=root / 'lab_runs', ledger_dir=root / 'forward_ledger',
                                      exec_dir=root / 'executions', costs_from='synthetic-demo-bot', fee_bps=None,
                                      horizon=4, warmup_days=7, points=60, note='measured costs')
            lab.seed_demo(args)
            measured = lab.bot_costs(args)
            # The demo bot pays a 25 bps fee and fills 4 then 6 bps worse than the clock: 30 a side.
            self.assertEqual(measured['SIM']['trades'], 1)
            self.assertAlmostEqual(measured['SIM']['cost_bps_per_side'], 30.0, delta=0.1)
            model, digest = lab.model_file(lab.HERE / 'lab_trend_trade.py')
            end = datetime(2025, 2, 1, tzinfo=timezone.utc)
            with patch.object(lab, 'MIN_COST_TRADES', 1):
                run = lab.save_run(args, model, digest, [lab.synthetic_payload(4)], end, 'Synthetic replay', measured)
            self.assertEqual(run['costs']['SIM']['source'], 'measured')
            fees = {r['trade']['fee_bps_per_side'] for r in run['assets']['SIM']['series'] if r.get('trade')}
            self.assertEqual(fees, {run['costs']['SIM']['fee_bps_per_side']})
            with self.assertRaisesRegex(ValueError, 'no reports from bot'):
                lab.bot_costs(argparse.Namespace(**{**vars(args), 'costs_from': 'nobody'}))


def alpaca_order(order_id, side, filled_qty, price, status='filled', client='', kind='market', created='2026-12-12T14:00:00.123456789Z',
                 filled_at='2026-12-12T14:01:00.5Z', symbol='BTC/USD', asset_class='crypto', qty=None, **extra):
    return {'id': order_id, 'client_order_id': client, 'symbol': symbol, 'asset_class': asset_class, 'side': side,
            'type': kind, 'qty': str(qty if qty is not None else filled_qty), 'filled_qty': str(filled_qty),
            'filled_avg_price': str(price) if price else None, 'status': status, 'created_at': created,
            'submitted_at': created, 'filled_at': filled_at if filled_qty else None, 'updated_at': filled_at,
            'canceled_at': filled_at if status == 'canceled' else None, 'expired_at': None, 'failed_at': None,
            'limit_price': None, 'stop_price': None, 'legs': None, **extra}


class FakeAlpaca:
    def __init__(self, orders, activities=None):
        self.orders, self.requests = orders, []
        self.activities = activities or []

    def __call__(self, request, timeout=None):
        self.requests.append((request.get_method(), request.full_url, dict(request.header_items())))
        body = json.dumps(self.orders if '/v2/orders' in request.full_url else self.activities).encode()
        return contextlib.closing(io.BytesIO(body))


class AlpacaAdapterTests(unittest.TestCase):
    ENV = {'APCA_API_KEY_ID': 'PKTESTKEY', 'APCA_API_SECRET_KEY': 'not-a-real-secret'}

    def orders(self):
        parent = alpaca_order('p1', 'buy', 0.5, 100.0, client=f'pr-{SEAL}-entry', kind='limit', limit_price='100',
                              order_class='bracket')
        parent['legs'] = [alpaca_order('tp1', 'sell', 0.5, 101.0, kind='limit', limit_price='101',
                                       created='2026-12-12T14:01:00Z', filled_at='2026-12-12T15:00:00Z'),
                          alpaca_order('sl1', 'sell', 0, None, status='canceled', kind='stop', stop_price='99',
                                       qty=0.5, created='2026-12-12T14:01:00Z', filled_at='2026-12-12T15:00:00Z')]
        return [parent,
                alpaca_order('u1', 'buy', 3, 200.0, symbol='NVDA', asset_class='us_equity', created='2026-12-12T16:00:00Z',
                             filled_at='2026-12-12T16:00:02Z'),
                alpaca_order('u2', 'sell', 3, 202.0, symbol='NVDA', asset_class='us_equity', created='2026-12-12T17:00:00Z',
                             filled_at='2026-12-12T17:00:01Z'),
                alpaca_order('n1', 'buy', 0, None, status='canceled', qty=None, notional='50'),
                alpaca_order('r1', 'buy', 0, None, status='rejected', qty=1, symbol='ETH/USD'),
                alpaca_order('o1', 'buy', 1, 5.0, symbol='SPY250117C00500000', asset_class='us_option')]

    def test_bots_that_share_an_account_report_only_the_orders_on_their_own_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, ledger = Path(tmp) / 'executions', Path(tmp) / 'ledger'
            for track, seal in (('mine@band', SEAL), ('other', 'b' * 64)):
                path = ledger / track / 'issues' / 'BTC' / '20261212T14.json'
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({'sha256': seal}))
            real = lab_alpaca.sync

            def sync(bot, *extra):
                fake = FakeAlpaca(self.orders())
                with patch.object(lab_alpaca, 'sync', lambda *a, **k: real(*a, **k, env=self.ENV, opener=fake, now=NOW)), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code = lab.main(['alpaca', '--bot', bot, '--exec-dir', str(root), '--ledger-dir', str(ledger),
                                     '--runs-dir', str(Path(tmp) / 'runs'), *extra])
                events, _ = ex.read_ledger(root / bot / 'ledger.jsonl')
                return code, {e['order_id'] for e in events if e['type'] == 'order'}
            self.assertEqual(sync('a', '--track', 'mine@band'), (0, {'p1', 'tp1', 'sl1'}), 'its entry and both legs')
            self.assertEqual(sync('b', '--track', 'other'), (0, set()))
            self.assertIn('u1', sync('c')[1], 'without --track the whole account, as before')
            for wrong in ('nobody', '../ledger/other'):
                self.assertNotEqual(sync('d', '--track', wrong)[0], 0)

    def test_sync_only_reads_links_seals_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeAlpaca(self.orders())
            result = lab_alpaca.sync(tmp, 'alpaca-paper', days=3, crypto_fee_bps=25, env=self.ENV, opener=fake, now=NOW)
            self.assertEqual(result['account'], 'paper')
            self.assertEqual(result['rejected'], 0)
            self.assertTrue(fake.requests)
            for method, url, headers in fake.requests:
                self.assertEqual(method, 'GET')
                if '/v2/account/activities?' in url:
                    self.assertTrue(url.startswith('https://paper-api.alpaca.markets/v2/account/activities?'))
                    self.assertIn('activity_types=FILL%2CCFEE%2CFEE', url)
                else:
                    self.assertTrue(url.startswith('https://paper-api.alpaca.markets/v2/orders?'))
                    self.assertIn('status=closed', url)
            ledger = (Path(tmp) / 'alpaca-paper' / 'ledger.jsonl').read_text()
            self.assertNotIn('not-a-real-secret', ledger)
            self.assertNotIn('PKTESTKEY', ledger)
            events, problem = ex.read_ledger(Path(tmp) / 'alpaca-paper' / 'ledger.jsonl')
            self.assertIsNone(problem)
            orders = {e['order_id']: e for e in events if e['type'] == 'order'}
            self.assertNotIn('n1', orders)                       # notional and never filled: no quantity
            self.assertNotIn('o1', orders)                       # options are outside the PriceRanger universe
            self.assertEqual((orders['p1']['seal'], orders['p1']['role']), (SEAL, 'entry'))
            self.assertEqual((orders['tp1']['role'], orders['tp1']['reason'], orders['tp1']['seal']), ('exit', 'take_profit', SEAL))
            self.assertEqual((orders['u1']['role'], orders['u2']['role']), ('entry', 'exit'))
            self.assertEqual(orders['u1']['trade_id'], orders['u2']['trade_id'])
            self.assertEqual(orders['p1']['asset'], 'BTC')
            fills = {e['order_id']: e for e in events if e['type'] == 'fill'}
            self.assertAlmostEqual(fills['p1']['fee'], 0.5 * 100 * 25e-4)
            self.assertEqual(fills['u1']['fee'], 0.0)
            self.assertIn('r1', {e['order_id'] for e in events if e['type'] == 'reject'})
            self.assertIn('sl1', {e['order_id'] for e in events if e['type'] == 'cancel'})
            again = lab_alpaca.sync(tmp, 'alpaca-paper', days=3, crypto_fee_bps=25, env=self.ENV, opener=fake, now=NOW)
            self.assertEqual((again['accepted'], again['rejected']), (0, 0))
            report = ex.reconcile(tmp, {}, no_proof, lambda t, d: 'collecting')
            account = report['bots']['alpaca-paper']['accounts']['paper']
            self.assertEqual(account['unknown_seals'], 1)        # sealed elsewhere: counted, not evidence here
            self.assertEqual(account['unsealed']['closed'], 2)
            self.assertEqual(account['unsealed']['fees_estimated'], 1)
            self.assertEqual(account['unsealed']['fees_pending'], 1)
            self.assertIsNone(account['unsealed']['mean_net_bps'])
            with self.assertRaisesRegex(ValueError, 'already reports a paper account'):
                lab_alpaca.sync(tmp, 'alpaca-paper', account='live', env=self.ENV, opener=fake, now=NOW)

    def test_posted_fees_replace_inference_without_changing_ledger_or_double_counting(self):
        orders = [alpaca_order('buy', 'buy', 2, 100, client=f'pr-{SEAL}-entry'),
                  alpaca_order('sell', 'sell', 1.997, 100, client=f'pr-{SEAL}-exit-time')]
        def activity(key, kind, **fields):
            return dict(id=key, activity_type=kind, status='executed', created_at='2026-12-12T14:02:00Z',
                        date='2026-12-14', description='never persisted', **fields)
        fake = FakeAlpaca(orders, [
            activity('a', 'FILL', symbol='BTC/USD', order_id='buy', side='buy', qty='2', price='100'),
            activity('b', 'FILL', symbol='BTC/USD', order_id='sell', side='sell', qty='1', price='100'),
            activity('c', 'FILL', symbol='BTC/USD', order_id='sell', side='sell', qty='.997', price='100'),
            activity('d', 'CFEE', symbol='BTCUSD', qty='-.003', price='100', net_amount='0'),
            activity('e', 'CFEE', net_amount='-.25'),
        ])
        issue = {'issued_at_utc': '2026-12-12T13:55:00Z', 'fee_bps_per_side': 25, 'trade': {'side': 'long'}}
        seals = {SEAL: {'track': 'm', 'issue': issue, 'clock': {'filled': True, 'net_bps': -50, 'entry_price': 100}}}
        with tempfile.TemporaryDirectory() as tmp:
            def report():
                result = ex.reconcile(tmp, seals, no_proof, lambda t, d: 'collecting')
                self.assertEqual(result['errors'], [])
                return result['bots']['edge']['accounts']['paper']
            lab_alpaca.sync(tmp, 'edge', env=self.ENV, opener=fake, now=NOW)
            directory = Path(tmp) / 'edge'
            ledger = directory / 'ledger.jsonl'
            original = ledger.read_bytes()
            pending = report()
            self.assertEqual((pending['sealed']['fees_pending'], pending['sealed']['days']), (1, 0))
            self.assertIsNone(pending['sealed']['mean_net_bps'])
            self.assertIsNone(pending['sealed']['shortfall_bps'])
            self.assertEqual(pending['costs'], {})
            # Bought and sold at 100: the prices made nothing, and the coin kept as a fee is not counted as a loss here.
            self.assertAlmostEqual(pending['sealed']['before_fees_usd'], 0)
            fake.activities.append(activity('f', 'CFEE', net_amount='-.25'))
            for expected in (1, 0):
                result = lab_alpaca.sync(tmp, 'edge', env=self.ENV, opener=fake, now=NOW, fees_only=True)
                self.assertEqual(result['activities_added'], expected)
            confirmed = report()
            self.assertEqual(ledger.read_bytes(), original)
            self.assertNotIn('never persisted', (directory / lab_fees.FILE).read_text())
            self.assertAlmostEqual(confirmed['sealed']['confirmed_net_usd'], -.80)
            self.assertAlmostEqual(confirmed['sealed']['mean_net_bps'], -40)
            self.assertEqual(confirmed['sealed']['days'], 1)
            self.assertAlmostEqual(confirmed['costs']['BTC']['cost_bps_per_side'], 20)
            fake.activities[-1]['net_amount'] = '-.75'
            with self.assertRaisesRegex(ValueError, 'Conflicting'):
                lab_alpaca.sync(tmp, 'edge', env=self.ENV, opener=fake, now=NOW, fees_only=True)

    def test_anonymous_debits_with_two_possible_allocations_stay_pending(self):
        fills = [dict(order_id=k, qty='1', price='100') for k in ('a', 'b')]
        self.assertEqual(lab_fees._cash_charges(fills, [{'net_amount': '-.15'}, {'net_amount': '-.25'}]), {})
        self.assertEqual(lab_fees._cash_charges(fills, [{'net_amount': '-.25'}] * 2), {'a': .25, 'b': .25})

    def test_daily_stock_charges_need_one_trade_and_both_postings(self):
        events = [dict(type='order', venue='alpaca', account='paper', order_id=k, side=k, asset='NVDA', trade_id='t')
                  for k in ('buy', 'sell')]
        rows = {key: dict(activity_type='FILL', order_id=key, side=key, symbol='NVDA', qty='1', price='100',
                          transaction_time='2026-12-11T14:00:00Z') for key in ('buy', 'sell')}
        for key, amount in [('CAT', '-0.01'), ('REG', '-0.11')]:
            self.assertFalse(lab_fees.by_order(events, rows, 'paper'))
            rows[key] = dict(activity_type='FEE', activity_sub_type=key, date='2026-12-11',
                             created_at='2026-12-12T01:00:00Z', status='executed', net_amount=amount)
        posted = lab_fees.by_order(events, rows, 'paper')
        self.assertAlmostEqual(posted['sell'][2], .12)
        self.assertFalse(lab_fees.by_order(events, rows, 'live'))
        rows['other'] = dict(rows['sell'], order_id='other')
        self.assertFalse(lab_fees.by_order(events, rows, 'paper'))

    def test_activity_cursor_repeats_fail_without_publishing_a_partial_backfill(self):
        fake = FakeAlpaca([], [dict(id=str(i), activity_type='FILL') for i in range(100)])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'pagination stalled'):
                lab_alpaca.sync(tmp, 'edge', env=self.ENV, opener=fake, now=NOW, fees_only=True)
            self.assertIn('page_token=99', fake.requests[-1][1])
            self.assertFalse((Path(tmp) / 'edge' / lab_fees.FILE).exists())

    def test_an_unlabelled_bracket_is_one_trade_without_a_phantom_leg(self):
        parent = alpaca_order('p', 'buy', 2, 100.0, symbol='AAPL', asset_class='us_equity', kind='limit',
                              limit_price='100', created='2026-12-12T14:00:00Z', filled_at='2026-12-12T14:00:05Z')
        parent['legs'] = [alpaca_order('tp', 'sell', 2, 101.0, symbol='AAPL', asset_class='us_equity', kind='limit',
                                       limit_price='101', created='2026-12-12T14:00:05Z',
                                       filled_at='2026-12-12T15:00:00.1Z'),
                          alpaca_order('sl', 'sell', 0, None, status='canceled', qty=2, symbol='AAPL',
                                       asset_class='us_equity', kind='stop', stop_price='99',
                                       created='2026-12-12T14:00:05Z', filled_at='2026-12-12T15:00:00.3Z')]
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeAlpaca([parent])
            lab_alpaca.sync(tmp, 'bracket', days=3, env=self.ENV, opener=fake, now=NOW)
            again = lab_alpaca.sync(tmp, 'bracket', days=3, env=self.ENV, opener=fake, now=NOW)
            self.assertEqual((again['accepted'], again['rejected']), (0, 0))
            events, _ = ex.read_ledger(Path(tmp) / 'bracket' / 'ledger.jsonl')
            trades = ex.build_trades(events)
            self.assertEqual([(t['trade_id'], t['status']) for t in trades], [('AAPL-1', 'closed')])
            state = json.loads((Path(tmp) / 'bracket' / '.alpaca.json').read_text())
            self.assertEqual(state['positions'], {'AAPL': 0.0})

    def test_keys_come_from_the_environment_and_live_is_explicit(self):
        with self.assertRaisesRegex(ValueError, 'APCA_API_KEY_ID'):
            lab_alpaca.credentials({})
        self.assertEqual(lab_alpaca.credentials({'ALPACA_API_KEY': 'a', 'ALPACA_SECRET_KEY': 'b'}), ('a', 'b'))
        self.assertEqual(lab_alpaca.default_account({}), 'paper')
        self.assertEqual(lab_alpaca.default_account({'ALPACA_PAPER_TRADE': 'false'}), 'live')
        self.assertEqual(lab_alpaca.stamp('2023-12-12T22:36:51.337711497Z'), '2023-12-12T22:36:51.337711+00:00')


if __name__ == '__main__':
    unittest.main()
