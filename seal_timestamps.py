#!/usr/bin/env python3
"""Independent timestamps for sealed forecasts.

A seal's SHA-256 shows the file was not edited later. It cannot show WHEN the file existed, because its issue time
comes from your own clock. This asks an outside timestamp authority (RFC 3161, the standard behind signed software)
to sign the time instead.

After each forward cycle, `stamp` writes one small text file listing the SHA-256 of every open seal not yet listed,
and gets a signed time for that file. Only a hash of the list is sent: never a forecast, a model or a token.

  <ledger>/<track>/timestamps/20261228T230512Z.txt   the list, in `sha256sum` format
  <ledger>/<track>/timestamps/20261228T230512Z.tsr   the authority's signed reply

Anyone can check one with standard tools, from the track's folder and without this script or PriceRanger:

  openssl ts -verify -data timestamps/NAME.txt -in timestamps/NAME.tsr -CAfile /etc/ssl/certs/ca-certificates.crt
  openssl ts -reply -in timestamps/NAME.tsr -text
  sha256sum --check --ignore-missing timestamps/NAME.txt

A seal counts as proven only if the signed time is before its bar closed. Each list names the one before it, with
its hash, and how many seals the track holds, so an earlier list cannot be dropped without breaking the chain.

The folder alone cannot show that the NEWEST list was dropped, or that other tracks exist. `stamp(public=True)` closes
that: it also posts the hash of each list to Sigstore's public log (Rekor), signed with one key per ledger.
Nobody, including you, can remove an entry, and anyone can look up everything a key ever posted. Announce your key
before you start: forecasts posted under another key, or never posted, are then not part of your record.

  <ledger>/.public-record-key.pem                    the private key, made on first use: keep it, never share it
  <ledger>/<track>/timestamps/20261228T230512Z.log.json   the log's signed receipt

  python3 seal_timestamps.py forward_ledger/my_model-abc123          # check every seal in a track, and the log

Standard library only. Signatures need the `openssl` command.
"""
from __future__ import annotations

import argparse
import atexit
import base64
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Their roots are in the certificate stores computers already ship with, so nobody has to trust a file from us.
# Tried in order, at most once each per cycle.
AUTHORITIES = (
    ('DigiCert', 'http://timestamp.digicert.com'),
    ('Sectigo', 'http://timestamp.sectigo.com'),
    ('GlobalSign', 'http://timestamp.globalsign.com/tsa/r6advanced1'),
)
FOLDER = 'timestamps'
BATCH_NAME = '%Y%m%dT%H%M%SZ'
SEAL_NAME = re.compile(r'\d{8}T\d{2}\.json')
ENTRY = re.compile(r'([0-9a-f]{64})  (issues/[A-Z0-9.\-]+/\d{8}T\d{2}\.json)')
HOUR = timedelta(hours=1)
SHA256_OID = bytes.fromhex('0609608648016503040201')
MAX_REPLY = 64 * 1024

LOG = 'https://rekor.sigstore.dev'
# The log signs a receipt for each entry with this key, published at {LOG}/api/v1/log/publicKey.
LOG_KEY = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE2G2Y+2tabdTV5BcGiBIx0a9fAFwr
kBbmLSGtks4L3qX6yYY0zufBnhC8Ur/iy55GhWP/9A/bY2LhC30M9+RYtw==
-----END PUBLIC KEY-----
"""
PRIVATE_KEY = '.public-record-key.pem'
RECEIPT = '.log.json'
KEY_LINE = '# public_record_key: '
MAX_LOG_REPLY = 64 * 1024 * 1024
MAX_LOOKUPS = 500


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---- RFC 3161: just enough DER to ask a question and read the answer ----------------------------------------

def _der(tag: int, body: bytes) -> bytes:
    if len(body) < 128:
        return bytes([tag, len(body)]) + body
    size = len(body).to_bytes((len(body).bit_length() + 7) // 8, 'big')
    return bytes([tag, 0x80 | len(size)]) + size + body


def _integer(value: int) -> bytes:
    return _der(0x02, value.to_bytes(value.bit_length() // 8 + 1, 'big'))


def request(digest: str, nonce: int) -> bytes:
    imprint = _der(0x30, _der(0x30, SHA256_OID + b'\x05\x00') + _der(0x04, bytes.fromhex(digest)))
    return _der(0x30, _integer(1) + imprint + _integer(nonce) + b'\x01\x01\xff')


def _parts(data: bytes) -> list[tuple[int, bytes]]:
    out, at = [], 0
    while at < len(data):
        tag, size, at = data[at], data[at + 1], at + 2
        if size & 0x80:
            count = size & 0x7f
            if not 1 <= count <= 4:
                raise ValueError('not a timestamp reply (unsupported length)')
            size, at = int.from_bytes(data[at:at + count], 'big'), at + count
        if at + size > len(data):
            raise ValueError('not a timestamp reply (truncated)')
        out.append((tag, data[at:at + size]))
        at += size
    return out


def read_reply(reply: bytes) -> dict:
    """The time, hash and nonce in a reply. This only reads them; `signature` checks who signed."""
    try:
        outer = _parts(_parts(reply)[0][1])
        status = int.from_bytes(_parts(outer[0][1])[0][1], 'big')
        if status not in (0, 1):
            raise ValueError(f'the authority refused (status {status})')
        signed = _parts(_parts(_parts(outer[1][1])[1][1])[0][1])
        content = next(body for tag, body in signed if tag == 0x30)
        info = _parts(_parts(_parts(_parts(content)[1][1])[0][1])[0][1])
        stamp = next(body for tag, body in info if tag == 0x18).decode('ascii')
        match = re.fullmatch(r'(\d{14})(?:\.(\d+))?Z', stamp)
        at = datetime.strptime(match[1], '%Y%m%d%H%M%S').replace(
            tzinfo=timezone.utc, microsecond=int((match[2] or '0')[:6].ljust(6, '0')))
        algorithm, imprint = _parts(info[2][1])
        if not algorithm[1].startswith(SHA256_OID):
            raise ValueError('the reply is not over a SHA-256 hash')
        # Integers in order: version, serial number, then the nonce.
        numbers = [int.from_bytes(body, 'big') for tag, body in info if tag == 0x02]
        return {'at': at, 'digest': imprint[1].hex(), 'nonce': numbers[2] if len(numbers) > 2 else None}
    except (IndexError, StopIteration, TypeError, UnicodeDecodeError) as err:
        raise ValueError(f'not a timestamp reply ({type(err).__name__})') from None


@functools.lru_cache(maxsize=1)
def _roots() -> str | None:
    """This computer's own trusted certificates as a PEM file, or None."""
    for name in (os.environ.get('SSL_CERT_FILE'), ssl.get_default_verify_paths().cafile,
                 '/etc/ssl/certs/ca-certificates.crt', '/etc/pki/tls/certs/ca-bundle.crt', '/etc/ssl/cert.pem'):
        if name and os.path.isfile(name):
            return name
    found = ssl.create_default_context().get_ca_certs(binary_form=True)     # Windows keeps them in its own store
    if not found:
        return None
    with tempfile.NamedTemporaryFile('w', suffix='.pem', prefix='priceranger-roots-', delete=False) as handle:
        handle.write(''.join(ssl.DER_cert_to_PEM_cert(cert) for cert in found))
    atexit.register(lambda: Path(handle.name).unlink(missing_ok=True))
    return handle.name


def signature(batch: Path, reply: Path) -> bool | None:
    """Whether `openssl` verifies the reply against this computer's trusted certificates; None if it cannot be
    checked here."""
    tool, roots = shutil.which('openssl'), _roots()
    if not tool or not roots:
        return None
    done = subprocess.run([tool, 'ts', '-verify', '-data', str(batch), '-in', str(reply), '-CAfile', roots],
                          capture_output=True, text=True, timeout=30)
    return done.returncode == 0 and 'Verification: OK' in done.stdout + done.stderr


# ---- batches -----------------------------------------------------------------------------------------------

def _batches(track: Path) -> list[Path]:
    """Finished batches, oldest first. A list without its signed reply does not count."""
    return sorted(p for p in (track / FOLDER).glob('*.txt') if p.with_suffix('.tsr').is_file())


def _entries(text: str) -> dict:
    return {match[2]: match[1] for match in map(ENTRY.fullmatch, text.splitlines()) if match}


def _closes(name: str) -> datetime:
    """When the bar a seal forecasts closes. Seals are named by the hour their bar opens."""
    return datetime.strptime(name[:11], '%Y%m%dT%H').replace(tzinfo=timezone.utc) + HOUR


def _post(url: str, body: bytes) -> bytes:
    req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/timestamp-query',
                                                          'User-Agent': 'priceranger-seal-timestamps/1'})
    with urllib.request.urlopen(req, timeout=15) as response:
        return response.read(MAX_REPLY)


def stamp(ledger_dir: Path, track: str, attempts: int | None = None, now: datetime | None = None,
          authorities=AUTHORITIES, post=_post, public: bool = False, ask=None) -> dict:
    """Timestamp the track's seals whose bar is still open and that no earlier batch lists. With `public`, also post
    the hash of each signed list to the public log, for good.

    Never raises: a forecast is sealed whether or not an authority answers. A seal missed here is tried again next
    cycle while its bar is open, and after that stays without an independent timestamp for good.
    """
    now = now or datetime.now(timezone.utc)
    result = _sign_batch(Path(ledger_dir), track, attempts, now, authorities, post, public)
    if public:
        result['public'] = publish(ledger_dir, track, now, ask or _ask)
    return result


def _sign_batch(ledger_dir: Path, track: str, attempts, now: datetime, authorities, post, public: bool) -> dict:
    root, batch, key = ledger_dir / track, None, None
    try:
        done = _batches(root)
        recent = (now - timedelta(days=1)).strftime(BATCH_NAME)
        listed = {name for path in done if path.name >= recent for name in _entries(path.read_text(encoding='utf-8'))}
        seals = [p for p in sorted((root / 'issues').glob('*/*.json')) if SEAL_NAME.fullmatch(p.name)]
        fresh = {p.relative_to(root).as_posix(): p for p in seals if _closes(p.name) > now}
        fresh = {name: sha256(path.read_bytes()) for name, path in fresh.items() if name not in listed}
        if not fresh:
            return {'stamped': 0}
        name = now.strftime(BATCH_NAME)
        folder = root / FOLDER
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        previous = f'{done[-1].name} {sha256(done[-1].read_bytes())}' if done else 'none'
        tracks = sum(1 for p in ledger_dir.iterdir() if (p / 'issues').is_dir())
        if public:
            try:
                key = public_key(ledger_dir)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass                                                        # `publish` reports why
        data = ('\n'.join([
            '# Sealed forecasts, independently timestamped. To check, from the folder above this one:',
            f'#   openssl ts -verify -data {FOLDER}/{name}.txt -in {FOLDER}/{name}.tsr -CAfile /etc/ssl/certs/ca-certificates.crt',
            f'#   openssl ts -reply -in {FOLDER}/{name}.tsr -text',
            f'#   sha256sum --check --ignore-missing {FOLDER}/{name}.txt',
            f'# track: {track}',
            f'# previous: {previous}',
            f'# seals_in_track: {len(seals)}',
            f'# tracks_in_ledger: {tracks}',
            *([f'# attempts: {int(attempts)}'] if attempts is not None else []),
            *([KEY_LINE + _one_line(key)] if key else []),
            *(f'{digest}  {seal}' for seal, digest in fresh.items())]) + '\n').encode()
        batch, reply = folder / f'{name}.txt', folder / f'{name}.tsr'
        partial = folder / f'{name}.partial'
        with open(batch, 'xb') as handle:
            handle.write(data)
        problems = []
        for who, url in authorities:
            try:
                nonce = secrets.randbits(63) | 1
                answer = post(url, request(sha256(data), nonce))
                read = read_reply(answer)
                if read['digest'] != sha256(data) or read['nonce'] != nonce:
                    raise ValueError('the reply is for another request')
                partial.write_bytes(answer)
                if signature(batch, partial) is False:
                    raise ValueError('its signature did not verify')
                os.replace(partial, reply)
                return {'stamped': len(fresh), 'authority': who, 'at': read['at'].isoformat(), 'batch': batch.name}
            except Exception as err:  # noqa: BLE001 -- the next authority, or the next cycle, may answer
                partial.unlink(missing_ok=True)
                problems.append(f'{who}: {err}')
        batch.unlink()
        return {'stamped': 0, 'waiting': len(fresh), 'problems': problems}
    except (OSError, ValueError) as err:
        return {'stamped': 0, 'problems': [f'{type(err).__name__}: {err}']}


def describe(result: dict) -> str | None:
    """One line for a runner's log, or None when there was nothing to stamp."""
    out, public = [], result.get('public') or {}
    if result.get('stamped'):
        out.append(f"timestamped {result['stamped']} seal(s): {result['authority']} signed {result['at']} ({result['batch']})")
    elif result.get('problems'):
        out.append('not independently timestamped yet: ' + '; '.join(result['problems']))
    if public.get('posted'):
        out.append(f"public log entry {public['log_index']}")
    if public.get('problem'):
        out.append(f"not in the public log yet: {public['problem']}")
    return '; '.join(out) or None


# ---- the public record: Sigstore's Rekor log ---------------------------------------------------------------

def _openssl(*args) -> bytes:
    tool = shutil.which('openssl')
    if not tool:
        raise ValueError('the public log needs openssl installed')
    done = subprocess.run([tool, *map(str, args)], capture_output=True, timeout=30)
    if done.returncode:
        raise ValueError(f'openssl {args[0]} failed')
    return done.stdout


def _one_line(pem: str) -> str:
    return ''.join(line for line in pem.splitlines() if not line.startswith('-----'))


def _pem(line: str) -> str:
    rows = [line[i:i + 64] for i in range(0, len(line), 64)]
    return '\n'.join(['-----BEGIN PUBLIC KEY-----', *rows, '-----END PUBLIC KEY-----', ''])


def public_key(ledger_dir: Path) -> str:
    """The ledger's public key. Its private half is made on first use; every track in the ledger shares it."""
    path = Path(ledger_dir) / PRIVATE_KEY
    if not path.is_file():
        new = path.with_name(f'{PRIVATE_KEY}.{secrets.token_hex(4)}')
        os.close(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            _openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', new)
            os.link(new, path)                                      # never replaces a key another clock just made
        except FileExistsError:
            pass
        finally:
            new.unlink()
    return _openssl('pkey', '-in', path, '-pubout').decode()


def _ask(path: str, body: dict):
    req = urllib.request.Request(LOG + path, data=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Accept': 'application/json', 'User-Agent': 'priceranger-seal-timestamps/1'})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read(MAX_LOG_REPLY))


def read_receipt(receipt: dict) -> dict:
    """What the log says it holds. This only reads it; `receipt_signature` checks the log signed it."""
    try:
        entry, = receipt.values()
        raw = base64.b64decode(entry['body'])
        body = json.loads(raw)
        spec = body['spec']
        if body['kind'] != 'hashedrekord' or spec['data']['hash']['algorithm'] != 'sha256':
            raise ValueError('not a log receipt (another kind of entry)')
        # The log names an entry by the hash of its contents. Worked out here, so a forged name cannot hide another entry.
        return {'id': sha256(b'\0' + raw), 'digest': spec['data']['hash']['value'], 'log_index': int(entry['logIndex']),
                'key': _one_line(base64.b64decode(spec['signature']['publicKey']['content']).decode()),
                'at': datetime.fromtimestamp(entry['integratedTime'], timezone.utc)}
    except (AttributeError, KeyError, TypeError, OverflowError) as err:
        raise ValueError(f'not a log receipt ({type(err).__name__})') from None


def receipt_signature(receipt: dict) -> bool:
    try:
        entry, = receipt.values()
        signed = json.dumps({k: entry[k] for k in ('body', 'integratedTime', 'logID', 'logIndex')},
                            sort_keys=True, separators=(',', ':')).encode()
        promise = base64.b64decode(entry['verification']['signedEntryTimestamp'])
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    with tempfile.TemporaryDirectory() as box:
        names = [Path(box) / name for name in ('key', 'signature', 'entry')]
        for path, data in zip(names, (LOG_KEY.encode(), promise, signed)):
            path.write_bytes(data)
        try:
            return b'Verified OK' in _openssl('dgst', '-sha256', '-verify', names[0], '-signature', names[1], names[2])
        except ValueError:
            if not shutil.which('openssl'):
                raise
            return False


def publish(ledger_dir: Path, track: str, now: datetime | None = None, ask=_ask) -> dict:
    """Post the past day's signed lists that are not in the public log yet. Never raises. A list posted after its bars
    closed no longer counts as public in time, but the record stays complete."""
    now, done = now or datetime.now(timezone.utc), {'posted': 0}
    try:
        recent = (now - timedelta(days=1)).strftime(BATCH_NAME)
        waiting = [p for p in _batches(Path(ledger_dir) / track)
                   if p.name >= recent and not p.with_suffix(RECEIPT).is_file()]
        for path in waiting:
            key, digest = public_key(ledger_dir), sha256(path.read_bytes())
            sig = _openssl('dgst', '-sha256', '-sign', Path(ledger_dir) / PRIVATE_KEY, path)
            receipt = ask('/api/v1/log/entries', {'apiVersion': '0.0.1', 'kind': 'hashedrekord', 'spec': {
                'data': {'hash': {'algorithm': 'sha256', 'value': digest}},
                'signature': {'content': base64.b64encode(sig).decode(),
                              'publicKey': {'content': base64.b64encode(key.encode()).decode()}}}})
            got = read_receipt(receipt)
            if (got['digest'], got['key']) != (digest, _one_line(key)):
                raise ValueError('the receipt is for another entry')
            if not receipt_signature(receipt):
                raise ValueError("the log's signature did not verify")
            partial = path.with_suffix('.partial')
            partial.write_text(json.dumps(receipt), encoding='utf-8')
            os.replace(partial, path.with_suffix(RECEIPT))
            done |= {'posted': done['posted'] + 1, 'log_index': got['log_index'], 'at': got['at'].isoformat()}
    except Exception as err:  # noqa: BLE001 -- a forecast stays sealed whether or not the log answers
        done['problem'] = f'{type(err).__name__}: {err}'
    return done


def receipts(track: Path) -> dict:
    """{list name: its log receipt, read} for the track. Unreadable ones are left out."""
    out = {}
    for path in sorted((track / FOLDER).glob(f'*{RECEIPT}')):
        try:
            out[path.name[:-len(RECEIPT)]] = read_receipt(json.loads(path.read_bytes()))
        except (OSError, ValueError):
            continue
    return out


def recorded(ledger_dir: Path, track: str) -> set:
    """The proven seals whose list was also in the public log before their bar closed."""
    root, out = Path(ledger_dir) / track, set()
    held = receipts(root)
    for path in _batches(root):
        try:
            entries, _, digest, at = read_batch(str(path), path.stat().st_mtime_ns)
        except (OSError, ValueError):
            continue
        receipt = held.get(path.stem)
        if receipt and receipt['digest'] == digest:
            out |= {name for name in entries if max(at, receipt['at']) < _closes(Path(name).name)}
    return out


def public_report(ledger_dir: Path, track: str, ask=_ask) -> dict | None:
    """Compare the folder with everything ever posted under its key. None if the track never used the public log."""
    ledger, problems, keys, known = Path(ledger_dir), [], set(), {}
    for path in _batches(ledger / track):
        keys |= {line[len(KEY_LINE):] for line in path.read_text(encoding='utf-8').splitlines() if line.startswith(KEY_LINE)}
    mine = receipts(ledger / track)
    keys |= {receipt['key'] for receipt in mine.values()}
    if not keys:
        return None
    if len(keys) > 1:
        problems.append(f'{len(keys)} different keys were used: ask why it changed')
    here = {sha256(path.read_bytes()) for folder in ledger.glob(f'*/{FOLDER}') for path in _batches(folder.parent)}
    for name, receipt in mine.items():
        if not receipt_signature(json.loads((ledger / track / FOLDER / f'{name}{RECEIPT}').read_bytes())):
            problems.append(f"{name}{RECEIPT}: the log's signature does not verify")
    for folder in ledger.glob(f'*/{FOLDER}'):
        known |= {receipt['id']: receipt for receipt in receipts(folder.parent).values()}
    absent = [r for r in known.values() if r['digest'] not in here]
    out = {'keys': sorted(keys), 'lists_posted': len(mine), 'public_before_close': len(recorded(ledger, track)),
           'log_searched': False}
    try:
        found = {uid for key in sorted(keys) for uid in ask('/api/v1/index/retrieve', {'publicKey': {
            'format': 'x509', 'content': base64.b64encode(_pem(key).encode()).decode()}})}
        unknown = sorted(uid for uid in found if uid[-64:] not in known)
        for i in range(0, min(len(unknown), MAX_LOOKUPS), 10):
            for receipt in ask('/api/v1/log/entries/retrieve', {'entryUUIDs': unknown[i:i + 10]}):
                absent += [got for got in [read_receipt(receipt)] if got['digest'] not in here]
        out |= {'log_searched': True, 'entries_under_key': len(found)}
        if len(unknown) > MAX_LOOKUPS:
            problems.append(f'{len(unknown) - MAX_LOOKUPS} more entries under this key were not looked up')
    except (OSError, ValueError) as err:
        problems.append(f'could not search the public log: {err}')
    if absent:
        absent.sort(key=lambda got: got['at'])
        problems.append(f'{len(absent)} list(s) posted under this key are not in this folder: ask for them')
        out['not_in_this_folder'] = [{'sha256': got['digest'], 'logged_at': got['at'].isoformat(),
                                      'log_index': got['log_index']} for got in absent[-20:]]
    return out | {'problems': problems}


@functools.lru_cache(maxsize=20000)
def read_batch(path: str, _written: int) -> tuple[dict, str, str, datetime]:
    data = Path(path).read_bytes()
    read = read_reply(Path(path).with_suffix('.tsr').read_bytes())
    if read['digest'] != sha256(data):
        raise ValueError('the list was changed after it was signed')
    text = data.decode()
    previous = next((line[12:] for line in text.splitlines() if line.startswith('# previous: ')), '')
    return _entries(text), previous, sha256(data), read['at']


def proven(ledger_dir: Path, track: str) -> dict:
    """{seal: (its SHA-256, the signed time)} for every seal signed before its bar closed. Unreadable batches are
    left out here and explained by `report`."""
    out = {}
    for path in _batches(Path(ledger_dir) / track):
        try:
            entries, _, _, at = read_batch(str(path), path.stat().st_mtime_ns)
        except (OSError, ValueError):
            continue
        out.update({name: (digest, at) for name, digest in entries.items() if at < _closes(Path(name).name)})
    return out


def report(ledger_dir: Path, track: str, signatures: bool = False) -> dict:
    """How much of a track an outsider can check. `signatures` also has openssl verify every reply (slower)."""
    root, proven, late, problems, before = Path(ledger_dir) / track, {}, set(), [], 'none'
    batches = _batches(root)
    for path in batches:
        try:
            entries, previous, digest, at = read_batch(str(path), path.stat().st_mtime_ns)
            if previous != before:
                problems.append(f'{path.name}: the chain is broken, it follows {previous.split(" ")[0]}')
            before = f'{path.name} {digest}'
            if signatures:
                checked = signature(path, path.with_suffix('.tsr'))
                if not checked:
                    raise ValueError('cannot check signatures: install openssl' if checked is None
                                     else 'the signature does not verify')
        except (OSError, ValueError) as err:
            problems.append(f'{path.name}: {err}')
            continue
        for name, seal in entries.items():
            if at < _closes(Path(name).name):
                proven[name] = seal
            else:
                late.add(name)
    seals = {p.relative_to(root).as_posix(): p for p in (root / 'issues').glob('*/*.json')}
    for name, digest in proven.items():
        if name not in seals:
            problems.append(f'{name}: timestamped, but the seal is missing')
        elif sha256(seals[name].read_bytes()) != digest:
            problems.append(f'{name}: changed after it was timestamped')
    return {'track': track, 'seals': len(seals), 'proven_before_close': len(proven),
            'signed_after_close': len(late - set(proven)), 'not_timestamped': len(set(seals) - set(proven) - late),
            'batches': len(batches), 'first_proven_target_utc': min((Path(n).stem for n in proven), default=None),
            'signatures_checked': signatures, 'problem_count': len(problems), 'problems': problems[:20]}


def main(argv=None) -> int:
    cli = argparse.ArgumentParser(description='Check the independent timestamps on a track of sealed forecasts.')
    cli.add_argument('track', type=Path, help='A track folder, e.g. forward_ledger/my_model-abc123')
    track = cli.parse_args(argv).track.resolve()
    if not (track / 'issues').is_dir():
        cli.error(f'{track} is not a track folder: it has no issues/')
    result = report(track.parent, track.name, signatures=True)
    public = public_report(track.parent, track.name)
    if public:
        result['public_record'] = public
    print(json.dumps(result, indent=2))
    return 1 if result['problems'] or (public and public['problems']) else 0


if __name__ == '__main__':
    sys.exit(main())
