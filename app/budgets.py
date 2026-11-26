"""Tenant-scoped budgets, approval thresholds and a small cost ledger.

Everything in this module is process-local and offline.  Budgets are plain
configuration, :func:`evaluate` folds cost records into statuses and
:class:`CostLedger` keeps a bounded history of estimated vs actual job costs.
No cloud or network calls are made.
"""

from __future__ import annotations

import copy
import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, fields
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

COST_APPROVAL_THRESHOLD_ENV = 'PEACLOUD_COST_APPROVAL_THRESHOLD'
DEFAULT_APPROVAL_THRESHOLD_USD = 10.0
DEFAULT_THRESHOLDS = (0.5, 0.8, 1.0)
MAX_LEDGER_ENTRIES_PER_TENANT = 5000
CURRENCY = 'USD'


def _to_float(value, default: float = 0.0) -> float:
    """Best-effort numeric conversion; bad values become ``default``."""

    if isinstance(value, bool):
        return float(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        try:
            number = float(str(value).replace('$', '').replace(',', '').strip())
        except (TypeError, ValueError):
            return default
    return number if math.isfinite(number) else default


@dataclass
class Budget:
    """A tenant's spending limit, optionally narrowed to a provider/service/team."""

    name: str
    tenant: str
    amount_usd: float
    period: str = 'monthly'
    provider: Optional[str] = None
    service: Optional[str] = None
    team: Optional[str] = None
    thresholds: tuple = DEFAULT_THRESHOLDS
    enabled: bool = True

    def __post_init__(self) -> None:
        self.amount_usd = _to_float(self.amount_usd)
        thresholds = self.thresholds if isinstance(self.thresholds, (tuple, list)) else DEFAULT_THRESHOLDS
        parsed = tuple(sorted(_to_float(item, default=0.0) for item in thresholds))
        self.thresholds = tuple(item for item in parsed if item > 0) or DEFAULT_THRESHOLDS

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy of the budget."""

        return {
            'name': self.name,
            'tenant': self.tenant,
            'amount_usd': self.amount_usd,
            'period': self.period,
            'provider': self.provider,
            'service': self.service,
            'team': self.team,
            'thresholds': list(self.thresholds),
            'enabled': self.enabled,
        }

    def __getitem__(self, key: str):
        """Allow dict-style reads (``budget['name']``) for API-style callers."""

        return self.to_dict()[key]

    def get(self, key: str, default=None):
        return self.to_dict().get(key, default)


_BUDGET_FIELDS = {field.name for field in fields(Budget)}


def _coerce_budget(value) -> Budget:
    """Accept a :class:`Budget` or a dict with the same keys."""

    if isinstance(value, Budget):
        return value
    if isinstance(value, dict):
        kwargs = {key: item for key, item in value.items() if key in _BUDGET_FIELDS}
        if 'name' not in kwargs or 'tenant' not in kwargs or 'amount_usd' not in kwargs:
            raise ValueError('Budget dicts require name, tenant and amount_usd')
        return Budget(**kwargs)
    raise TypeError(f'Expected Budget or dict, got {type(value).__name__}')


class BudgetStore:
    """In-memory budgets keyed by ``(tenant, name)``."""

    def __init__(self) -> None:
        self._by_tenant: dict[str, dict[str, Budget]] = {}
        self._lock = threading.Lock()

    def add(self, budget) -> Budget:
        """Add (or replace) a budget; return the stored copy."""

        parsed = _coerce_budget(budget)
        if not str(parsed.tenant).strip() or not str(parsed.name).strip():
            raise ValueError('Budget requires non-empty tenant and name')
        stored = copy.copy(parsed)
        with self._lock:
            self._by_tenant.setdefault(parsed.tenant, {})[parsed.name] = stored
        return copy.copy(stored)

    def remove(self, tenant: str, name: str) -> Optional[Budget]:
        """Remove one budget, returning it (or ``None`` when absent)."""

        with self._lock:
            removed = self._by_tenant.get(tenant, {}).pop(name, None)
        return copy.copy(removed) if removed is not None else None

    def for_tenant(self, tenant: str) -> list[Budget]:
        """Return copies of a tenant's budgets, sorted by name."""

        with self._lock:
            budgets = list(self._by_tenant.get(tenant, {}).values())
        return [copy.copy(budget) for budget in sorted(budgets, key=lambda item: str(item.name))]

    def clear(self, tenant: Optional[str] = None) -> None:
        """Remove one tenant's budgets, or all budgets when ``tenant`` is None."""

        with self._lock:
            if tenant is None:
                self._by_tenant.clear()
            else:
                self._by_tenant.pop(tenant, None)


budget_store = BudgetStore()
# Alias for callers that prefer a constant-style name.
BUDGET_STORE = budget_store


def _iter_budgets(budgets, tenant: str) -> list[Budget]:
    """Normalize the optional ``budgets`` argument to enabled tenant budgets."""

    if budgets is None:
        candidates: Iterable = budget_store.for_tenant(tenant)
    elif isinstance(budgets, BudgetStore):
        candidates = budgets.for_tenant(tenant)
    elif isinstance(budgets, (Budget, dict)):
        candidates = [budgets]
    else:
        candidates = list(budgets)

    result = []
    for candidate in candidates:
        try:
            parsed = _coerce_budget(candidate)
        except (TypeError, ValueError) as exc:
            logger.warning('Skipping invalid budget entry: %s', exc)
            continue
        if parsed.tenant == tenant and parsed.enabled:
            result.append(parsed)
    return result


def _matches(value, expected) -> bool:
    """A filter of ``None``/empty matches everything; otherwise compare case-insensitively."""

    if expected is None or (isinstance(expected, str) and not expected.strip()):
        return True
    if value is None:
        return False
    return str(value).strip().lower() == str(expected).strip().lower()


def _effective_cost(entry: dict) -> float:
    if not isinstance(entry, dict):
        return 0.0
    return max(0.0, _to_float(entry.get('effective_cost', 0.0)))


def evaluate(tenant: str, costs: list[dict], budgets=None) -> list[dict]:
    """Fold ``costs`` into one status dict per enabled budget of ``tenant``.

    Cost entries are matched by tenant and by each budget's optional provider,
    service and team filters.  Their ``effective_cost`` values are summed and
    compared with the budget's thresholds.  Results are sorted by percent
    descending, then by budget name for deterministic output.
    """

    statuses = []
    cost_rows = [row for row in (costs or []) if isinstance(row, dict)]
    for budget in _iter_budgets(budgets, tenant):
        spent = sum(
            _effective_cost(row)
            for row in cost_rows
            if row.get('tenant') == tenant
            and _matches(row.get('provider'), budget.provider)
            and _matches(row.get('service'), budget.service)
            and _matches(row.get('team'), budget.team)
        )
        spent = round(spent, 2)
        limit = budget.amount_usd
        ratio = spent / limit if limit > 0 else (1.0 if spent > 0 else 0.0)

        thresholds = tuple(sorted(budget.thresholds))
        breach_at = max(thresholds) if thresholds else 1.0
        warn_at = min(thresholds) if thresholds else breach_at
        if ratio >= breach_at:
            status = 'breached'
        elif ratio >= warn_at:
            status = 'warning'
        else:
            status = 'ok'

        scope = {
            key: value
            for key, value in (
                ('provider', budget.provider),
                ('service', budget.service),
                ('team', budget.team),
            )
            if value is not None
        }
        statuses.append({
            'name': budget.name,
            'tenant': budget.tenant,
            'scope': scope,
            'spent': spent,
            'limit': round(limit, 2),
            'percent': round(ratio * 100, 2),
            'status': status,
            'thresholds': list(thresholds),
            'headroom': round(limit - spent, 2),
            'currency': CURRENCY,
        })

    statuses.sort(key=lambda item: (-item['percent'], str(item['name'])))
    return statuses


def _approval_threshold() -> float:
    """Read ``PEACLOUD_COST_APPROVAL_THRESHOLD`` with a safe fallback."""

    raw = os.getenv(COST_APPROVAL_THRESHOLD_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_APPROVAL_THRESHOLD_USD
    value = _to_float(raw, default=-1.0)
    return value if value >= 0 else DEFAULT_APPROVAL_THRESHOLD_USD


def approval_decision(tenant: str, estimated_usd: float, statuses=None) -> dict:
    """Decide whether an estimated job cost needs human approval.

    Approval is required when the estimate meets/exceeds the configured USD
    threshold, or when any warning/breached budget for this tenant is present.
    ``statuses`` may be supplied from :func:`evaluate`; otherwise they are
    computed from the current global budget store (with no spend).
    """

    threshold = _approval_threshold()
    estimate = max(0.0, _to_float(estimated_usd))
    if statuses is None:
        active = evaluate(tenant, [])
    elif isinstance(statuses, dict):
        active = [statuses]
    else:
        active = [item for item in statuses if isinstance(item, dict)]

    active = [item for item in active if item.get('tenant') == tenant]
    alerts = [item for item in active if item.get('status') in ('warning', 'breached')]
    alerts.sort(key=lambda item: (-_to_float(item.get('percent')), str(item.get('name'))))

    reasons = []
    if estimate >= threshold:
        reasons.append(
            f'estimate ${estimate:.2f} >= approval threshold ${threshold:.2f}'
        )
    if alerts:
        summary = ', '.join(
            f"{item.get('name', 'unknown')} ({item.get('status')})" for item in alerts
        )
        reasons.append(f'budget alert: {summary}')

    requires = bool(reasons)
    if requires:
        reason = 'approval required: ' + '; '.join(reasons)
    else:
        reason = (
            f'auto-approved: estimate ${estimate:.2f} below threshold '
            f'${threshold:.2f}; no budget alerts'
        )
    return {
        'approved': not requires,
        'requires_approval': requires,
        'reason': reason,
        'threshold_usd': threshold,
    }


class CostLedger:
    """Bounded, tenant-scoped history of estimated vs actual costs."""

    def __init__(self, capacity: int = MAX_LEDGER_ENTRIES_PER_TENANT) -> None:
        self.capacity = max(1, int(capacity))
        self._by_tenant: dict[str, deque] = {}
        self._lock = threading.Lock()

    def record(
        self,
        tenant: str,
        job_id: str,
        kind: str,
        estimated_usd: float,
        actual_usd: float,
        currency: str = 'USD',
    ) -> dict:
        """Append one cost entry, dropping the oldest entry past the cap."""

        estimated = _to_float(estimated_usd)
        actual = _to_float(actual_usd)
        entry = {
            'id': f'{tenant}:{job_id}',
            'tenant': tenant,
            'job_id': job_id,
            'kind': kind,
            'estimated_usd': round(estimated, 2),
            'actual_usd': round(actual, 2),
            'delta_usd': round(actual - estimated, 2),
            'currency': currency or CURRENCY,
            'timestamp': time.time(),
        }
        with self._lock:
            bucket = self._by_tenant.setdefault(tenant, deque(maxlen=self.capacity))
            bucket.append(entry)
        return dict(entry)

    def for_tenant(self, tenant: str) -> list[dict]:
        """Return copies of this tenant's entries, oldest first."""

        with self._lock:
            return [dict(entry) for entry in self._by_tenant.get(tenant, ())]

    def totals(self, tenant: str) -> dict:
        """Return summed estimates, actuals and delta for one tenant."""

        with self._lock:
            entries = [dict(entry) for entry in self._by_tenant.get(tenant, ())]
        estimated = round(sum(entry['estimated_usd'] for entry in entries), 2)
        actual = round(sum(entry['actual_usd'] for entry in entries), 2)
        return {
            'tenant': tenant,
            'entries': len(entries),
            'estimated_usd': estimated,
            'actual_usd': actual,
            'delta_usd': round(actual - estimated, 2),
            'total_usd': actual,  # alias for callers wanting the actual total
        }

    def clear(self, tenant: Optional[str] = None) -> None:
        """Remove one tenant's entries, or every entry when ``tenant`` is None."""

        with self._lock:
            if tenant is None:
                self._by_tenant.clear()
            else:
                self._by_tenant.pop(tenant, None)


cost_ledger = CostLedger()
# Alias for callers that prefer a constant-style name.
COST_LEDGER = cost_ledger


def format_summary(statuses) -> str:
    """Compact human-readable summary of budget statuses."""

    items = [item for item in (statuses or []) if isinstance(item, dict)]
    counts = {'ok': 0, 'warning': 0, 'breached': 0}
    for item in items:
        state = item.get('status', 'ok')
        counts[state] = counts.get(state, 0) + 1
    parts = ', '.join(f'{state}={counts.get(state, 0)}' for state in ('ok', 'warning', 'breached'))
    summary = f'{len(items)} budget(s): {parts}'
    if items:
        worst = max(items, key=lambda item: _to_float(item.get('percent')))
        summary += f'; worst={worst.get("name", "unknown")} {_to_float(worst.get("percent")):.1f}%'
    return summary
