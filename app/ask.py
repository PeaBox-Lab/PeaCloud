"""Deterministic, tenant-scoped natural-language helpers.

Questions are classified into a small fixed set of intents and answered from
the same offline stores used by the rest of PeaCloud.  There is no LLM, no
network access, no SQL execution and no provider write anywhere in this module.
Unrecognized questions get suggestions instead of a guessed answer.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any, Iterable

from app import budgets, cost, inventory, policy, rightsizing

logger = logging.getLogger(__name__)

DISCLAIMER = 'Deterministic local analysis; no LLM and no external calls.'

SUGGESTED_QUESTIONS = [
    'how many resources do we have?',
    'show resources by provider',
    'which resources are idle or wasteful?',
    'what did we spend by team?',
    'show cost anomalies',
    'what is our budget status?',
]

_SQL_WORDS = re.compile(
    r'\b(?:select|insert|update|delete|drop)\b', re.IGNORECASE
)
_SQL_MARKERS = ('--', ';', '/*', '*/')
_TOKEN_RE = re.compile(r'[a-z0-9_]+')

_ANOMALY_WORDS = frozenset({
    'anomaly', 'anomalies', 'spike', 'spikes', 'outlier', 'outliers',
})
_BUDGET_WORDS = frozenset({'budget', 'budgets'})
_IDLE_WORDS = frozenset({'idle', 'wasteful', 'unused'})
_SAVINGS_WORDS = frozenset({
    'save', 'saving', 'savings', 'rightsize', 'rightsizing', 'oversized',
    'waste', 'wasted', 'wasting', 'optimize', 'optimise', 'optimization',
})
_COST_WORDS = frozenset({
    'cost', 'costs', 'spend', 'spent', 'spending', 'bill', 'billing',
    'invoice', 'expense', 'expenses', 'usd', 'dollar', 'dollars',
})
_ALLOCATION_WORDS = frozenset({
    'team', 'teams', 'owner', 'owners', 'environment', 'environments',
    'env', 'tag', 'tags', 'allocation', 'allocate',
})
_INVENTORY_WORDS = frozenset({
    'how', 'many', 'count', 'resource', 'resources', 'inventory',
    'provider', 'providers', 'show', 'list',
})


class AskError(Exception):
    """The question was malformed or could not be answered safely."""


def parse_question(question: str) -> dict:
    """Classify ``question`` without executing anything from its text."""

    if not isinstance(question, str):
        raise AskError('question must be a string')
    text = question.strip()
    keywords = list(dict.fromkeys(_TOKEN_RE.findall(text.lower())))

    if _SQL_WORDS.search(text) or any(marker in text for marker in _SQL_MARKERS):
        return {'intent': 'unknown', 'keywords': keywords, 'safe': False}
    return {'intent': _detect_intent(keywords), 'keywords': keywords, 'safe': True}


def _detect_intent(keywords: Iterable[str]) -> str:
    """Map lowercase tokens to one fixed intent (order matters)."""

    words = set(keywords)
    if words & _ANOMALY_WORDS:
        return 'cost_anomalies'
    if words & _BUDGET_WORDS:
        return 'budget_status'
    if words & _IDLE_WORDS:
        return 'inventory_idle'
    if words & _SAVINGS_WORDS:
        return 'rightsizing'
    if words & _COST_WORDS:
        if words & _ALLOCATION_WORDS:
            return 'cost_allocation'
        return 'cost_summary'
    if words & _INVENTORY_WORDS:
        return 'inventory_count'
    return 'unknown'


# ---------------------------------------------------------------------------
# Defensive record handling
# ---------------------------------------------------------------------------

def _record_dict(record: Any) -> dict | None:
    """Convert one record to a dict without trusting its type."""

    if isinstance(record, dict):
        return dict(record)
    to_dict = getattr(record, 'to_dict', None)
    if callable(to_dict):
        try:
            value = to_dict()
        except Exception:  # a broken record must not break an answer
            return None
        return dict(value) if isinstance(value, dict) else None
    try:
        return dict(vars(record))
    except (TypeError, ValueError):
        return None


def _records_dicts(records: Any, tenant: str) -> list[dict]:
    """Keep only usable records owned by ``tenant`` (or with no owner field)."""

    result = []
    for record in records or []:
        row = _record_dict(record)
        if row is None:
            continue
        owner = row.get('tenant')
        if owner not in (None, '', tenant):
            continue
        result.append(row)
    return result


def _number(value: Any) -> float:
    """Best-effort finite float conversion for locally produced numbers."""

    if value is None or isinstance(value, bool):
        return 0.0
    try:
        number = float(str(value).strip().replace('$', '').replace(',', ''))
    except (TypeError, ValueError):
        return 0.0
    return number if number == number and abs(number) != float('inf') else 0.0


def _field(row: dict, *names: str) -> str:
    for name in names:
        value = row.get(name)
        if value not in (None, ''):
            return str(value)
    return 'unknown'


def _safe_call(func, *args, default=None):
    try:
        return func(*args)
    except Exception as exc:  # keep answers honest when a store is inconsistent
        logger.warning('%s failed: %s: %s', getattr(func, '__name__', func),
                       type(exc).__name__, exc)
        return default


def _resources(tenant: str) -> list[dict]:
    return _records_dicts(
        _safe_call(inventory.resource_dicts, tenant, default=[]), tenant
    )


def _cost_rows(tenant: str) -> list[dict]:
    return _records_dicts(_safe_call(cost.costs_for, tenant, default=[]), tenant)


def _findings(tenant: str) -> list[dict]:
    return _records_dicts(
        _safe_call(policy.finding_store.for_tenant, tenant, default=[]), tenant
    )


def _recommendations(tenant: str) -> list[dict]:
    return _records_dicts(
        _safe_call(rightsizing.recommendation_store.for_tenant, tenant,
                   default=[]),
        tenant,
    )


def _summary_from_rows(rows: list[dict]) -> dict:
    """Local fallback when ``cost.summarize`` cannot read patched rows."""

    billed = sum(_number(row.get('billed_cost')) for row in rows)
    effective = sum(
        _number(row.get('effective_cost', row.get('billed_cost', 0.0)))
        for row in rows
    )
    days = len({row.get('date') for row in rows if row.get('date')})
    average = effective / days if days else 0.0
    breakdown = {}
    for dimension in ('provider', 'service', 'resource_id', 'team', 'environment'):
        totals: dict[str, float] = {}
        for row in rows:
            key = _field(row, dimension)
            totals[key] = totals.get(key, 0.0) + _number(
                row.get('effective_cost', row.get('billed_cost', 0.0))
            )
        breakdown[dimension] = {
            key: round(value, 2) for key, value in sorted(totals.items())
        }
    return {
        'currency': _field(rows[0], 'currency') if rows and rows[0].get('currency') else 'USD',
        'period_days': days,
        'total_billed': round(billed, 2),
        'total_effective': round(effective, 2),
        'daily_average': round(average, 2),
        'run_rate_monthly': round(average * 30.0, 2),
        'breakdown': breakdown,
        'top_resources': [],
        'unit_costs': [],
    }


def _allocation_from_rows(rows: list[dict]) -> dict:
    """Local fallback grouped like :func:`app.cost.allocation`."""

    result: dict[str, dict[str, float]] = {
        'tenant': {}, 'team': {}, 'environment': {},
        'tag:owner': {}, 'resource_id': {},
    }
    for row in rows:
        tags = row.get('tags') if isinstance(row.get('tags'), dict) else {}
        owner = tags.get('owner') or (
            row.get('extra', {}).get('owner')
            if isinstance(row.get('extra'), dict) else ''
        )
        values = {
            'tenant': _field(row, 'tenant'),
            'team': _field(row, 'team'),
            'environment': _field(row, 'environment', 'env'),
            'tag:owner': str(owner) if owner else 'unknown',
            'resource_id': _field(row, 'resource_id', 'id', 'resource_name'),
        }
        amount = _number(row.get('effective_cost', row.get('billed_cost', 0.0)))
        for dimension, key in values.items():
            result[dimension][key] = result[dimension].get(key, 0.0) + amount
    return {
        dimension: {key: round(value, 2) for key, value in sorted(totals.items())}
        for dimension, totals in result.items()
    }


def _recommendation_summary(recommendations: list[dict]) -> dict:
    by_rule: Counter = Counter()
    by_severity: Counter = Counter()
    total = 0.0
    for item in recommendations:
        total += _number(item.get('savings_usd'))
        by_rule[_field(item, 'rule')] += 1
        by_severity[_field(item, 'severity')] += 1
    return {
        'total_savings_usd': round(total, 2),
        'count': len(recommendations),
        'by_rule': dict(sorted(by_rule.items())),
        'by_severity': dict(sorted(by_severity.items())),
    }


# ---------------------------------------------------------------------------
# Per-intent answers
# ---------------------------------------------------------------------------

def _inventory_answer(question: str, tenant: str) -> dict:
    resources = _resources(tenant)
    by_provider = Counter(_field(item, 'provider') for item in resources)
    by_state = Counter(_field(item, 'state') for item in resources)
    total = len(resources)
    providers = ', '.join(f'{key}: {value}' for key, value in sorted(by_provider.items()))
    if total:
        answer = (
            f'You have {total} resource(s) across {len(by_provider)} provider(s) '
            f'({providers}).'
        )
    else:
        answer = f'No resources found for tenant {tenant!r}.'
    return _result(question, tenant, 'inventory_count', answer, {
        'total': total,
        'count': total,
        'by_provider': dict(sorted(by_provider.items())),
        'by_state': dict(sorted(by_state.items())),
        'resources': resources,
    }, ['inventory'])


def _idle_answer(question: str, tenant: str) -> dict:
    resources = _resources(tenant)
    selected = [
        item for item in _findings(tenant)
        if any(word in _field(item, 'rule').lower()
               for word in ('idle', 'stale', 'waste', 'unattached'))
    ]
    by_rule = Counter(_field(item, 'rule') for item in selected)
    detail = ', '.join(f'{key}: {value}' for key, value in sorted(by_rule.items()))
    if selected:
        answer = f'{len(selected)} finding(s) flag idle or wasteful resources ({detail}).'
    else:
        answer = 'No idle or wasteful resources were found.'
    return _result(question, tenant, 'inventory_idle', answer, {
        'total': len(selected),
        'count': len(selected),
        'by_rule': dict(sorted(by_rule.items())),
        'findings': selected,
        'resource_count': len(resources),
    }, ['inventory', 'policy.findings'])


def _cost_summary_answer(question: str, tenant: str) -> dict:
    summary = _safe_call(cost.summarize, tenant, default=None)
    if not isinstance(summary, dict):
        summary = _summary_from_rows(_cost_rows(tenant))
    data = dict(summary)
    total = _number(data.get('total_effective'))
    billed = _number(data.get('total_billed'))
    days = int(_number(data.get('period_days')))
    average = _number(data.get('daily_average'))
    run_rate = _number(data.get('run_rate_monthly'))
    if _number(data.get('total_effective')) or billed:
        answer = (
            f'Effective spend is ${total:.2f} USD over {days} day(s); '
            f'daily average ${average:.2f}, monthly run rate ${run_rate:.2f}.'
        )
    else:
        answer = f'No cost data available for tenant {tenant!r}; the total is $0.00.'
    return _result(question, tenant, 'cost_summary', answer, data, ['cost.summary'])


def _cost_allocation_answer(question: str, tenant: str) -> dict:
    allocation = _safe_call(cost.allocation, tenant, default=None)
    if not isinstance(allocation, dict):
        allocation = _allocation_from_rows(_cost_rows(tenant))
    data = dict(allocation)
    teams = data.get('team') if isinstance(data.get('team'), dict) else {}
    ranked = sorted(
        ((str(key), _number(value)) for key, value in teams.items()),
        key=lambda item: (-item[1], item[0]),
    )[:5]
    detail = ', '.join(f'{key} ${amount:.2f}' for key, amount in ranked)
    answer = f'Spend by team: {detail}.' if ranked else 'No team-level cost allocation data available.'
    return _result(question, tenant, 'cost_allocation', answer, data,
                   ['cost.allocation'])


def _cost_anomalies_answer(question: str, tenant: str) -> dict:
    anomalies = _safe_call(cost.detect_anomalies, tenant, default=[])
    items = _records_dicts(anomalies, tenant)
    worst = max(items, key=lambda item: abs(_number(item.get('delta_pct'))), default=None)
    if worst is None:
        answer = 'No cost anomalies detected.'
    else:
        answer = (
            f'{len(items)} cost anomaly/anomalies detected; largest: '
            f'{_field(worst, "resource_id")} '
            f'{_number(worst.get("delta_pct")):+.1f}% on '
            f'{_field(worst, "date")}.'
        )
    return _result(question, tenant, 'cost_anomalies', answer, {
        'count': len(items), 'anomalies': items,
    }, ['cost.anomalies'])


def _budget_answer(question: str, tenant: str) -> dict:
    rows = _cost_rows(tenant)
    statuses = _safe_call(budgets.evaluate, tenant, rows, default=[])
    items = _records_dicts(statuses, tenant)
    if items:
        detail = _safe_call(budgets.format_summary, items, default='')
        answer = f'{len(items)} budget(s) checked: {detail}'
    else:
        answer = f'No budgets are configured for tenant {tenant!r}.'
    return _result(question, tenant, 'budget_status', answer, {
        'statuses': items, 'count': len(items),
    }, ['budgets'])


def _rightsizing_answer(question: str, tenant: str) -> dict:
    recommendations = _recommendations(tenant)
    summary = _safe_call(rightsizing.summarize, recommendations, default=None)
    if not isinstance(summary, dict):
        summary = _recommendation_summary(recommendations)
    count = int(_number(summary.get('count')))
    savings = _number(summary.get('total_savings_usd'))
    if count:
        answer = (
            f'{count} rightsizing recommendation(s) could save about '
            f'${savings:.2f}/month.'
        )
    else:
        answer = 'No rightsizing savings were found.'
    return _result(question, tenant, 'rightsizing', answer, {
        'summary': dict(summary),
        'recommendations': recommendations,
        'count': count,
        'total_savings_usd': savings,
    }, ['rightsizing.recommendations'])


def _unknown_answer(question: str, tenant: str, safe: bool) -> dict:
    reason = (
        'I do not execute SQL or arbitrary commands.'
        if not safe else 'I can only answer local inventory, cost and budget questions.'
    )
    answer = f'{reason} Try one of: {"; ".join(SUGGESTED_QUESTIONS)}.'
    return _result(question, tenant, 'unknown', answer, {
        'safe': safe,
        'suggestions': list(SUGGESTED_QUESTIONS),
    }, [])


def _result(question: str, tenant: str, intent: str, answer: str,
            data: dict, sources: list[str]) -> dict:
    return {
        'question': question,
        'tenant': tenant,
        'intent': intent,
        'answer': answer,
        'data': data,
        'sources': sources,
        'read_only': True,
        'disclaimer': DISCLAIMER,
    }


def answer(question: str, tenant: str) -> dict:
    """Answer one safe question using only ``tenant``'s local data."""

    parsed = parse_question(question)
    intent = parsed['intent']
    if not parsed['safe']:
        return _unknown_answer(question, tenant, False)
    if intent == 'inventory_count':
        return _inventory_answer(question, tenant)
    if intent == 'inventory_idle':
        return _idle_answer(question, tenant)
    if intent == 'cost_summary':
        return _cost_summary_answer(question, tenant)
    if intent == 'cost_allocation':
        return _cost_allocation_answer(question, tenant)
    if intent == 'cost_anomalies':
        return _cost_anomalies_answer(question, tenant)
    if intent == 'budget_status':
        return _budget_answer(question, tenant)
    if intent == 'rightsizing':
        return _rightsizing_answer(question, tenant)
    return _unknown_answer(question, tenant, True)


# Short alias used by callers that prefer ``ask.ask(question, tenant)``.
ask = answer

__all__ = [
    'AskError',
    'DISCLAIMER',
    'SUGGESTED_QUESTIONS',
    'answer',
    'ask',
    'parse_question',
]
