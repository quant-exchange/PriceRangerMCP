"""Independent timestamps: a real RFC 3161 authority and a stand-in public log, both signing locally with openssl."""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import priceranger_lab as lab
import seal_timestamps as st
import starter_forward_timer as timer

CONFIG = """
[tsa]
default_tsa = here
[here]
serial = {0}/serial
crypto_device = builtin
signer_cert = {0}/tsa.pem
signer_key = {0}/tsa.key
signer_digest = sha256
default_policy = 1.2.3.4
digests = sha256
[root]
basicConstraints = critical,CA:TRUE
[leaf]
extendedKeyUsage = critical,timeStamping
"""


@unittest.skipUnless(shutil.which('openssl'), 'needs openssl')
class TimestampTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.box = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.box.cleanup)
        d = cls.home = Path(cls.box.name)
        (d / 'ts.cnf').write_text(CONFIG.format(d))
        (d / 'serial').write_text('01')
        run = lambda *a: subprocess.run(['openssl', *a], cwd=d, check=True, capture_output=True)  # noqa: E731
        for name in ('root', 'tsa'):
            run('req', '-newkey', 'rsa:2048', '-nodes', '-keyout', f'{name}.key', '-out', f'{name}.csr', '-subj', f'/CN=test {name}')
        run('x509', '-req', '-in', 'root.csr', '-signkey', 'root.key', '-out', 'root.pem', '-extfile', 'ts.cnf', '-extensions', 'root')
        run('x509', '-req', '-in', 'tsa.csr', '-CA', 'root.pem', '-CAkey', 'root.key', '-set_serial', '2', '-out', 'tsa.pem',
            '-extfile', 'ts.cnf', '-extensions', 'leaf')

    def setUp(self):
        trusted = patch.dict(os.environ, {'SSL_CERT_FILE': str(self.home / 'root.pem')})
        trusted.start()
        self.addCleanup(trusted.stop)
        st._roots.cache_clear()
        self.addCleanup(st._roots.cache_clear)
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.ledger, self.track = Path(box.name), Path(box.name) / 'model-abc'
        self.now = datetime.now(timezone.utc)

    def authority(self, _url, body):
        self.asked = body
        (self.home / 'q.tsq').write_bytes(body)
        subprocess.run(['openssl', 'ts', '-reply', '-config', 'ts.cnf', '-queryfile', 'q.tsq', '-out', 'r.tsr'],
                       cwd=self.home, check=True, capture_output=True)
        return (self.home / 'r.tsr').read_bytes()

    def seal(self, asset, hours=1):
        at = self.now + timedelta(hours=hours)
        path = self.track / 'issues' / asset / f'{at:%Y%m%dT%H}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(timer.seal({'asset': asset, 'secret': 'my band'})))
        return path

    def stamp(self, seconds=0, post=None, **more):
        return st.stamp(self.ledger, 'model-abc', now=self.now + timedelta(seconds=seconds), post=post or self.authority,
                        authorities=[('Test', 'http://test')], **more)

    def problems(self):
        return st.report(self.ledger, 'model-abc', signatures=True)['problems']

    def test_open_seals_are_signed_once_and_standard_tools_agree(self):
        seal, _closed = self.seal('BTC'), self.seal('ETH', hours=-3)
        first = self.stamp(attempts=7)
        self.assertEqual((first['stamped'], first['authority']), (1, 'Test'))
        self.assertEqual(self.stamp(1), {'stamped': 0})
        batch = self.track / 'timestamps' / first['batch']
        self.assertIn('# attempts: 7\n', batch.read_text())
        self.assertNotIn(b'my band', self.asked)
        self.assertNotIn('my band', batch.read_text())
        outside = subprocess.run(['openssl', 'ts', '-verify', '-data', batch, '-in', batch.with_suffix('.tsr'), '-CAfile',
                                  self.home / 'root.pem'], capture_output=True, text=True)
        self.assertEqual(outside.returncode, 0, outside.stderr)
        self.assertIn(f'{st.sha256(seal.read_bytes())}  issues/BTC/{seal.name}', batch.read_text())
        got = st.report(self.ledger, 'model-abc', signatures=True)
        self.assertEqual((got['proven_before_close'], got['not_timestamped'], got['problems']), (1, 1, []))

    def test_a_signature_after_the_close_proves_nothing(self):
        self.seal('BTC', hours=-2)
        self.assertEqual(self.stamp(-7200)['stamped'], 1)       # our clock claims it was early; the authority's does not
        got = st.report(self.ledger, 'model-abc')
        self.assertEqual((got['proven_before_close'], got['signed_after_close']), (0, 1))
        self.assertEqual(st.proven(self.ledger, 'model-abc'), {})

    def test_tampering_shows(self):
        batches = []
        for i, asset in enumerate(('BTC', 'ETH', 'SOL')):
            seal = self.seal(asset)
            batches.append(self.track / 'timestamps' / self.stamp(i)['batch'])
        self.assertEqual(self.problems(), [])
        keep = {p: p.read_bytes() for p in self.track.rglob('*') if p.is_file()}

        def after(change):
            change()
            found = ' '.join(self.problems())
            for path, data in keep.items():
                path.write_bytes(data)
            return found
        forged = keep[batches[0].with_suffix('.tsr')].replace(f'{self.now:%Y%m%d}'.encode(), b'20200101', 1)
        self.assertIn('changed after', after(lambda: seal.write_text('{}')))
        self.assertIn('seal is missing', after(seal.unlink))
        self.assertIn('chain is broken', after(batches[1].unlink))
        self.assertIn('list was changed', after(lambda: batches[0].write_text('# attempts: 1\n')))
        self.assertIn('does not verify', after(lambda: batches[0].with_suffix('.tsr').write_bytes(forged)))
        self.assertEqual(self.problems(), [])

    def test_a_bad_or_absent_authority_never_blocks_a_seal_and_is_retried(self):
        self.seal('BTC')
        body = {}

        def replay(url, asked):                                  # a genuine reply, but to an earlier question
            return body.setdefault('reply', self.authority(url, asked))

        def untrusted(url, asked):
            os.environ['SSL_CERT_FILE'] = str(self.home / 'tsa.pem')
            st._roots.cache_clear()
            return self.authority(url, asked)
        for post, why in ((lambda *_: (_ for _ in ()).throw(OSError('offline')), 'offline'),
                          (lambda *_: b'<html>busy</html>', 'not a timestamp reply'), (untrusted, 'did not verify')):
            got = self.stamp(post=post)
            self.assertEqual((got['stamped'], got['waiting']), (0, 1))
            self.assertIn(why, got['problems'][0])
            self.assertEqual(list((self.track / 'timestamps').iterdir()), [])
        os.environ['SSL_CERT_FILE'] = str(self.home / 'root.pem')
        st._roots.cache_clear()
        replay('', st.request('00' * 32, 5))
        self.assertIn('another request', self.stamp(post=replay)['problems'][0])
        self.assertEqual(self.stamp()['stamped'], 1)

    def log(self, path, body):
        """The three calls we make to the public log, answered as the real one does."""
        if path.endswith('index/retrieve'):
            return [uid for uid, (key, _) in self.entries.items() if key == body['publicKey']['content']]
        if path.endswith('entries/retrieve'):
            return [{uid: self.entries[uid][1]} for uid in body['entryUUIDs']]
        spec = body['spec']
        for name, text in (('u.pub', spec['signature']['publicKey']['content']), ('u.sig', spec['signature']['content'])):
            (self.home / name).write_bytes(base64.b64decode(text))
        raw = json.dumps(body).encode()
        entry = {'body': base64.b64encode(raw).decode(), 'integratedTime': int(self.now.timestamp() + self.log_delay),
                 'logID': 'test', 'logIndex': len(self.entries)}
        (self.home / 'e').write_bytes(json.dumps(entry, sort_keys=True, separators=(',', ':')).encode())
        signed = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', 'log.key', 'e'], cwd=self.home, check=True, capture_output=True)
        entry['verification'] = {'signedEntryTimestamp': base64.b64encode(signed.stdout).decode()}
        uid = 'f' * 16 + st.sha256(b'\0' + raw)
        self.entries[uid] = (spec['signature']['publicKey']['content'], entry)
        return {uid: entry}

    def public(self, seconds=0, track='model-abc', ask=None):
        return st.stamp(self.ledger, track, now=self.now + timedelta(seconds=seconds), post=self.authority,
                        authorities=[('Test', '')], public=True, ask=ask or self.log)

    def record(self):
        return st.public_report(self.ledger, 'model-abc', ask=self.log)

    def use_log(self):
        self.entries, self.log_delay = {}, 1
        run = lambda *a: subprocess.run(['openssl', *a], cwd=self.home, check=True, capture_output=True).stdout.decode()  # noqa: E731
        run('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', 'log.key')
        key = patch.object(st, 'LOG_KEY', run('pkey', '-in', 'log.key', '-pubout'))
        key.start()
        self.addCleanup(key.stop)

    def test_the_public_log_shows_a_dropped_newest_list_and_a_hidden_track(self):
        self.use_log()
        self.seal('BTC')
        self.public()
        seal = self.seal('ETH')
        last = self.track / 'timestamps' / self.public(1)['batch']
        self.assertEqual((self.record()['public_before_close'], self.record()['problems']), (2, []))
        self.assertEqual((self.ledger / st.PRIVATE_KEY).stat().st_mode & 0o077, 0)
        listed = last.read_text()
        self.assertIn(st.KEY_LINE + self.record()['keys'][0], listed)
        saved = {p: p.read_bytes() for p in (seal, last, last.with_suffix('.tsr'), last.with_suffix(st.RECEIPT))}

        for path in saved:
            path.unlink()
        self.assertEqual(self.problems(), [])                    # the folder alone looks perfect
        gone = self.record()
        self.assertEqual([r['sha256'] for r in gone['not_in_this_folder']], [st.sha256(listed.encode())])
        last.write_bytes(saved[last])                            # its unsigned list alone does not count as having it
        self.assertEqual(len(self.record()['not_in_this_folder']), 1)
        last.unlink()
        first = next((self.track / 'timestamps').glob(f'*{st.RECEIPT}'))      # nor does another receipt under its name
        uid = list(self.entries)[1]
        first.write_text(json.dumps({uid: next(iter(json.loads(first.read_bytes()).values()))}))
        self.assertEqual(len(self.record()['not_in_this_folder']), 1)
        for path, data in saved.items():
            path.write_bytes(data)
        self.assertEqual(self.record()['problems'], [])

        other = self.ledger / 'losing-track'
        shutil.copytree(self.track / 'issues', other / 'issues')
        self.public(2, track='losing-track')
        self.assertEqual(self.record()['problems'], [])
        shutil.rmtree(other)
        self.assertIn('1 list(s) posted under this key are not in this folder', self.record()['problems'][0])

    def test_the_public_log_must_answer_honestly_and_in_time(self):
        self.use_log()
        self.seal('BTC')

        def altered(change):
            def ask(path, body):
                receipt = self.log(path, body)
                change(next(iter(receipt.values())))
                return receipt
            return ask
        for ask, why in ((lambda *_: (_ for _ in ()).throw(OSError('offline')), 'offline'), (lambda *_: {'code': 500}, 'not a log receipt'),
                         (altered(lambda e: e.update(integratedTime=1)), 'did not verify'), (altered(lambda e: e.pop('verification')), 'did not verify'),
                         (lambda path, body: next({u: e} for u, (_, e) in self.entries.items()), 'another entry')):
            if why == 'another entry':
                self.entries = {}
                other = self.ledger / 'x' / 'issues' / 'BTC'
                shutil.copytree(self.track / 'issues' / 'BTC', other)
                self.public(track='x')
            got = self.public(ask=ask)
            self.assertIn(why, got['public']['problem'])
            self.assertIn('not in the public log yet', st.describe(got))
        self.assertEqual(st.recorded(self.ledger, 'model-abc'), set())
        self.assertEqual(len(st.proven(self.ledger, 'model-abc')), 1)      # the signed time never depended on the log
        self.log_delay = 7200
        self.assertEqual(self.public()['public']['posted'], 1)             # late: on the record, but not in time
        self.assertEqual(st.recorded(self.ledger, 'model-abc'), set())
        self.assertEqual(self.public(), {'stamped': 0, 'public': {'posted': 0}})

    def test_nothing_is_posted_unless_asked(self):
        self.seal('BTC')
        with patch.object(st, '_ask', side_effect=AssertionError('posted')):
            self.stamp()
        self.assertFalse((self.ledger / st.PRIVATE_KEY).exists())
        self.assertIsNone(st.public_report(self.ledger, 'model-abc'))

    def test_the_lab_stamps_after_a_tick_even_one_that_failed_and_shows_it(self):
        self.use_log()
        target = (self.now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        record = {'asset': 'BTC', 'horizon_hours': 1, 'target_time_utc': target.strftime(timer.FMT),
                             'target_end_utc': (target + timedelta(hours=1)).strftime(timer.FMT), 'anchor': 100.0,
                             'issued_at_utc': self.now.isoformat(), 'published_band': [90, 110], 'candidate_band': [95, 105]}
        model = self.ledger / 'model.py'
        model.write_text('def predict_live(*a):\n    return {}\n')
        args = SimpleNamespace(model=model, band=None, horizon=1, ledger_dir=self.ledger / 'l', runs_dir=self.ledger / 'r',
                               assets=['BTC', 'ETH'], watch=False, interval_minutes=15, exec_dir=None, public_record=True)
        args.runs_dir.mkdir()

        def tick(_args, _model, key, *_):
            path = args.ledger_dir / key / 'issues' / 'BTC' / f'{target:%Y%m%dT%H}.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(timer.seal({**record, 'model': key})))
            raise ConnectionError('ETH failed')
        stamp = st.stamp
        with patch.object(lab, 'forward_tick', tick), patch.object(timer, 'resolve_token', return_value='t'), \
                patch.object(st, 'stamp', lambda *a, **k: stamp(*a, **k, authorities=[('Test', '')], post=self.authority, ask=self.log)), \
                self.assertRaises(ConnectionError):
            lab.forward(args)
        state = lab.snapshot(args.runs_dir, args.ledger_dir, lab.inventory(args.runs_dir, args.ledger_dir))
        self.assertEqual(state['errors'], [])
        self.assertTrue(state['clocks'][0]['recent'][0]['timestamped'].startswith(f'{self.now:%Y-%m-%d}'))
        self.assertEqual([(t['timestamped'], t['public']) for t in state['tracks'].values()], [(1, 1)])


if __name__ == '__main__':
    unittest.main()
