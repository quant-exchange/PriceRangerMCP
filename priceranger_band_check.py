#!/usr/bin/env python3
"""Grade PriceRanger's 90% hour-ahead band against EWMA, GARCH(1,1) and a time-of-day EWMA.

Downloads the band's own hourly receipts from the PriceRanger API, rebuilds every baseline from the
closes in those receipts, and writes one PNG (plus a CSV and a JSON) showing, for every asset and for
each stock session, where the band beats which baseline. Every formula is in this file.

    python priceranger_band_check.py                              # PRICERANGER_API_TOKEN holds your token
    python priceranger_band_check.py --email you@example.com      # or sign in: prompts for password (and 2FA)
    python priceranger_band_check.py --end 2026-11-12             # only target bars that closed by a date
    python priceranger_band_check.py --save-dir receipts          # keep the downloads
    python priceranger_band_check.py --from-dir receipts          # re-grade saved downloads offline

Credentials: put the personal token from Settings (API & MCP token, the same one MCP uses) in
PRICERANGER_API_TOKEN, or sign in with --email and your password (prompted, or PRICERANGER_PASSWORD).
Nothing is written anywhere. The receipts include licensed prices: they are for your evaluation, not
for redistribution. Needs Python 3.9 or newer, resvg-py and a system font (e.g. DejaVu Sans),
plus tzdata on Windows:
    python -m pip install "resvg-py>=0.3.2,<1" tzdata

What is graded, per hour and asset (all three baselines are centred on the anchor price the band was
published on, and their last update uses that anchor, so they know exactly what the band knew):
  band      PriceRanger's model-free 90% band (band90_lo / band90_hi), the product
  ewma      EWMA RiskMetrics 90% band (lambda 0.94) published with each receipt (ewma90_lo / ewma90_hi);
            this script also recomputes it from the closes and reports how closely they agree
  garch     GARCH(1,1), fixed alpha 0.10 / beta 0.85, variance-targeted on the mean squared return so
            far, 168-return warm-up, normal 90% interval
  tod_ewma  time-of-day EWMA: lambda 0.94 EWMA of within-session returns (gaps over 90 minutes skipped)
            times the mean |return| for that New York hour, pooled across the asset class and built
            only from earlier days; normal 90% interval
Score: the interval (Winkler) score at alpha 0.10, in % of the anchor; lower is better. Skill against a
baseline = (1 - mean band score / mean baseline score) x 100, so positive means the band did better.
Each asset gets a paired test on the hourly score difference (standard error = the larger of i.i.d.
and Newey-West with a Bartlett kernel and floor(4(n/100)^(2/9)) lags), Benjamini-Yekutieli corrected
across assets x baselines within each asset class at 5%. "Pooled" is the same test on the hour-by-hour
average difference across the class.
"""
from __future__ import annotations

import argparse
import csv
import getpass
import http.cookiejar
import importlib.util
import json
import math
import os
import statistics
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

API_URL = os.environ.get('PRICERANGER_API_URL', 'https://priceranger.ai')
# The personal token from Settings works for the API and MCP alike; a browser session token works too.
TOKEN_VARIABLES = ('PRICERANGER_API_TOKEN', 'PRICERANGER_MCP_TOKEN', 'PRICERANGER_SESSION_TOKEN')
FMT = '%Y-%m-%d %H:%M:%S'
try:
    NY = ZoneInfo('America/New_York')
except ZoneInfoNotFoundError:  # Windows ships no time-zone database
    raise SystemExit('No time-zone database found: python -m pip install tzdata') from None
ALPHA = 0.10
Z = NormalDist().inv_cdf(1 - ALPHA / 2)
LAMBDA = 0.94
GARCH_ALPHA, GARCH_BETA, GARCH_WARMUP = 0.10, 0.85, 168
RISKMETRICS_SEED = 60
TOD_SEED = 30
SESSION_GAP = timedelta(minutes=90)
PROFILE_MIN_RETURNS = 3000
PROFILE_MIN_PER_HOUR = 50
FAMILY_ALPHA = 0.05
EWMA_CHECK_BURN_IN = 300
BASELINES = ('ewma', 'garch', 'tod_ewma')
LABEL = {'ewma': 'EWMA (RiskMetrics)', 'garch': 'GARCH(1,1)', 'tod_ewma': 'Time-of-day EWMA'}
COLOR = {'ewma': '#e8a33d', 'garch': '#8e6bd8', 'tod_ewma': '#2a9d8f'}
CLASS_ORDER = ('stock', 'crypto', 'metal')
SESSIONS = (('all', 'All hours'), ('first_after_gap', 'First bar after\na no-trade gap'),
            ('pre_market', 'Pre-market'), ('open_bar', 'Bar holding\nthe 9:30 open'),
            ('regular', 'Rest of the\nregular session'), ('after_hours', 'After-hours'))


# ---- download ------------------------------------------------------------------------------------

class Api:
    """Session-cookie client for the PriceRanger REST API."""

    def __init__(self, base: str, token: str | None = None):
        self.base = base.rstrip('/')
        self.token = token
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, path: str, body: dict | None = None):
        request = urllib.request.Request(
            self.base + path, data=None if body is None else json.dumps(body).encode(),
            method='GET' if body is None else 'POST',
            headers={'Accept': 'application/json', 'User-Agent': 'priceranger-band-check/1'})
        if body is not None:
            request.add_header('Content-Type', 'application/json')
        if self.token:
            request.add_header('Authorization', f'Bearer {self.token}')
        try:
            with self.opener.open(request, timeout=120) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors='replace')[:300]
            raise SystemExit(f'{self.base}{path} answered {error.code}: {detail}') from None

    def login(self, email: str, password: str) -> None:
        answer = self.request('/api/auth/login', {'email': email, 'password': password})
        if answer.get('requires2FA'):
            code = input('Two-factor code: ').strip()
            self.request('/api/auth/2fa-verify', {'pendingToken': answer['pendingToken'], 'code': code})


def download(api: Api, wanted: set[str] | None, save_dir: Path | None) -> list[dict]:
    listing = api.request('/api/band-receipts')
    names = [entry['asset'] for entry in listing.get('assets', []) if not wanted or entry['asset'] in wanted]
    payloads = []
    for count, name in enumerate(names, 1):
        print(f'  downloading {name} ({count}/{len(names)})', file=sys.stderr)
        payload = api.request(f'/api/band-receipts/{name}')
        payloads.append(payload)
        if save_dir:
            save_dir.mkdir(parents=True, exist_ok=True)
            (save_dir / f'{name}.json').write_text(json.dumps(payload))
    return payloads


def load_dir(directory: Path, wanted: set[str] | None) -> list[dict]:
    payloads = []
    for path in sorted(directory.glob('*.json')):
        payload = json.loads(path.read_text())
        if isinstance(payload, dict) and 'rows' in payload and (not wanted or payload.get('asset') in wanted):
            payloads.append(payload)
    return payloads


# ---- per-asset series and baselines ----------------------------------------------------------------

def ny(stamp: datetime) -> datetime:
    return stamp.replace(tzinfo=timezone.utc).astimezone(NY)


class Asset:
    """One asset's receipts, its traded-bar closes, and the baseline filter states over them."""

    def __init__(self, payload: dict):
        self.name = payload['asset']
        self.cls = payload.get('asset_class') or 'unknown'
        columns = payload['columns']
        self.rows = []
        for values in payload['rows']:
            row = dict(zip(columns, values))
            self.rows.append({'target': datetime.strptime(row['target_bar_utc'], FMT),
                              'anchor': float(row['anchor_close']),
                              'band': (float(row['band90_lo']), float(row['band90_hi'])),
                              'ewma': None if row.get('ewma90_lo') is None else
                              (float(row['ewma90_lo']), float(row['ewma90_hi'])),
                              'y': float(row['realized_close']), 'traded': bool(row['target_bar_traded'])})
        self.rows.sort(key=lambda row: row['target'])
        closes = {}
        if payload.get('bars'):
            # Every traded bar: the price path the band itself was built from.
            for stamp, close in payload['bars']:
                closes[datetime.strptime(stamp, FMT)] = float(close)
        for row in self.rows:
            if row['traded']:
                closes.setdefault(row['target'], row['y'])
        self.stamps = sorted(closes)
        self.closes = [closes[stamp] for stamp in self.stamps]
        self.index = {stamp: i for i, stamp in enumerate(self.stamps)}
        self.within = [i > 0 and self.stamps[i] - self.stamps[i - 1] <= SESSION_GAP for i in range(len(self.stamps))]
        self._garch_states()
        self._riskmetrics_states()
        self._tod_states()

    def _garch_states(self):
        """(sum of squared returns, count, variance) before each bar's return is folded in."""
        c, self.garch_before = self.closes, [None] * len(self.closes)
        sum_sq, seen, var = 0.0, 0, None
        for j in range(1, len(c)):
            self.garch_before[j] = (sum_sq, seen, var)
            sum_sq, seen, var = garch_step(sum_sq, seen, var, c[j] / c[j - 1] - 1)

    def garch_sigma(self, i: int, anchor: float) -> float | None:
        if i < 2:
            return None
        sum_sq, seen, var = garch_step(*self.garch_before[i - 1], anchor / self.closes[i - 2] - 1)
        return math.sqrt(var) if seen >= GARCH_WARMUP else None

    def _riskmetrics_states(self):
        c = self.closes
        returns = [math.log(c[j] / c[j - 1]) for j in range(1, len(c))]
        self.riskmetrics_before, var = [None] * len(c), None
        for k, r in enumerate(returns):
            self.riskmetrics_before[k + 1] = var
            if k + 1 == RISKMETRICS_SEED:
                seed = returns[:RISKMETRICS_SEED]
                mean = statistics.fmean(seed)
                var = sum((x - mean) ** 2 for x in seed) / len(seed)
            elif var is not None:
                var = LAMBDA * var + (1 - LAMBDA) * r * r

    def riskmetrics_band(self, i: int, anchor: float):
        var = self.riskmetrics_before[i - 1] if i >= 2 else None
        if var is None:
            return None
        r = math.log(anchor / self.closes[i - 2])
        sigma = math.sqrt(LAMBDA * var + (1 - LAMBDA) * r * r)
        return anchor * math.exp(-Z * sigma), anchor * math.exp(Z * sigma)

    def _tod_states(self):
        c = self.closes
        clean = [c[j] / c[j - 1] - 1 for j in range(1, len(c)) if self.within[j]]
        s2 = statistics.pvariance(clean[:TOD_SEED]) if len(clean) >= 2 else None
        self.tod_before = [None] * len(c)
        for j in range(1, len(c)):
            self.tod_before[j] = s2
            if self.within[j] and s2 is not None:
                r = c[j] / c[j - 1] - 1
                s2 = LAMBDA * s2 + (1 - LAMBDA) * r * r

    def tod_base_sigma(self, i: int, anchor: float) -> float | None:
        s2 = self.tod_before[i - 1] if i >= 2 else None
        if s2 is None:
            return None
        if self.within[i - 1]:
            r = anchor / self.closes[i - 2] - 1
            s2 = LAMBDA * s2 + (1 - LAMBDA) * r * r
        return math.sqrt(s2)

    def session(self, i: int) -> str:
        if self.cls != 'stock':
            return 'all'
        if not self.within[i]:
            return 'first_after_gap'
        hour = ny(self.stamps[i]).hour
        return 'pre_market' if hour < 9 else 'open_bar' if hour == 9 else 'regular' if hour < 16 else 'after_hours'


def garch_step(sum_sq: float, seen: int, var: float | None, r: float):
    sum_sq, seen = sum_sq + r * r, seen + 1
    long_run = sum_sq / seen
    var = long_run if var is None else (1 - GARCH_ALPHA - GARCH_BETA) * long_run + GARCH_ALPHA * r * r + GARCH_BETA * var
    return sum_sq, seen, var


def hour_profiles(assets: list[Asset]) -> dict:
    """Per class and New York day: mean |within-session return| by New York hour from EARLIER days,
    divided by the mean of the hourly means."""
    moves = defaultdict(list)
    for asset in assets:
        for j in range(1, len(asset.closes)):
            if asset.within[j]:
                local = ny(asset.stamps[j])
                moves[asset.cls].append((local.date(), local.hour, abs(asset.closes[j] / asset.closes[j - 1] - 1)))
    profiles = {}
    class_size = defaultdict(set)
    for asset in assets:
        class_size[asset.cls].add(asset.name)
    for cls, rows in moves.items():
        # The pooled profile needs enough returns per hour; a small class (2 metals) gets
        # proportionally lower bars so it is graded at all, while 20+ asset classes keep the full ones.
        min_returns = min(PROFILE_MIN_RETURNS, 300 * len(class_size[cls]))
        min_per_hour = min(PROFILE_MIN_PER_HOUR, 10 * len(class_size[cls]))
        rows.sort()
        sums, counts, k, by_day = defaultdict(float), defaultdict(int), 0, {}
        for day in sorted({day for day, _hour, _move in rows}):
            if sum(counts.values()) >= min_returns:
                means = {h: sums[h] / counts[h] for h in counts if counts[h] >= min_per_hour}
                average = statistics.fmean(means.values())
                by_day[day] = {h: m / average for h, m in means.items()}
            while k < len(rows) and rows[k][0] == day:
                _day, hour, move = rows[k]
                sums[hour] += move
                counts[hour] += 1
                k += 1
        profiles[cls] = by_day
    return profiles


# ---- scoring and tests ------------------------------------------------------------------------------

def interval_score(lo: float, hi: float, y: float, anchor: float) -> float:
    miss = (lo - y) if y < lo else (y - hi) if y > hi else 0.0
    return ((hi - lo) + 2 / ALPHA * miss) / anchor * 100


def grade(assets: list[Asset], start: datetime | None, end: datetime | None):
    profiles = hour_profiles(assets)
    graded, skipped, ewma_check = defaultdict(list), defaultdict(int), []
    for asset in assets:
        for row in asset.rows:
            target = row['target']
            if not row['traded']:
                skipped['target bar did not trade'] += 1
                continue
            if (start and target < start) or (end and target + timedelta(hours=1) > end):
                continue
            i = asset.index[target]
            anchor = row['anchor']
            sigma_garch = asset.garch_sigma(i, anchor)
            base = asset.tod_base_sigma(i, anchor)
            local = ny(target)
            day_profile = (profiles.get(asset.cls) or {}).get(local.date())
            factor = day_profile.get(local.hour, 1.0) if day_profile is not None and base else None
            if row['ewma'] is None or sigma_garch is None or base is None or factor is None:
                skipped['baseline still warming up'] += 1
                continue
            bands = {'band': row['band'], 'ewma': row['ewma'],
                     'garch': (anchor * (1 - Z * sigma_garch), anchor * (1 + Z * sigma_garch)),
                     'tod_ewma': (anchor * (1 - Z * base * factor), anchor * (1 + Z * base * factor))}
            scored = {'asset': asset.name, 'class': asset.cls, 'target_time': target, 'session': asset.session(i)}
            for name, (lo, hi) in bands.items():
                scored[name] = interval_score(lo, hi, row['y'], anchor)
                scored[f'{name}_cov'] = lo <= row['y'] <= hi
                scored[f'{name}_width'] = (hi - lo) / anchor * 100
            graded[asset.name].append(scored)
            recomputed = asset.riskmetrics_band(i, anchor)
            if recomputed and i >= EWMA_CHECK_BURN_IN:
                ewma_check.append(max(abs(recomputed[0] - row['ewma'][0]), abs(recomputed[1] - row['ewma'][1])) / anchor * 100)
    return graded, dict(skipped), ewma_check


def paired(rows: list[dict], baseline: str) -> dict:
    """Paired test of band vs baseline scores; t and skill are positive when the band did better."""
    differences = [row['band'] - row[baseline] for row in rows]
    n = len(differences)
    days = len({row['target_time'].date() for row in rows})
    result = {'n': n, 'days': days, 'skill_pct': None, 'mean_difference': None, 't': None, 'p': None,
              'skill_se_pct': None}
    if not n:
        return result
    mean = statistics.fmean(differences)
    base_total = sum(row[baseline] for row in rows)
    result.update(mean_difference=mean, skill_pct=-100 * sum(differences) / base_total if base_total else None)
    if n < 30 or days < 7:
        return result
    centered = [x - mean for x in differences]
    gamma_zero = sum(x * x for x in centered) / n
    if gamma_zero <= 0:
        return result
    lags = min(n - 1, int(4 * (n / 100) ** (2 / 9)))
    long_run = gamma_zero + sum(2 * (1 - lag / (lags + 1)) * sum(centered[k] * centered[k - lag] for k in range(lag, n)) / n
                                for lag in range(1, lags + 1))
    se = math.sqrt(max(gamma_zero, long_run) / (n - 1))
    statistic = mean / se
    result.update(t=-statistic, p=math.erfc(abs(statistic) / math.sqrt(2)),
                  skill_se_pct=100 * se / (base_total / n) if base_total else None)
    return result


def bh_adjust(pvalues: list[float]) -> list[float]:
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    adjusted, running = [1.0] * m, 1.0
    for rank in range(m - 1, -1, -1):
        i = order[rank]
        running = min(running, pvalues[i] * m / (rank + 1))
        adjusted[i] = min(1.0, max(0.0, running))
    return adjusted


def by_correct(screens: list[dict]) -> None:
    """Benjamini-Yekutieli across a family of paired tests; sets p_adjusted and verdict in place."""
    harmonic = sum(1 / k for k in range(1, len(screens) + 1))
    adjusted = bh_adjust([min(1.0, (s['p'] if s['p'] is not None else 1.0) * harmonic) for s in screens])
    for screen, value in zip(screens, adjusted):
        screen['p_adjusted'] = value
        screen['verdict'] = (('better' if screen['mean_difference'] < 0 else 'worse')
                             if screen['p'] is not None and value <= FAMILY_ALPHA else 'undecided')


def pooled(rows: list[dict], baseline: str) -> dict:
    by_time = defaultdict(lambda: defaultdict(list))
    for row in rows:
        for key in ('band', baseline):
            by_time[row['target_time']][key].append(row[key])
    return paired([{'target_time': t, **{k: statistics.fmean(v) for k, v in d.items()}}
                   for t, d in sorted(by_time.items())], baseline)


def summarize(graded: dict) -> dict:
    classes = sorted({rows[0]['class'] for rows in graded.values() if rows},
                     key=lambda c: CLASS_ORDER.index(c) if c in CLASS_ORDER else 99)
    per_asset, summary = {}, {}
    for cls in classes:
        names = sorted(a for a, rows in graded.items() if rows and rows[0]['class'] == cls)
        family = []
        for name in names:
            per_asset[name] = {'class': cls, **{b: paired(graded[name], b) for b in BASELINES}}
            family += [per_asset[name][b] for b in BASELINES]
        by_correct(family)
        rows = [row for name in names for row in graded[name]]
        summary[cls] = {'assets': len(names), 'hours': len(rows), 'baselines': {}}
        for b in BASELINES:
            screens = [per_asset[name][b] for name in names if per_asset[name][b]['skill_pct'] is not None]
            sessions = {}
            for key, _label in SESSIONS:
                subset = rows if key == 'all' else [row for row in rows if row['session'] == key]
                if subset:
                    sessions[key] = {**pooled(subset, b), 'hours': len(subset)}
            summary[cls]['baselines'][b] = {
                'band_ahead_on': sum(s['skill_pct'] > 0 for s in screens),
                'significantly_better': sum(s['verdict'] == 'better' for s in screens),
                'significantly_worse': sum(s['verdict'] == 'worse' for s in screens),
                'median_skill_pct': statistics.median(s['skill_pct'] for s in screens) if screens else None,
                'coverage_pct': (100 * statistics.fmean(r['band_cov'] for r in rows), 100 * statistics.fmean(r[f'{b}_cov'] for r in rows)),
                'width_pct': (statistics.fmean(r['band_width'] for r in rows), statistics.fmean(r[f'{b}_width'] for r in rows)),
                'sessions': sessions,
            }
    return {'per_asset': per_asset, 'classes': summary}


# ---- outputs -----------------------------------------------------------------------------------------

def signed(value, digits=1):
    return '—' if value is None else f'{value:+.{digits}f}'.replace('-', '\u2212')


def write_png(path: Path, result: dict, meta: dict) -> None:
    per_asset, classes = result['per_asset'], result['classes']
    order = [name for cls in classes for name in sorted(
        (n for n, v in per_asset.items() if v['class'] == cls),
        key=lambda n: -(per_asset[n]['ewma']['skill_pct'] or 0))]
    title = "PriceRanger 90% hour-ahead band vs EWMA, GARCH(1,1) and a time-of-day EWMA"
    subtitle = (f"{meta['assets']} assets, {meta['hours']:,} graded hours, target bars "
                f"{meta['first']} to {meta['last']} UTC. Positive skill = PriceRanger's band had the lower interval "
                "score. \u25b2 / \u25bc = significantly better / worse after Benjamini\u2013Yekutieli correction (5%).")
    header, cells, notes = chart_summary(classes, meta)
    # Existing standalone installations can still render without changing their environment.
    if importlib.util.find_spec('resvg_py') is None and importlib.util.find_spec('matplotlib') is not None:
        return matplotlib_png(path, result, order, title, subtitle, header, cells, notes)

    from resvg_py import svg_to_bytes
    from xml.etree.ElementTree import Element, SubElement, tostring

    height = max(1540, 22 * len(order) + 440)
    svg = Element('svg', xmlns='http://www.w3.org/2000/svg', width='1980', height=str(height),
                  attrib={'font-family': 'DejaVu Sans, Arial, Liberation Sans, sans-serif'})

    def rect(x, y, w, h, color):
        SubElement(svg, 'rect', x=str(x), y=str(y), width=str(w), height=str(h), fill=color)

    def text(x, y, value, size=14, align='middle', bold=False):
        for i, line in enumerate(value.splitlines()):
            SubElement(svg, 'text', x=str(x), y=str(y + i * (size + 2)), fill='#17212b',
                       attrib={'font-size': str(size), 'text-anchor': align,
                               'font-weight': 'bold' if bold else 'normal'}).text = line

    rect(0, 0, 1980, height, 'white')
    text(40, 54, title, 31, 'start', True)
    text(40, 90, subtitle, 15, 'start')
    text(40, 148, 'Skill by asset (%)', 21, 'start', True)
    text(675, 148, 'Red: worse   /   Green: better', 14, 'end')
    for c, b in enumerate(BASELINES):
        text(225 + 180*c, 182, LABEL[b].replace(' (', '\n('), bold=True)
    row_height = min(42, (height - 440) / len(order))
    for i, name in enumerate(order):
        asset = per_asset[name]
        y = 218 + i * row_height
        if not i or asset['class'] != per_asset[order[i-1]]['class']:
            rect(24, y-2, 651, 2, '#17212b')
            text(12, y+16, asset['class'].upper(), 11, 'start', True)
        text(128, y+row_height/2+5, name, 13, 'end')
        for c, b in enumerate(BASELINES):
            s = asset[b]
            skill = s['skill_pct']
            if skill is None:
                continue
            fade = round(255 - min(abs(skill), 30) * 5)
            color = f'rgb({fade},255,{fade})' if skill > 0 else f'rgb(255,{fade},{fade})'
            mark = {'better': ' \u25b2', 'worse': ' \u25bc'}.get(s['verdict'], '')
            rect(135 + 180*c, y, 179, row_height-1, color)
            text(225 + 180*c, y+row_height/2+5, signed(skill, 0) + mark, bold=bool(mark))

    top = 148
    if 'stock' in classes:
        text(745, top, 'US stocks by session: pooled skill % (\u00b11.96 SE)', 21, 'start', True)
        stocks = classes['stock']['baselines']
        sessions = stocks[BASELINES[0]]['sessions']
        keys = [(k, label) for k, label in SESSIONS if k in sessions]
        group = 1128 / len(keys)
        bars = []
        for c, b in enumerate(BASELINES):
            rect(750 + c*310, 174, 18, 18, COLOR[b])
            text(776 + c*310, 188, LABEL[b], 15, 'start')
            for i, (key, label) in enumerate(keys):
                x = 810 + (i + 0.5)*group
                if c == 0:
                    text(x, 707, f"{label}\n({sessions[key]['hours']:,} h)")
                session = stocks[b]['sessions'][key]
                if session['skill_pct'] is not None:
                    bars.append((x + (c-1)*48, b, session['skill_pct'], 1.96 * (session['skill_se_pct'] or 0)))
        limit = max([1] + [abs(v) + e for _, _, v, e in bars])
        scale = 194 / limit
        for tick in range(-2, 3):
            y = 444 - 97*tick
            rect(810, y, 1128, 1, '#cad3dd' if tick else '#17212b')
            text(800, y+5, f'{limit*tick/2:.3g}', 13, 'end')
        for x, b, value, error in bars:
            y, e = 444 - value*scale, error*scale
            rect(x-21, min(y, 444), 42, abs(value*scale), COLOR[b])
            rect(x-1, y-e, 2, 2*e, '#17212b')
            for cap in (y-e, y+e):
                rect(x-6, cap, 12, 1, '#17212b')
            text(x, y-e-8 if value >= 0 else y+e+19, signed(value, 0), 13)
        top = 812

    text(745, top, 'Summary by asset class (90% target coverage)', 21, 'start', True)
    for i, row in enumerate([header] + cells):
        y = top + 24 + i*44
        rect(745, y, 1196, 43, '#dce7ef' if not i else '#f2f6f9' if i % 2 else 'white')
        for x, value in zip((802, 946, 1076, 1156, 1232, 1322, 1460, 1646, 1840), row):
            text(x, y + (16 if '\n' in value else 27), value, 13, bold=not i)
    for i, note in enumerate(notes):
        text(40, height-152+i*28, note, 13, 'start')
    path.write_bytes(svg_to_bytes(svg_string=tostring(svg, encoding='unicode')))


def matplotlib_png(path, result, order, title, subtitle, header, cells, notes):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.colors import TwoSlopeNorm

    per_asset, classes = result['per_asset'], result['classes']
    rows_n = len(order)
    height = max(14.0, 0.2 * rows_n + 6.5)
    fig = plt.figure(figsize=(18, height))
    grid = fig.add_gridspec(2, 2, width_ratios=[0.9, 1.55], height_ratios=[1.15, 0.85], left=0.06, right=0.985,
                            top=1 - 2.1 / height, bottom=1.6 / height, wspace=0.12, hspace=0.3)
    fig.text(0.06, 1 - 0.45 / height, title, fontsize=18, weight='bold', va='top')
    fig.text(0.06, 1 - 0.85 / height, subtitle, fontsize=10.5, color='#444', va='top')

    heat = fig.add_subplot(grid[:, 0])
    values = [[per_asset[n][b]['skill_pct'] if per_asset[n][b]['skill_pct'] is not None else float('nan')
               for b in BASELINES] for n in order]
    image = heat.imshow(values, aspect='auto', cmap='RdYlGn', norm=TwoSlopeNorm(vmin=-30, vcenter=0, vmax=30))
    for r, name in enumerate(order):
        for c, b in enumerate(BASELINES):
            screen = per_asset[name][b]
            if screen['skill_pct'] is None:
                continue
            mark = {'better': ' \u25b2', 'worse': ' \u25bc'}.get(screen['verdict'], '')
            heat.text(c, r, f"{signed(screen['skill_pct'], 0)}{mark}", ha='center', va='center', fontsize=7.2,
                      weight='bold' if mark else 'normal')
    heat.set_xticks(range(len(BASELINES)), [LABEL[b].replace(' (', '\n(') for b in BASELINES], fontsize=9)
    heat.xaxis.tick_top()
    heat.set_yticks(range(rows_n), order, fontsize=7.5)
    # Figure coordinates, because matplotlib 3.11 lifts axes titles over top tick labels and 3.10 does not.
    fig.text(0.06, 1 - 1.6 / height, 'Skill by asset (%)', fontsize=12, va='bottom')
    edge = 0
    for cls in classes:
        count = classes[cls]['assets']
        heat.axhline(edge - 0.5, color='black', lw=1.2)
        heat.text(2.62, edge + count / 2 - 0.5, cls.upper(), rotation=-90, va='center', ha='left', fontsize=9, weight='bold')
        edge += count
    fig.colorbar(image, ax=heat, fraction=0.035, pad=0.09, label='skill % (green = band better)')

    stock = classes.get('stock')
    bars = fig.add_subplot(grid[0, 1])
    if stock:
        keys = [k for k, _ in SESSIONS if k in stock['baselines'][BASELINES[0]]['sessions']]
        width = 0.26
        for k, b in enumerate(BASELINES):
            sessions = stock['baselines'][b]['sessions']
            xs = [i + (k - 1) * width for i in range(len(keys))]
            ys = [sessions[key]['skill_pct'] or 0 for key in keys]
            errors = [1.96 * (sessions[key]['skill_se_pct'] or 0) for key in keys]
            bars.bar(xs, ys, width, color=COLOR[b], label=LABEL[b], yerr=errors, capsize=3, error_kw={'lw': 0.8})
            for x, y, e in zip(xs, ys, errors):
                bars.text(x, y + (e + 0.6 if y >= 0 else -e - 0.6), signed(y, 0), ha='center',
                          va='bottom' if y >= 0 else 'top', fontsize=7.5)
        names = dict(SESSIONS)
        bars.set_xticks(range(len(keys)), [f"{names[key]}\n({stock['baselines'][BASELINES[0]]['sessions'][key]['hours']:,} h)"
                                           for key in keys], fontsize=8.5)
        bars.axhline(0, color='black', lw=0.8)
        bars.set_ylabel('pooled skill % (\u00b11.96 SE)')
        bars.legend(fontsize=9, loc='lower left')
        bars.set_title('US stocks by session: pooled skill across all stocks', fontsize=12, loc='left')
        bars.grid(axis='y', alpha=0.25)
    else:
        bars.axis('off')

    table_ax = fig.add_subplot(grid[1, 1])
    table_ax.axis('off')
    table = table_ax.table(cellText=cells, colLabels=header, loc='upper center', cellLoc='center',
                           colWidths=[0.09, 0.16, 0.08, 0.07, 0.07, 0.09, 0.14, 0.15, 0.15])
    table.auto_set_font_size(False)
    table.set_fontsize(8.8)
    table.scale(1, 1.75)
    for (r, _c), cell in table.get_celld().items():
        if r == 0:
            cell.set_text_props(weight='bold')
            cell.set_facecolor('#eef2f5')
    table_ax.set_title('Summary by asset class (90% target coverage)', fontsize=12, loc='left')
    for k, note in enumerate(notes):
        fig.text(0.06, (1.32 - 0.25 * k) / height, note, fontsize=8.6, color='#555')
    fig.savefig(path, dpi=110)
    plt.close(fig)


def chart_summary(classes, meta):
    header = ['Class', 'Baseline', 'Band\nahead on', 'Sig.\nbetter', 'Sig.\nworse', 'Median\nskill',
              'Pooled skill\n(t)', 'Coverage\nband / base', 'Width\nband / base']
    short = {'ewma': 'EWMA', 'garch': 'GARCH(1,1)', 'tod_ewma': 'Time-of-day EWMA'}
    cells = []
    for cls, block in classes.items():
        for b in BASELINES:
            s = block['baselines'][b]
            p = s['sessions']['all']
            cells.append([f"{cls} ({block['assets']})", short[b], f"{s['band_ahead_on']}/{block['assets']}",
                          str(s['significantly_better']), str(s['significantly_worse']), f"{signed(s['median_skill_pct'])}%",
                          f"{signed(p['skill_pct'])}% ({signed(p['t'])})",
                          f"{s['coverage_pct'][0]:.1f}% / {s['coverage_pct'][1]:.1f}%",
                          f"{s['width_pct'][0]:.2f}% / {s['width_pct'][1]:.2f}%"])
    agreement = meta['ewma_check_median_pct']
    notes = [
        "Every baseline is centred on the anchor price the band was published on, and its last update uses that anchor. "
        "Interval (Winkler) score at alpha 0.10, % of anchor; lower is better.",
        "EWMA = the RiskMetrics band published with each receipt (lambda 0.94); recomputed here from the closes, its edges "
        f"differ by a median {'n/a' if agreement is None else f'{agreement:.4f}'}% of price (after a "
        f"{EWMA_CHECK_BURN_IN}-bar burn-in). GARCH(1,1): alpha 0.10, beta 0.85, variance-targeted.",
        "Time-of-day EWMA: lambda 0.94 EWMA of within-session returns x mean |return| for the New York hour, pooled across "
        "the class from earlier days only. Paired tests: SE = max(i.i.d., Newey-West); Benjamini-Yekutieli within each class.",
        "Stock sessions use the New York hour the target bar starts in. 'After a no-trade gap': the previous traded bar is "
        "more than 90 minutes earlier (thin extended hours, overnight, weekends).",
        f"Generated {meta['generated']} from {meta['source']}. Receipts contain licensed prices: evaluation only, not for redistribution.",
    ]
    return header, cells, notes


def write_csv(path: Path, result: dict) -> None:
    with path.open('w', newline='') as fh:
        writer = csv.writer(fh)
        writer.writerow(['asset', 'class', 'baseline', 'hours', 'days', 'skill_pct', 't', 'p', 'p_adjusted', 'verdict'])
        for name, block in sorted(result['per_asset'].items()):
            for b in BASELINES:
                s = block[b]
                writer.writerow([name, block['class'], b, s['n'], s['days'],
                                 None if s['skill_pct'] is None else round(s['skill_pct'], 3),
                                 None if s['t'] is None else round(s['t'], 3), s['p'], s.get('p_adjusted'), s.get('verdict')])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--email', default=os.environ.get('PRICERANGER_EMAIL'))
    parser.add_argument('--api', default=API_URL)
    parser.add_argument('--assets', help='comma-separated symbols (default: every asset). The time-of-day profile '
                                         'pools the assets you select, so a subset grades slightly differently.')
    parser.add_argument('--start', help='first target bar date to grade, YYYY-MM-DD (UTC)')
    parser.add_argument('--end', help='grade only target bars that closed by this date, YYYY-MM-DD (UTC)')
    parser.add_argument('--save-dir', type=Path, help='keep the downloaded receipts here')
    parser.add_argument('--from-dir', type=Path, help='grade previously saved receipts instead of downloading')
    parser.add_argument('--out', type=Path, default=Path('priceranger_band_check.png'))
    args = parser.parse_args(argv)

    wanted = {s.strip().upper() for s in args.assets.split(',')} if args.assets else None
    if args.from_dir:
        payloads, source = load_dir(args.from_dir, wanted), str(args.from_dir)
    else:
        token = next((os.environ[name].strip() for name in TOKEN_VARIABLES if os.environ.get(name, '').strip()), None)
        api = Api(args.api, token)
        if not token:
            if not args.email:
                raise SystemExit('Set PRICERANGER_API_TOKEN to the personal token from Settings, or give --email.')
            api.login(args.email, os.environ.get('PRICERANGER_PASSWORD') or getpass.getpass('PriceRanger password: '))
        payloads, source = download(api, wanted, args.save_dir), f'{args.api}/api/band-receipts'
    if not payloads:
        raise SystemExit('No band receipts to grade.')

    start = datetime.strptime(args.start, '%Y-%m-%d') if args.start else None
    end = datetime.strptime(args.end, '%Y-%m-%d') if args.end else None
    run(payloads, source, args.out, start, end)
    return 0


def run(payloads: list[dict], source: str, out: Path, start: datetime | None = None,
        end: datetime | None = None) -> dict:
    """Grade the receipts, write the PNG with its CSV and JSON beside it, and return the JSON document."""
    assets = [Asset(payload) for payload in payloads]
    graded, skipped, ewma_check = grade(assets, start, end)
    graded = {name: rows for name, rows in graded.items() if rows}
    if not graded:
        raise SystemExit('Nothing left to grade in that window.')
    result = summarize(graded)
    times = [row['target_time'] for rows in graded.values() for row in rows]
    meta = {'assets': len(graded), 'hours': len(times), 'first': min(times).strftime('%Y-%m-%d'),
            'last': max(times).strftime('%Y-%m-%d'), 'skipped': skipped, 'source': source,
            'generated': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
            'ewma_check_median_pct': statistics.median(ewma_check) if ewma_check else None,
            'ewma_check_rows': len(ewma_check)}
    write_png(out, result, meta)
    write_csv(out.with_suffix('.csv'), result)
    document = {'meta': meta, **result}
    out.with_suffix('.json').write_text(json.dumps(document, indent=1, default=str))
    for cls, block in result['classes'].items():
        say(f"{cls}: {block['assets']} assets, {block['hours']:,} hours")
        for b in BASELINES:
            s, p = block['baselines'][b], block['baselines'][b]['sessions']['all']
            say(f"  vs {LABEL[b]:<20} band ahead on {s['band_ahead_on']}/{block['assets']}, "
                f"significantly better {s['significantly_better']}, worse {s['significantly_worse']}, "
                f"median {signed(s['median_skill_pct'])}%, pooled {signed(p['skill_pct'])}% (t {signed(p['t'])})")
    say(f"wrote {out}, {out.with_suffix('.csv')}, {out.with_suffix('.json')}")
    return document


def say(text: str) -> None:
    """Print plain ASCII: piped output on a Windows code page cannot encode the PNG's minus signs."""
    print(text.replace('\u2212', '-').replace('\u2014', 'n/a').encode('ascii', 'replace').decode())


if __name__ == '__main__':
    sys.exit(main())
