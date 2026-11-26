"""FOCUS-style billing ingestion and tenant-scoped cost analytics.

Rows are normalized into a provider-independent :class:`CostRecord` and kept
in a small in-memory store.  Input comes from a local JSON/JSONL file or from
explicit records; this module never performs cloud or network calls.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

COST_FILE_ENV = 'PEACLOUD_COST_FILE'

_MISSING = object()
_EPSILON = 1e-9

_FIELDS = {
    'date': ('BillingDate', 'UsageDate', 'date', 'billing_date', 'usage_date'),
    'tenant': ('Tenant', 'tenant'),
    'provider': ('Provider', 'provider'),
    'service': ('ServiceName', 'Service', 'service', 'service_name'),
    'resource_id': ('ResourceId', 'resource_id', 'id'),
    'resource_name': ('ResourceName', 'resource_name', 'name'),
    'team': ('Team', 'team'),
    'environment': ('Environment', 'environment'),
    'tags': ('Tags', 'tags'),
    'currency': ('Currency', 'currency'),
    'billed_cost': ('BilledCost', 'PreTaxCost', 'Cost', 'billed_cost', 'pre_tax_cost', 'cost'),
    'effective_cost': ('EffectiveCost', 'effective_cost'),
    'usage_quantity': ('UsageQuantity', 'usage_quantity'),
    'usage_unit': ('UsageUnit', 'usage_unit'),
    'category': ('Category', 'category'),
    'source': ('Source', 'source'),
}


class CostError(Exception):
    """Billing input could not be read or normalized."""


@dataclass
class CostRecord:
    """One normalized FOCUS billing row."""

    date: str = ''
    tenant: str = 'unknown'
    provider: str = 'unknown'
    service: str = 'unknown'
    resource_id: str = 'unknown'
    resource_name: str = ''
    team: str = 'unknown'
    environment: str = 'unknown'
    tags: dict = field(default_factory=dict)
    currency: str = 'USD'
    billed_cost: float = 0.0
    effective_cost: float = 0.0
    usage_quantity: float = 0.0
    usage_unit: str = 'unit'
    category: str = 'compute'
    source: str = 'focus'

    def to_dict(self) -> dict:
        """Return a JSON-safe copy (callers cannot mutate the stored tags)."""
        return {
            'date': self.date,
            'tenant': self.tenant,
            'provider': self.provider,
            'service': self.service,
            'resource_id': self.resource_id,
            'resource_name': self.resource_name,
            'team': self.team,
            'environment': self.environment,
            'tags': dict(self.tags or {}),
            'currency': self.currency,
            'billed_cost': self.billed_cost,
            'effective_cost': self.effective_cost,
            'usage_quantity': self.usage_quantity,
            'usage_unit': self.usage_unit,
            'category': self.category,
            'source': self.source,
        }


def _field(row: dict, names: Iterable[str]) -> Any:
    """Read the first non-null alias, also tolerating case/underscore changes."""
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    folded = {}
    for key, value in row.items():
        folded[_fold(str(key))] = value
    for name in names:
        value = folded.get(_fold(name), _MISSING)
        if value is not _MISSING and value is not None:
            return value
    return _MISSING


def _fold(name: str) -> str:
    return re.sub(r'[^a-z0-9]', '', name.lower())


def _text(value: Any, default: str = 'unknown') -> str:
    if value is _MISSING or value is None:
        return default
    text = str(value).strip()
    return text or default


def _float(value: Any, field_name: str, default: float = 0.0) -> float:
    if value is _MISSING or value is None or value == '':
        return default
    try:
        if isinstance(value, str):
            number = float(value.strip().replace(',', '').replace('$', ''))
        else:
            number = float(value)
    except (TypeError, ValueError):
        raise CostError(f'invalid {field_name}: {value!r}') from None
    if not math.isfinite(number):
        raise CostError(f'invalid {field_name}: {value!r}')
    return number


def _parse_tags(value: Any) -> dict:
    """Accept a mapping, a JSON object string, or ``a=1, b=2`` text."""
    if value is _MISSING or value is None:
        return {}
    if isinstance(value, dict):
        return {str(key): str(val) for key, val in value.items()}

    text = str(value).strip()
    if not text:
        return {}
    if text.startswith('{') or text.startswith('['):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return {str(key): str(val) for key, val in parsed.items()}

    tags = {}
    for part in text.split(','):
        if '=' not in part:
            continue
        key, _, val = part.partition('=')
        key = key.strip()
        if key:
            tags[key] = val.strip().strip('"\'')
    return tags


def _tag_value(tags: dict, *names: str) -> str:
    normalized = {
        _fold(str(key).split(':')[-1]): value for key, value in (tags or {}).items()
    }
    for name in names:
        value = normalized.get(_fold(name))
        if value not in (None, ''):
            return str(value)
    return ''


def normalize_focus_row(row: dict) -> CostRecord:
    """Turn one FOCUS row (or one of its common aliases) into a CostRecord."""
    if not isinstance(row, dict):
        raise CostError('row must be a mapping')

    tags = _parse_tags(_field(row, _FIELDS['tags']))
    billed = _float(_field(row, _FIELDS['billed_cost']), 'billed_cost')
    effective_raw = _field(row, _FIELDS['effective_cost'])
    effective = billed if effective_raw is _MISSING else _float(effective_raw, 'effective_cost')
    name = _text(_field(row, _FIELDS['resource_name']), '')

    return CostRecord(
        date=_text(_field(row, _FIELDS['date']), ''),
        tenant=_text(_field(row, _FIELDS['tenant'])),
        provider=_text(_field(row, _FIELDS['provider'])),
        service=_text(_field(row, _FIELDS['service'])),
        resource_id=_text(_field(row, _FIELDS['resource_id']), name or 'unknown'),
        resource_name=name,
        team=_text(_field(row, _FIELDS['team'])),
        environment=_text(_field(row, _FIELDS['environment'])),
        tags=tags,
        currency=_text(_field(row, _FIELDS['currency']), 'USD'),
        billed_cost=billed,
        effective_cost=effective,
        usage_quantity=_float(_field(row, _FIELDS['usage_quantity']), 'usage_quantity'),
        usage_unit=_text(_field(row, _FIELDS['usage_unit']), 'unit'),
        category=_text(_field(row, _FIELDS['category']), 'compute'),
        source=_text(_field(row, _FIELDS['source']), 'focus'),
    )


_store: dict[str, list[CostRecord]] = {}


def record_costs(records: Iterable[Any]) -> list[CostRecord]:
    """Store records under their own tenant and return the stored copies."""
    if isinstance(records, (CostRecord, dict)):
        records = [records]
    stored = []
    for item in records or []:
        if isinstance(item, CostRecord):
            record = item
        elif isinstance(item, dict):
            record = normalize_focus_row(item)
        else:
            raise CostError('record must be a CostRecord or mapping')
        _store.setdefault(record.tenant, []).append(record)
        stored.append(record)
    return stored


def costs_for(tenant: str) -> list[CostRecord]:
    """Return a shallow copy of the records belonging to ``tenant``."""
    return list(_store.get(tenant, [])) if tenant is not None else []


def clear(tenant: Optional[str] = None) -> None:
    """Drop one tenant's records, or every record when no tenant is given."""
    if tenant is None:
        _store.clear()
    else:
        _store.pop(tenant, None)


def _parse_rows(text: str) -> list[dict]:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
    except ValueError:
        rows = []
        for number, line in enumerate(stripped.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                raise CostError(f'invalid JSONL on line {number}') from None
            if not isinstance(row, dict):
                raise CostError(f'line {number} must be a JSON object')
            rows.append(row)
        return rows

    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        for number, row in enumerate(parsed, 1):
            if not isinstance(row, dict):
                raise CostError(f'row {number} must be a JSON object')
        return parsed
    raise CostError('cost file must contain a JSON array or JSONL rows')


def load_costs(path: Optional[str] = None) -> list[CostRecord]:
    """Load a JSON array or JSONL file (default: ``PEACLOUD_COST_FILE``)."""
    source = path or os.getenv(COST_FILE_ENV, '')
    if not source:
        raise CostError('cost file path is required')
    try:
        with open(source, 'r', encoding='utf-8') as handle:
            text = handle.read()
    except OSError as exc:
        raise CostError(f'cannot read cost file: {source}') from exc

    records = [normalize_focus_row(row) for row in _parse_rows(text)]
    record_costs(records)
    return records


_DEMO_DATES = tuple(f'2026-01-{day:02d}' for day in range(1, 8))
_DEMO_RATES = {
    'virtual machine': 100.0,
    'vm': 100.0,
    'database': 80.0,
    'db': 80.0,
    'object storage': 10.0,
    'storage': 10.0,
    'pod': 12.0,
}
_DEMO_DEFAULT_RATE = 5.0


def _demo_rate(resource_type: str) -> tuple[float, str]:
    key = re.sub(r'[\s_-]+', ' ', resource_type.strip().lower())
    key = key.replace('virtualmachine', 'virtual machine')
    if key in ('database', 'db'):
        category = 'database'
    elif 'storage' in key:
        category = 'storage'
    else:
        category = 'compute'
    return _DEMO_RATES.get(key, _DEMO_DEFAULT_RATE), category


def _variation(date: str, resource_id: str) -> float:
    """Stable 0.9-1.1 multiplier derived from the date and resource id."""
    digest = hashlib.sha256(f'{date}|{resource_id}'.encode('utf-8')).digest()
    fraction = int.from_bytes(digest[:8], 'big') / float(2**64 - 1)
    return 0.9 + 0.2 * fraction


def demo_costs(tenant: str, resources: list[dict]) -> list[CostRecord]:
    """Build seven deterministic daily rows per resource; do not store them."""
    records = []
    for resource in resources or []:
        if not isinstance(resource, dict):
            continue
        name = _text(_field(resource, _FIELDS['resource_name']), '')
        resource_id = _text(_field(resource, _FIELDS['resource_id']), name or 'unknown')
        tags = _parse_tags(_field(resource, _FIELDS['tags']))
        resource_type = _text(_field(resource, ('type', 'service', 'category')), '')
        rate, category = _demo_rate(resource_type)
        team = _tag_value(tags, 'team') or 'unknown'
        environment = _tag_value(tags, 'environment', 'env') or 'unknown'
        provider = _text(_field(resource, _FIELDS['provider']))
        service = resource_type or 'compute'

        for date in _DEMO_DATES:
            daily = round(rate / 30.0 * _variation(date, resource_id), 2)
            records.append(CostRecord(
                date=date,
                tenant=tenant,
                provider=provider,
                service=service,
                resource_id=resource_id,
                resource_name=name or resource_id,
                team=team,
                environment=environment,
                tags=dict(tags),
                currency='USD',
                billed_cost=daily,
                effective_cost=daily,
                usage_quantity=1.0,
                usage_unit='day',
                category=category,
                source='demo',
            ))
    return records


def _group_by_arg(group_by: Any) -> tuple[str, ...]:
    if isinstance(group_by, str):
        return (group_by,)
    return tuple(str(dim) for dim in (group_by or ()))


def _add(total: dict, key: str, amount: float) -> None:
    total[key] = total.get(key, 0.0) + amount


def summarize(
    tenant: str,
    group_by: Iterable[str] = ('provider', 'service', 'resource_id', 'team', 'environment'),
) -> dict:
    """Return totals, breakdowns, top resources and unit costs for a tenant."""
    records = costs_for(tenant)
    dimensions = _group_by_arg(group_by)
    period_days = len({record.date for record in records if record.date})
    total_billed = sum(record.billed_cost for record in records)
    total_effective = sum(record.effective_cost for record in records)
    daily_average = total_effective / period_days if period_days else 0.0

    breakdown = {}
    for dimension in dimensions:
        totals: dict[str, float] = {}
        for record in records:
            _add(totals, _text(getattr(record, dimension, None)), record.effective_cost)
        breakdown[dimension] = {key: round(value, 2) for key, value in totals.items()}

    by_resource: dict[str, dict] = {}
    for record in records:
        key = record.resource_id or record.resource_name or 'unknown'
        entry = by_resource.setdefault(key, {
            'resource_id': key,
            'resource_name': record.resource_name,
            'billed_cost': 0.0,
            'effective_cost': 0.0,
        })
        entry['billed_cost'] += record.billed_cost
        entry['effective_cost'] += record.effective_cost
        if not entry['resource_name'] and record.resource_name:
            entry['resource_name'] = record.resource_name

    top_resources = []
    for entry in by_resource.values():
        cost = round(entry['effective_cost'], 2)
        top_resources.append({
            'resource_id': entry['resource_id'],
            'resource_name': entry['resource_name'],
            'billed_cost': round(entry['billed_cost'], 2),
            'effective_cost': cost,
            'cost': cost,
        })
    top_resources.sort(key=lambda item: (-item['effective_cost'], item['resource_id']))

    by_unit: dict[str, dict] = {}
    for record in records:
        unit = record.usage_unit or 'unit'
        entry = by_unit.setdefault(unit, {'cost': 0.0, 'quantity': 0.0})
        entry['cost'] += record.effective_cost
        entry['quantity'] += record.usage_quantity
    unit_costs = [
        {
            'usage_unit': unit,
            'effective_cost': round(entry['cost'], 2),
            'usage_quantity': round(entry['quantity'], 4),
            'cost_per_unit': round(entry['cost'] / entry['quantity'], 4)
            if entry['quantity'] else 0.0,
        }
        for unit, entry in sorted(by_unit.items())
    ]

    return {
        'currency': records[0].currency if records else 'USD',
        'period_days': period_days,
        'total_billed': round(total_billed, 2),
        'total_effective': round(total_effective, 2),
        'daily_average': round(daily_average, 2),
        'run_rate_monthly': round(daily_average * 30.0, 2),
        'breakdown': breakdown,
        'top_resources': top_resources,
        'unit_costs': unit_costs,
    }


def _threshold(threshold_pct: float) -> float:
    try:
        value = float(threshold_pct)
    except (TypeError, ValueError):
        raise CostError('threshold_pct must be numeric') from None
    return abs(value)


def detect_anomalies(tenant: str, threshold_pct: float = 30.0) -> list[dict]:
    """Flag resource-day costs that move sharply from the earlier mean."""
    limit = _threshold(threshold_pct)
    by_resource: dict[str, dict[str, float]] = {}
    for record in costs_for(tenant):
        resource_id = record.resource_id or record.resource_name or 'unknown'
        by_date = by_resource.setdefault(resource_id, {})
        _add(by_date, record.date, record.effective_cost)

    anomalies = []
    for resource_id, by_date in by_resource.items():
        history = []
        for date in sorted(by_date):
            actual = by_date[date]
            if history:
                expected = sum(history) / len(history)
                delta_pct = (actual - expected) / max(abs(expected), _EPSILON) * 100.0
                if abs(delta_pct) >= limit:
                    severity = 'high' if abs(delta_pct) >= 2 * limit else 'medium'
                    anomalies.append({
                        'id': f'anomaly-{resource_id}-{date}',
                        'tenant': tenant,
                        'resource_id': resource_id,
                        'date': date,
                        'actual': round(actual, 2),
                        'expected': round(expected, 2),
                        'delta_pct': round(delta_pct, 2),
                        'severity': severity,
                        'message': (
                            f'{resource_id} cost on {date} was {delta_pct:+.1f}% '
                            f'vs expected {expected:.2f}'
                        ),
                    })
            history.append(actual)

    anomalies.sort(key=lambda item: (item['date'], item['resource_id']))
    return anomalies


def allocation(tenant: str) -> dict:
    """Effective cost grouped by tenant, team, environment, owner and resource."""
    result: dict[str, dict[str, float]] = {
        'tenant': {},
        'team': {},
        'environment': {},
        'tag:owner': {},
        'resource_id': {},
    }
    for record in costs_for(tenant):
        values = {
            'tenant': record.tenant or 'unknown',
            'team': record.team or 'unknown',
            'environment': record.environment or 'unknown',
            'tag:owner': _tag_value(record.tags, 'owner') or 'unknown',
            'resource_id': record.resource_id or record.resource_name or 'unknown',
        }
        for dimension, key in values.items():
            _add(result[dimension], key, record.effective_cost)
    return {
        dimension: {key: round(value, 2) for key, value in totals.items()}
        for dimension, totals in result.items()
    }
