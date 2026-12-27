"""Read-only Alpaca activity reconciliation. Never rewrite a fill when its fees arrive later."""
from __future__ import annotations

import json
import math
import tempfile
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import starter_forward_timer as timer

FILE = 'alpaca-activities.json'
FIELDS = ('activity_type', 'order_id', 'transaction_time', 'created_at', 'date', 'symbol', 'side',
          'qty', 'price', 'net_amount', 'currency', 'status', 'activity_sub_type')


def read(directory):
    path = directory / FILE
    if not path.exists():
        return None, {}
    data = timer.verify_sealed(path)
    if (data.get('bot') != directory.name or data.get('account') not in ('paper', 'live')
            or not isinstance(data.get('rows'), dict)):
        raise ValueError('Activity report does not match this bot')
    return data['account'], data['rows']


def merge(directory, account, activities):
    previous, rows = read(directory)
    if previous and previous != account:
        raise ValueError('Cannot mix paper and live activities')
    before = len(rows)
    for raw in activities:
        key = raw.get('id')
        if not isinstance(key, str) or not key or raw.get('activity_type') not in ('CFEE', 'FEE', 'FILL'):
            raise ValueError('Invalid broker activity')
        # Descriptions may contain the account number. Only retain accounting fields.
        row = {k: raw[k] for k in FIELDS if raw.get(k) is not None}
        if rows.setdefault(key, row) != row:
            raise ValueError('Conflicting broker activity with the same ID')
    if len(rows) != before:
        data = timer.seal({'account': account, 'bot': directory.name, 'rows': rows})
        with tempfile.NamedTemporaryFile('w', dir=directory, delete=False) as f:
            tmp = Path(f.name)
            try:
                json.dump(data, f, allow_nan=False)
                f.close()
                tmp.replace(directory / FILE)
            finally:
                tmp.unlink(missing_ok=True)
    return len(rows) - before


def _day(row):
    # CFEE.date can be Monday for a weekend execution. Equity FEE.date is the trading date.
    stamp = row.get('transaction_time') or row.get('created_at') or row['date']
    return date.fromisoformat(stamp[:10])


def _positive(value):
    n = float(value)
    if not math.isfinite(n) or n <= 0:
        raise ValueError('Invalid activity amount')
    return n


def _cash_charges(fills, fees):
    """Match anonymous USD sale charges only when the day balances and the allocation is unambiguous."""
    if len(fees) != len(fills):
        return {}
    if any(f.get('order_id') for f in fees):
        if Counter(f.get('order_id') for f in fees) != Counter(f['order_id'] for f in fills):
            return {}
        charges = defaultdict(float)
        for fee in fees:
            charges[fee['order_id']] += _positive(-float(fee['net_amount']))
        return dict(charges)
    remaining = Counter(_positive(-float(f['net_amount'])) for f in fees)
    # Published maker/taker tiers only disambiguate posted cents; never synthesize a charge.
    rates = (0, 2, 5, 8, 10, 12, 13, 15, 18, 20, 22, 25)
    charges = defaultdict(float)
    pending = list(fills)
    while pending:
        # Once only one order remains, the split among its partial fills is immaterial.
        if len({f['order_id'] for f in pending}) == 1:
            charges[pending[0]['order_id']] += sum(remaining.elements())
            break
        unresolved = []
        for fill in pending:
            notional = _positive(fill['qty']) * _positive(fill['price'])
            options = [amount for amount, count in remaining.items() if count
                       and any(-1e-9 <= amount - notional * rate / 10000 < .01 for rate in rates)]
            if not options:
                return {}
            if len(options) > 1:
                unresolved.append(fill)
                continue
            amount = options[0]
            charges[fill['order_id']] += amount
            remaining[amount] -= 1
        if len(unresolved) == len(pending):
            return {}
        pending = unresolved
    return dict(charges)


def by_order(events, rows, account):
    """Return {order_id: (USD charges, coin withheld)} only for complete, matching executions."""
    orders = {e['order_id']: e for e in events if e['type'] == 'order' and e['account'] == account
              and e['venue'] == 'alpaca'}
    fills, charges = defaultdict(list), defaultdict(list)
    activity = defaultdict(list)
    for row in rows.values():
        kind = row['activity_type']
        symbol = row.get('symbol', '')
        if kind == 'FILL':
            if '/' not in symbol:
                group = ('equity', _day(row))
            elif not symbol.endswith('/USD'):
                continue
            elif row['side'] == 'buy':
                group = ('coin', _day(row), symbol.replace('/', ''), int(Decimal(str(row['price'])) * 100))
            else:
                group = ('cash', _day(row))
            fills[group].append(row)
            activity[row['order_id']].append(row)
        elif row.get('status') == 'executed' and row.get('currency', 'USD') == 'USD':
            if kind == 'FEE':
                group = ('equity', date.fromisoformat(row['date']))
            elif symbol and row.get('qty') is not None:
                group = ('coin', _day(row), symbol.replace('/', ''), int(Decimal(str(row['price'])) * 100))
            else:
                group = ('cash', _day(row))
            charges[group].append(row)

    result, incomplete = {}, set()
    for group, batch in fills.items():
        ids = {v['order_id'] for v in batch}
        fees = charges[group]
        if not ids <= orders.keys() or not fees or any('order_id' in f and f['order_id'] not in ids for f in fees):
            incomplete.update(ids)
            continue
        cash, coin = {}, {}
        if group[0] == 'coin' and len(ids) == 1 and len(batch) == len(fees):
            coin[batch[0]['order_id']] = sum(_positive(-float(f['qty'])) for f in fees)
        elif group[0] == 'cash':
            cash = _cash_charges(batch, fees)
        elif group[0] == 'equity':
            # Regulatory charges are account-day totals, not per-order commissions.
            sells = {v['order_id'] for v in batch if v['side'] == 'sell'}
            if (len({orders[k]['trade_id'] for k in ids}) == 1 and len(sells) == 1
                    and sorted(f.get('activity_sub_type', '') for f in fees) == ['CAT', 'REG']):
                cash = dict.fromkeys(ids, 0.)
                cash[sells.pop()] = sum(_positive(-float(f['net_amount'])) for f in fees)
        for k in ids:
            if k not in cash and k not in coin:
                incomplete.add(k)
                continue
            usd, qty = result.get(k, (0., 0.))
            result[k] = usd + cash.get(k, 0.), qty + coin.get(k, 0.)

    confirmed = {}
    for k in result.keys() - incomplete:
        order = orders[k]
        parts = activity[k]
        if any(p['side'] != order['side'] or p['symbol'].split('/')[0] != order['asset'] for p in parts):
            continue
        qty = sum(_positive(p['qty']) for p in parts)
        value = sum(float(p['qty']) * _positive(p['price']) for p in parts)
        confirmed[k] = (qty, value, *result[k])
    return confirmed
