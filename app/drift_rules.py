"""Deterministic, read-only rules over Phase 7 inventory drift diffs.

Rules are pure predicates over the diff produced by :func:`app.snapshots.diff_latest`.
Evaluating them never refreshes inventory, writes findings, queues work, or
touches a provider: it only returns JSON-friendly finding dicts for one tenant.
"""

from __future__ import annotations

import copy
import json
import logging
import os
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

from app import snapshots
from app.policy import SEVERITIES

logger = logging.getLogger(__name__)

DRIFT_RULES_ENV = 'PEACLOUD_DRIFT_RULES'

SUPPORTED_KINDS = frozenset({
    'resource_added',
    'resource_removed',
    'state_changed',
    'field_changed',
    'tag_removed',
})

_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}
_EVIDENCE_FIELDS = (
    'id', 'name', 'provider', 'type', 'region', 'state', 'tags', 'extra', 'source',
)


class DriftRuleError(Exception):
    """An invalid drift rule spec or a duplicate registration."""


@dataclass
class DriftRule:
    """One named condition to look for in a drift diff."""

    name: str
    description: str
    severity: str
    condition: dict
    enabled: bool = True

    def to_dict(self) -> dict:
        """Return a detached, JSON-friendly catalog entry."""

        return {
            'name': self.name,
            'description': self.description,
            'severity': self.severity,
            'condition': copy.deepcopy(self.condition),
            'enabled': self.enabled,
        }


# ---------------------------------------------------------------------------
# Spec validation
# ---------------------------------------------------------------------------

def _text(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _validate_condition(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        raise DriftRuleError('condition must be a dict')
    condition = copy.deepcopy(dict(raw))
    kind = _text(condition.get('kind'))
    if kind not in SUPPORTED_KINDS:
        raise DriftRuleError(f'unsupported condition kind: {condition.get("kind")!r}')
    condition['kind'] = kind

    if kind in ('resource_added', 'resource_removed'):
        provider = condition.get('provider')
        if provider is not None and _text(provider) is None:
            raise DriftRuleError(f'{kind} provider must be a non-empty string')
        if provider is not None:
            condition['provider'] = provider.strip()

    if kind == 'field_changed':
        field = _text(condition.get('field'))
        if field is None:
            raise DriftRuleError('field_changed requires a non-empty field')
        condition['field'] = field

    if kind == 'tag_removed':
        tag = _text(condition.get('tag'))
        if tag is None:
            raise DriftRuleError('tag_removed requires a non-empty tag')
        condition['tag'] = tag

    for key in ('from', 'to'):
        if key in condition and not isinstance(condition[key], str):
            raise DriftRuleError(f'{key} filter must be a string')

    return condition


def _coerce_rule(rule: Any) -> DriftRule:
    """Validate a DriftRule or dict spec and return a detached DriftRule."""

    if isinstance(rule, DriftRule):
        data = rule.to_dict()
    elif isinstance(rule, Mapping):
        data = dict(rule)
    else:
        raise DriftRuleError('rule must be a DriftRule or dict')

    name = data.get('name')
    description = data.get('description')
    if _text(name) is None:
        raise DriftRuleError('rule name must be a non-empty string')
    if _text(description) is None:
        raise DriftRuleError(f'rule {name!r} description must be a non-empty string')

    severity = data.get('severity')
    if severity not in SEVERITIES:
        raise DriftRuleError(f'rule {name!r} has invalid severity: {severity!r}')

    enabled = data.get('enabled', True)
    if not isinstance(enabled, bool):
        raise DriftRuleError(f'rule {name!r} enabled must be a bool')

    return DriftRule(
        name=name,
        description=description,
        severity=severity,
        condition=_validate_condition(data.get('condition')),
        enabled=enabled,
    )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

BUILTIN_RULES = (
    DriftRule(
        name='unexpected-resource-added',
        description='Flag a resource that appeared in the latest snapshot.',
        severity='high',
        condition={'kind': 'resource_added'},
    ),
    DriftRule(
        name='resource-removed',
        description='Flag a resource that disappeared from the latest snapshot.',
        severity='high',
        condition={'kind': 'resource_removed'},
    ),
    DriftRule(
        name='state-changed',
        description='Flag a resource whose state changed between snapshots.',
        severity='high',
        condition={'kind': 'state_changed'},
    ),
    DriftRule(
        name='owner-removed',
        description='Flag a resource that lost its owner tag.',
        severity='medium',
        condition={'kind': 'tag_removed', 'tag': 'owner'},
    ),
    DriftRule(
        name='region-changed',
        description='Flag a resource whose region changed between snapshots.',
        severity='medium',
        condition={'kind': 'field_changed', 'field': 'region'},
    ),
)


def _env_specs() -> list[Any]:
    """Return the custom specs configured in the environment, if any."""

    raw = os.environ.get(DRIFT_RULES_ENV)
    if not raw or not raw.strip():
        return []
    try:
        specs = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning('Invalid JSON in %s; ignoring custom drift rules', DRIFT_RULES_ENV)
        return []
    if isinstance(specs, Mapping):
        return [specs]
    if isinstance(specs, list):
        return specs
    logger.warning('%s must contain a JSON list; ignoring custom drift rules', DRIFT_RULES_ENV)
    return []


class DriftRuleRegistry:
    """Mutable, tenant-agnostic catalog of drift rules."""

    def __init__(self) -> None:
        # Mutated in place so modules holding a reference see updates.
        self._rules: dict[str, DriftRule] = {}
        self.clear()

    def register(self, rule: Any, replace: bool = False) -> DriftRule:
        """Add a validated rule; raise on a duplicate name unless ``replace``."""

        validated = _coerce_rule(rule)
        if validated.name in self._rules and not replace:
            raise DriftRuleError(f'duplicate drift rule: {validated.name}')
        self._rules[validated.name] = validated
        return validated

    def get(self, name: str) -> Optional[DriftRule]:
        """Return a rule by name, or ``None`` when it is not registered."""

        rule = self._rules.get(name)
        return DriftRule(**rule.to_dict()) if rule is not None else None

    def list_rules(self, enabled_only: bool = False) -> list[dict]:
        """Return JSON-friendly catalog entries, sorted by name."""

        return [
            rule.to_dict()
            for _, rule in sorted(self._rules.items())
            if not enabled_only or rule.enabled
        ]

    def clear(self) -> None:
        """Restore built-ins plus any rules configured in the environment."""

        self._rules.clear()
        for rule in BUILTIN_RULES:
            self.register(rule, replace=True)
        for spec in _env_specs():
            try:
                self.register(spec, replace=True)
            except DriftRuleError as exc:
                logger.warning('Skipping invalid custom drift rule: %s', exc)


drift_rule_registry = DriftRuleRegistry()


def reset() -> None:
    """Restore the registry to built-ins plus environment-configured rules."""

    drift_rule_registry.clear()


# ---------------------------------------------------------------------------
# Defensive diff parsing
# ---------------------------------------------------------------------------

def _value(record: Any, key: str, default: Any = None) -> Any:
    """Read a field from a mapping or a plain object."""

    if isinstance(record, Mapping):
        return record.get(key, default)
    to_dict = getattr(record, 'to_dict', None)
    if callable(to_dict):
        try:
            mapped = to_dict()
        except Exception:
            mapped = None
        if isinstance(mapped, Mapping):
            return mapped.get(key, default)
    return getattr(record, key, default)


def _sequence(value: Any) -> list[Any]:
    """Return a list for iterable inputs, ignoring strings and mappings."""

    if isinstance(value, (str, bytes, Mapping)):
        return []
    try:
        return list(value)
    except TypeError:
        return []


def _resource_id(entry: Any) -> Optional[str]:
    value = _value(entry, 'id')
    if value is None:
        return None
    return str(value).strip() or None


def _resource_name(entry: Any, resource_id: str) -> str:
    value = _value(entry, 'name')
    return str(value) if value not in (None, '') else resource_id


def _changes(entry: Any) -> list[tuple[str, Any, Any, Any]]:
    parsed: list[tuple[str, Any, Any, Any]] = []
    for change in _sequence(_value(entry, 'changes')):
        field = _value(change, 'field')
        if not isinstance(field, str) or not field.strip():
            continue
        parsed.append((field.strip(), _value(change, 'before'), _value(change, 'after'), change))
    return parsed


def _passes_filters(before: Any, after: Any, condition: dict) -> bool:
    if 'from' in condition and str(before) != condition['from']:
        return False
    if 'to' in condition and str(after) != condition['to']:
        return False
    return True


def _resource_evidence(entry: Any) -> dict:
    evidence: dict = {}
    for key in _EVIDENCE_FIELDS:
        value = _value(entry, key)
        if value is not None:
            evidence[key] = copy.deepcopy(value)
    return evidence


def _change_evidence(
    entry: Any,
    field: str,
    before: Any,
    after: Any,
    changes: list[tuple[str, Any, Any, Any]],
    tag: Optional[str] = None,
) -> dict:
    evidence = _resource_evidence(entry)
    evidence.update({
        'field': field,
        'before': copy.deepcopy(before),
        'after': copy.deepcopy(after),
        'changes': [
            {
                'field': change_field,
                'before': copy.deepcopy(change_before),
                'after': copy.deepcopy(change_after),
            }
            for change_field, change_before, change_after, _ in changes
        ],
    })
    if tag is not None:
        evidence['tag'] = tag
    return evidence


def _matches(condition: dict, diff: Any) -> list[tuple[str, str, dict]]:
    """Return ``(resource_id, resource_name, evidence)`` matches for a condition."""

    kind = condition['kind']
    matches: list[tuple[str, str, dict]] = []

    if kind in ('resource_added', 'resource_removed'):
        provider = condition.get('provider')
        section = 'added' if kind == 'resource_added' else 'removed'
        for entry in _sequence(_value(diff, section)):
            resource_id = _resource_id(entry)
            if resource_id is None:
                continue
            actual_provider = _value(entry, 'provider')
            if provider is not None and (
                str(actual_provider or '').strip().lower() != provider.lower()
            ):
                continue
            matches.append((
                resource_id,
                _resource_name(entry, resource_id),
                _resource_evidence(entry),
            ))
        return matches

    for entry in _sequence(_value(diff, 'changed')):
        resource_id = _resource_id(entry)
        if resource_id is None:
            continue
        changes = _changes(entry)
        if not changes:
            continue
        name = _resource_name(entry, resource_id)

        if kind in ('state_changed', 'field_changed'):
            target = 'state' if kind == 'state_changed' else condition['field']
            for field, before, after, _ in changes:
                if field != target or not _passes_filters(before, after, condition):
                    continue
                matches.append((
                    resource_id, name,
                    _change_evidence(entry, field, before, after, changes),
                ))
        elif kind == 'tag_removed':
            tag = condition['tag']
            for field, before, after, _ in changes:
                if field != 'tags':
                    continue
                before_tags = before if isinstance(before, Mapping) else {}
                after_tags = after if isinstance(after, Mapping) else {}
                if tag not in before_tags or tag in after_tags:
                    continue
                if not _passes_filters(before_tags.get(tag), None, condition):
                    continue
                matches.append((
                    resource_id, name,
                    _change_evidence(entry, field, dict(before_tags), dict(after_tags),
                                     changes, tag=tag),
                ))

    return matches


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate_diff(diff: dict, tenant: str) -> list[dict]:
    """Evaluate every enabled rule against one drift diff, without side effects."""

    if not isinstance(diff, Mapping):
        return []

    findings: list[dict] = []
    for rule in drift_rule_registry.list_rules(enabled_only=True):
        for resource_id, resource_name, evidence in _matches(rule['condition'], diff):
            findings.append({
                'id': f'{tenant}:{rule["name"]}:{resource_id}',
                'tenant': tenant,
                'rule': rule['name'],
                'severity': rule['severity'],
                'resource_id': resource_id,
                'resource_name': resource_name,
                'message': f'{rule["name"]}: {rule["description"]}',
                'evidence': evidence,
                'proposed_action': None,
                'read_only': True,
            })

    findings.sort(key=lambda item: (
        _SEVERITY_RANK.get(item['severity'], len(_SEVERITY_RANK)),
        item['rule'],
        item['resource_id'],
    ))
    return findings


def run_drift_check(tenant: str) -> dict:
    """Diff the tenant's latest snapshots and evaluate the drift rules."""

    diff = snapshots.diff_latest(tenant)
    findings = evaluate_diff(diff, tenant)
    counts = Counter(item['severity'] for item in findings)
    return {
        'tenant': tenant,
        'diff': diff,
        'findings': findings,
        'summary': {
            'findings': len(findings),
            'by_severity': {
                severity: counts[severity]
                for severity in SEVERITIES
                if counts[severity]
            },
        },
        'read_only': True,
    }


__all__ = [
    'BUILTIN_RULES',
    'DRIFT_RULES_ENV',
    'SUPPORTED_KINDS',
    'DriftRule',
    'DriftRuleError',
    'DriftRuleRegistry',
    'drift_rule_registry',
    'evaluate_diff',
    'reset',
    'run_drift_check',
]
