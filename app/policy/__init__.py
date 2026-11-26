"""Small, extensible policy-as-code engine.

Rules are pure, offline functions over normalized resource dicts.  Evaluating a
rule never mutates a resource or a cloud account: it only produces
:class:`Finding` objects whose ``proposed_action`` must be approved before
anything is executed elsewhere.

The module keeps a ``rules`` registry and a module-level :class:`FindingStore`.
Both are process-local and deliberately simple; import :mod:`app.policy.builtin`
to install the built-in rules.
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SEVERITIES = ('critical', 'high', 'medium', 'low', 'info')
_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}
MAX_FINDINGS_PER_TENANT = 5000


@dataclass
class Finding:
    """A single rule violation, with an optional proposed (never executed) action."""

    id: str
    tenant: str
    rule: str
    severity: str
    resource_id: str
    resource_name: str
    message: str
    proposed_action: Optional[dict] = None
    evidence: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy suitable for API responses."""

        return {
            'id': self.id,
            'tenant': self.tenant,
            'rule': self.rule,
            'severity': self.severity,
            'resource_id': self.resource_id,
            'resource_name': self.resource_name,
            'message': self.message,
            'proposed_action': copy.deepcopy(self.proposed_action),
            'evidence': copy.deepcopy(self.evidence),
            'created_at': self.created_at,
        }


@dataclass
class Rule:
    """A named check over one normalized resource."""

    name: str
    description: str
    severity: str
    evaluate: Callable[[dict], bool]
    remediation: Callable[[dict], Optional[dict]]
    enabled: bool = True

    def summary(self) -> dict:
        """Return the JSON-friendly catalog entry for this rule."""

        return {
            'name': self.name,
            'description': self.description,
            'severity': self.severity,
            'enabled': self.enabled,
        }


# The registry is mutated in place so modules holding a reference see updates.
rules: dict[str, Rule] = {}


def register_rule(rule: Rule) -> None:
    """Add (or replace) a rule in the global registry."""

    if not isinstance(rule, Rule):
        raise TypeError('rule must be a Rule instance')
    if not isinstance(rule.name, str) or not rule.name.strip():
        raise ValueError(f'Invalid rule name: {rule.name!r}')
    if not callable(rule.evaluate):
        raise TypeError(f"Rule {rule.name!r} has a non-callable evaluate")
    if rule.remediation is not None and not callable(rule.remediation):
        raise TypeError(f"Rule {rule.name!r} has a non-callable remediation")
    if rule.severity not in _SEVERITY_RANK:
        logger.warning('Rule %r uses unknown severity %r', rule.name, rule.severity)
    rules[rule.name] = rule


def unregister_rule(name: str) -> Optional[Rule]:
    """Remove a rule and return it, or ``None`` when it was absent."""

    return rules.pop(name, None)


def list_rules() -> list[dict]:
    """Return a JSON-friendly catalog of registered rules, sorted by name."""

    return [rule.summary() for rule in sorted(rules.values(), key=lambda item: item.name)]


class FindingStore:
    """In-memory findings grouped by tenant, capped at 5000 per tenant.

    Findings are keyed by id, so re-adding the same finding refreshes it rather
    than creating a duplicate.  When a tenant exceeds the cap, the oldest
    findings are dropped first.
    """

    def __init__(self, capacity: int = MAX_FINDINGS_PER_TENANT) -> None:
        self.capacity = capacity
        self._by_tenant: dict[str, dict[str, Finding]] = {}
        self._lock = threading.Lock()

    def add_many(self, findings: Iterable[Finding]) -> None:
        """Upsert findings into their respective tenant buckets."""

        with self._lock:
            for finding in findings:
                if not isinstance(finding, Finding):
                    raise TypeError('FindingStore.add_many expects Finding instances')
                bucket = self._by_tenant.setdefault(finding.tenant, {})
                # Pop first so a refreshed finding moves to the newest position.
                bucket.pop(finding.id, None)
                bucket[finding.id] = finding
                while len(bucket) > self.capacity:
                    oldest = next(iter(bucket))
                    del bucket[oldest]

    def for_tenant(self, tenant: str) -> list[dict]:
        """Return JSON-friendly findings for one tenant, oldest first."""

        with self._lock:
            return [finding.to_dict() for finding in self._by_tenant.get(tenant, {}).values()]

    def clear(self, tenant: Optional[str] = None) -> None:
        """Remove findings for one tenant, or for everyone when tenant is None."""

        with self._lock:
            if tenant is None:
                self._by_tenant.clear()
            else:
                self._by_tenant.pop(tenant, None)


finding_store = FindingStore()
# Alias for callers that prefer a constant-style name.
FINDING_STORE = finding_store


def _resource_id(resource: dict) -> str:
    """Prefer the normalized id, falling back to name for older records."""

    value = resource.get('id')
    if value is None:
        value = resource.get('name')
    return str(value) if value is not None else 'unknown'


def evaluate_resources(resources: list[dict], tenant: str) -> list[Finding]:
    """Evaluate every enabled rule against resources belonging to ``tenant``.

    Bad rules are isolated: an exception in one rule (including its remediation
    function) is logged and skipped without aborting the scan.  The result is a
    fresh snapshot for the tenant and is also stored in :data:`finding_store`.
    """

    findings: list[Finding] = []
    active_rules = [rule for rule in rules.values() if rule.enabled]

    for resource in resources:
        if not isinstance(resource, dict):
            logger.warning('Skipping non-dict resource: %r', type(resource).__name__)
            continue
        if resource.get('tenant') != tenant:
            continue
        resource_id = _resource_id(resource)
        for rule in active_rules:
            try:
                if not rule.evaluate(resource):
                    continue
                action = rule.remediation(resource) if rule.remediation is not None else None
                if action is not None and not isinstance(action, dict):
                    raise TypeError(
                        f"Rule {rule.name!r} remediation returned "
                        f"{type(action).__name__}; expected dict or None"
                    )
            except Exception as exc:  # one faulty rule must not abort the scan
                logger.warning(
                    'Policy rule %r failed: %s: %s',
                    rule.name,
                    type(exc).__name__,
                    exc,
                )
                continue

            findings.append(
                Finding(
                    id=f'{tenant}:{rule.name}:{resource_id}',
                    tenant=tenant,
                    rule=rule.name,
                    severity=rule.severity,
                    resource_id=resource_id,
                    resource_name=str(resource.get('name') or resource_id),
                    message=f"{rule.name}: {rule.description}",
                    proposed_action=action,
                    evidence={
                        'provider': resource.get('provider'),
                        'type': resource.get('type'),
                        'region': resource.get('region'),
                        'state': resource.get('state'),
                        'tags': copy.deepcopy(resource.get('tags') or {}),
                        'extra': copy.deepcopy(resource.get('extra') or {}),
                    },
                )
            )

    findings.sort(
        key=lambda finding: (
            _SEVERITY_RANK.get(finding.severity, len(_SEVERITY_RANK)),
            finding.rule,
            str(finding.resource_id),
        )
    )
    finding_store.clear(tenant)
    finding_store.add_many(findings)
    return findings
