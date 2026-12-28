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
its hash, and how many seals the track holds, so an earlier list cannot be dropped without breaking the chain. What
this cannot show: forecasts kept in a separate ledger that nobody was told about.

  python3 seal_timestamps.py forward_ledger/my_model-abc123          # check every seal in a track

Standard library only. Signatures are checked with the `openssl` command when it is installed.
"""
from __future__ import annotations

import argparse
import atexit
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
          authorities=AUTHORITIES, post=_post) -> dict:
    """Timestamp the track's seals whose bar is still open and that no earlier batch lists.

    Never raises: a forecast is sealed whether or not an authority answers. A seal missed here is tried again next
    cycle while its bar is open, and after that stays without an independent timestamp for good.
    """
    now = now or datetime.now(timezone.utc)
    root, batch = Path(ledger_dir) / track, None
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
        tracks = sum(1 for p in Path(ledger_dir).iterdir() if (p / 'issues').is_dir())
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
    if result.get('stamped'):
        return f"timestamped {result['stamped']} seal(s): {result['authority']} signed {result['at']} ({result['batch']})"
    if result.get('problems'):
        return 'not independently timestamped yet: ' + '; '.join(result['problems'])
    return None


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
    print(json.dumps(result, indent=2))
    return 1 if result['problems'] else 0


if __name__ == '__main__':
    sys.exit(main())
