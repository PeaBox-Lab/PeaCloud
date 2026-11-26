"""Deterministic, offline rightsizing recommendations.

Rules inspect normalized resource dicts (the shape produced by
``Resource.to_dict()``) and produce :class:`Recommendation` objects with a
proposed, *never executed* action.  Nothing here contacts a cloud API or
modifies the supplied resources.

The module keeps a process-local :class:`RecommendationStore` so callers can
fetch the latest scan per tenant without re-running the rules.
"""

from __future__ import annotations

import copy
import logging
import math
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Illustrative monthly USD prices for local tooling only.  ``default`` is the
# fallback used by callers that need a price for an otherwise unrated type.
RATE_CARD = {
    'virtual machine': 100.0,
    'vm': 100.0,
    'database': 80.0,
    'db': 80.0,
    'object storage': 10.0,
    'storage': 10.0,
    'pod': 12.0,
    'namespace': 0.0,
    'default': 5.0,
}

MAX_RECOMMENDATIONS_PER_TENANT = 5000

_VM_TOKEN = re.compile(r'\bvm\b')
_DB_TOKEN = re.compile(r'\bdb\b')
_POD_TOKEN = re.compile(r'\bpod\b')


@dataclass
class Recommendation:
    """One rightsizing suggestion derived from a single resource."""

    id: str
    tenant: str
    resource_id: str
    resource_name: str
    provider: str
    rule: str
    severity: str
    current_monthly_usd: float
    projected_monthly_usd: float
    savings_usd: float
    message: str
    proposed_action: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy suitable for API responses."""

        return {
            'id': self.id,
            'tenant': self.tenant,
            'resource_id': self.resource_id,
            'resource_name': self.resource_name,
            'provider': self.provider,
            'rule': self.rule,
            'severity': self.severity,
            'current_monthly_usd': self.current_monthly_usd,
            'projected_monthly_usd': self.projected_monthly_usd,
            'savings_usd': self.savings_usd,
            'message': self.message,
            'proposed_action': copy.deepcopy(self.proposed_action),
            'evidence': copy.deepcopy(self.evidence),
            'created_at': self.created_at,
        }


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _as_number(value: Any) -> Optional[float]:
    """Coerce to a finite float; missing/invalid values become ``None``."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _money(value: Any) -> float:
    return round(float(value), 2)


def _type_key(value: Any) -> str:
    return ' '.join(str(value or '').strip().lower().split())


def _is_vm(key: str) -> bool:
    return 'virtual machine' in key or bool(_VM_TOKEN.search(key))


def _is_object_storage(key: str) -> bool:
    return 'object storage' in key or 'objectstorage' in key


def _is_known_type(key: str) -> bool:
    """True for a type the rate card or the built-in rules understand."""

    return (
        (key in RATE_CARD and key != 'default')
        or _is_vm(key)
        or 'database' in key
        or bool(_DB_TOKEN.search(key))
        or 'storage' in key
        or 'disk' in key
        or bool(_POD_TOKEN.search(key))
        or 'namespace' in key
    )


def _rate(resource_type: Any) -> Optional[float]:
    """Monthly USD for a normalized type, or ``None`` when unusable."""

    key = _type_key(resource_type)
    if not key:
        return None
    if key in RATE_CARD:
        return _as_number(RATE_CARD[key])
    if _is_vm(key):
        return _as_number(RATE_CARD['virtual machine'])
    if 'database' in key or _DB_TOKEN.search(key):
        return _as_number(RATE_CARD['database'])
    if _is_object_storage(key):
        return _as_number(RATE_CARD['object storage'])
    if 'disk' in key or 'storage' in key:
        return _as_number(RATE_CARD['storage'])
    if _POD_TOKEN.search(key):
        return _as_number(RATE_CARD['pod'])
    if 'namespace' in key:
        return _as_number(RATE_CARD['namespace'])
    return _as_number(RATE_CARD['default'])


def _is_false(value: Any) -> bool:
    """Interpret an ``attached`` flag without coercing missing values."""

    if value is None:
        return False
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return value.strip().lower() in {'false', '0', 'no', 'none', ''}
    return False


def _resource_id(resource: dict) -> str:
    value = resource.get('id')
    if value is None:
        value = resource.get('name')
    return str(value) if value is not None else 'unknown'


def _action(name: str) -> dict:
    """A proposed action; execution (and approval) happens elsewhere."""

    return {'action': name, 'requires_approval': True}


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def _recommendations_for(
    resource: dict, tenant: str, resource_id: str, rate: float
) -> list[Recommendation]:
    """Produce every recommendation triggered by one known, priced resource."""

    type_key = _type_key(resource.get('type'))
    extra = _as_dict(resource.get('extra'))
    metrics = _as_dict(extra.get('metrics'))
    cpu = _as_number(metrics.get('cpu_avg_pct'))
    requests = _as_number(metrics.get('requests_24h'))
    last_used = _as_number(extra.get('last_used_days'))
    name = str(resource.get('name') or resource_id)
    state = str(resource.get('state') or '').strip().lower()

    results: list[Recommendation] = []

    def add(rule: str, severity: str, projected: float, message: str,
            action: str, reason: str) -> None:
        current = _money(rate)
        target = _money(projected)
        results.append(Recommendation(
            id=f'{tenant}:{rule}:{resource_id}',
            tenant=tenant,
            resource_id=resource_id,
            resource_name=name,
            provider=str(resource.get('provider') or ''),
            rule=rule,
            severity=severity,
            current_monthly_usd=current,
            projected_monthly_usd=target,
            savings_usd=_money(current - target),
            message=message,
            proposed_action=_action(action),
            evidence={
                'provider': resource.get('provider'),
                'type': resource.get('type'),
                'region': resource.get('region'),
                'state': resource.get('state'),
                'tags': copy.deepcopy(_as_dict(resource.get('tags'))),
                'extra': copy.deepcopy(extra),
                'metrics': copy.deepcopy(metrics),
                'cpu_avg_pct': cpu,
                'requests_24h': requests,
                'last_used_days': last_used,
                'attached': extra.get('attached'),
                'current_monthly_usd': current,
                'reason': reason,
            },
        ))

    # 1. Idle VM: running, but almost no CPU or no requests in the last day.
    if _is_vm(type_key) and state == 'running' and (
        (cpu is not None and cpu < 5) or (requests is not None and requests == 0)
    ):
        reason = (
            'cpu_avg_pct < 5'
            if cpu is not None and cpu < 5
            else 'requests_24h == 0'
        )
        add(
            'idle_vm', 'high', 0.0,
            f'Running VM {name} is idle ({reason}); stop it to avoid ~${_money(rate):.2f}/month.',
            'stop', reason,
        )

    # 2. Oversized VM: low-but-not-idle average CPU can use a smaller size.
    if _is_vm(type_key) and cpu is not None and 5 <= cpu <= 20:
        add(
            'oversized_vm', 'medium', rate * 0.5,
            f'VM {name} averages {cpu:g}% CPU; a smaller size could halve its monthly cost.',
            'downsize', '5 <= cpu_avg_pct <= 20',
        )

    # 3. Unattached disk (or detached storage) that is sitting available.
    if state == 'available' and (
        'disk' in type_key
        or (('storage' in type_key or 'disk' in type_key) and _is_false(extra.get('attached')))
    ):
        add(
            'unattached_disk', 'medium', 0.0,
            f'Storage resource {name} is available but not attached; review and consider deletion.',
            'review_or_delete', 'state=available and no attachment',
        )

    # 4. Idle pod: no traffic or negligible CPU.
    if _POD_TOKEN.search(type_key) and (
        (requests is not None and requests == 0)
        or (cpu is not None and cpu < 3)
    ):
        reason = (
            'cpu_avg_pct < 3'
            if cpu is not None and cpu < 3
            else 'requests_24h == 0'
        )
        add(
            'idle_pod', 'low', rate * 0.2,
            f'Pod {name} is idle ({reason}); scale it to zero and keep a small floor cost.',
            'scale_to_zero', reason,
        )

    # 5. Stale object storage: untouched for more than 90 days.
    if _is_object_storage(type_key) and last_used is not None and last_used > 90:
        add(
            'stale_object_storage', 'low', rate * 0.6,
            f'Object storage {name} has not been used for {last_used:g} days; add a lifecycle policy.',
            'lifecycle_policy', 'last_used_days > 90',
        )

    return results


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class RecommendationStore:
    """In-memory recommendations grouped by tenant, capped per tenant.

    Recommendations are keyed by id, so re-adding one refreshes it and moves it
    to the newest position.  When a tenant exceeds the cap, the oldest entries
    are dropped first.
    """

    def __init__(self, capacity: int = MAX_RECOMMENDATIONS_PER_TENANT) -> None:
        self.capacity = capacity
        self._by_tenant: dict[str, dict[str, Recommendation]] = {}
        self._lock = threading.Lock()

    def add_many(
        self,
        tenant: Any,
        recommendations: Optional[Iterable[Recommendation]] = None,
    ) -> None:
        """Upsert recommendations into a tenant bucket.

        ``add_many(tenant, recommendations)`` is the documented form; passing a
        single iterable is also accepted, with the tenant read from each item.
        """

        if recommendations is None:
            recommendations = tenant
            tenant = None
        with self._lock:
            for recommendation in recommendations or []:
                if not isinstance(recommendation, Recommendation):
                    raise TypeError('add_many expects Recommendation instances')
                bucket_key = tenant if tenant is not None else recommendation.tenant
                bucket = self._by_tenant.setdefault(bucket_key, {})
                bucket.pop(recommendation.id, None)  # refreshed entries go last
                bucket[recommendation.id] = recommendation
                while len(bucket) > self.capacity:
                    del bucket[next(iter(bucket))]

    def for_tenant(self, tenant: str) -> list[dict]:
        """Return JSON-friendly recommendations for one tenant, oldest first."""

        with self._lock:
            return [
                recommendation.to_dict()
                for recommendation in self._by_tenant.get(tenant, {}).values()
            ]

    def clear(self, tenant: Optional[str] = None) -> None:
        """Clear one tenant, or every tenant when ``tenant`` is ``None``."""

        with self._lock:
            if tenant is None:
                self._by_tenant.clear()
            else:
                self._by_tenant.pop(tenant, None)


recommendation_store = RecommendationStore()
# Alias for callers that prefer a constant-style name.
RECOMMENDATION_STORE = recommendation_store


def clear(tenant: Optional[str] = None) -> None:
    """Clear stored recommendations for one tenant, or for everyone."""

    recommendation_store.clear(tenant)


# ---------------------------------------------------------------------------
# Public evaluation / summary
# ---------------------------------------------------------------------------

def evaluate(resources: list[dict], tenant: str) -> list[Recommendation]:
    """Evaluate all rules against resources owned by ``tenant``.

    Results are sorted by savings (descending), then rule, then resource id,
    and replace the stored snapshot for the tenant.  Unknown/free resource
    types are ignored rather than guessed at.
    """

    recommendations: list[Recommendation] = []
    for resource in resources or []:
        if not isinstance(resource, dict):
            logger.warning('Skipping non-dict resource: %s', type(resource).__name__)
            continue
        if resource.get('tenant') != tenant:
            continue
        type_key = _type_key(resource.get('type'))
        if not _is_known_type(type_key):
            continue
        rate = _rate(type_key)
        if rate is None or rate <= 0:
            continue  # e.g. namespace: free, so no savings to recommend
        recommendations.extend(
            _recommendations_for(resource, tenant, _resource_id(resource), rate)
        )

    recommendations.sort(
        key=lambda item: (-item.savings_usd, item.rule, str(item.resource_id))
    )
    recommendation_store.clear(tenant)
    recommendation_store.add_many(tenant, recommendations)
    return recommendations


def _value(item: Any, key: str) -> Any:
    return item.get(key) if isinstance(item, dict) else getattr(item, key, None)


def summarize(recommendations: Iterable[Any]) -> dict:
    """Aggregate recommendation counts and savings by rule and severity."""

    by_rule: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    total = 0.0
    count = 0
    for recommendation in recommendations or []:
        count += 1
        total += _as_number(_value(recommendation, 'savings_usd')) or 0.0
        rule = str(_value(recommendation, 'rule'))
        severity = str(_value(recommendation, 'severity'))
        by_rule[rule] = by_rule.get(rule, 0) + 1
        by_severity[severity] = by_severity.get(severity, 0) + 1
    return {
        'total_savings_usd': _money(total),
        'count': count,
        'by_rule': {key: by_rule[key] for key in sorted(by_rule)},
        'by_severity': {key: by_severity[key] for key in sorted(by_severity)},
    }
