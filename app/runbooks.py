"""Offline runbooks and remediation proposals.

Runbooks are read-only recommendations: they describe a diagnostic workflow,
an approval gate and a reversible plan.  Proposing one never creates or
executes a workflow, never queues a job and never contacts a provider.  Cost
previews come from the deterministic offline estimator.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from app import estimates

OFFLINE_KINDS = frozenset({'diagnostic', 'discovery', 'cost_estimate'})


class RunbookError(Exception):
    """No suitable runbook exists, or the requested runbook is invalid."""


@dataclass
class Runbook:
    """A named, offline remediation playbook."""

    name: str
    title: str
    triggers: list[dict]
    severity: str
    summary: str
    steps: list[str]
    workflow_template: dict
    estimated_monthly_usd: float = 0.0

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy detached from this instance."""

        return {
            'name': self.name,
            'title': self.title,
            'triggers': copy.deepcopy(self.triggers),
            'severity': self.severity,
            'summary': self.summary,
            'steps': list(self.steps),
            'workflow_template': copy.deepcopy(self.workflow_template),
            'estimated_monthly_usd': self.estimated_monthly_usd,
        }


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _as_dict(value: Any) -> dict:
    """Best-effort conversion of a dict, object or dataclass to a dict."""

    if isinstance(value, dict):
        return dict(value)
    to_dict = getattr(value, 'to_dict', None)
    if callable(to_dict):
        try:
            converted = to_dict()
        except Exception:
            return {}
        return dict(converted) if isinstance(converted, dict) else {}
    try:
        return dict(vars(value))
    except (TypeError, ValueError):
        return {}


def _values(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple, set, frozenset)):
        return list(value)
    return [value]


def _text(value: Any, default: str = '') -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _norm(value: Any) -> str:
    return re.sub(r'[^a-z0-9]+', '_', str(value or '').lower()).strip('_')


def _rule_matches(expected: Any, actual: Any) -> bool:
    """Allow a trigger ``oversized`` to match a rule like ``oversized_vm``."""

    want, have = _norm(expected), _norm(actual)
    if not want or not have:
        return False
    if want == have:
        return True
    return (
        have.startswith(want + '_')
        or want.startswith(have + '_')
        or want in have.split('_')
        or have in want.split('_')
    )


def _identity(evidence: dict, source: str) -> str:
    key = (
        evidence.get('id') or evidence.get('resource_id')
        or evidence.get('resource_name') or evidence.get('name')
    )
    if key:
        return f'{source}:{key}'
    return f'{source}:{sorted((str(k), str(v)) for k, v in evidence.items())}'


# ---------------------------------------------------------------------------
# Built-in catalog
# ---------------------------------------------------------------------------

def _template(name: str, reason: str) -> dict:
    """Build a three-step DAG using only offline, read-only handler kinds."""

    return {
        'name': f'runbook-{name}',
        'steps': [
            {
                'id': 'discover',
                'kind': 'discovery',
                'name': 'Locate the affected resources',
                'payload': {'reason': reason, 'resources': []},
                'depends_on': [],
                'approval_required': False,
                'rollback_kind': None,
                'rollback_payload': {},
                'read_only': True,
            },
            {
                'id': 'diagnose',
                'kind': 'diagnostic',
                'name': 'Diagnose the evidence before any change',
                'payload': {'reason': reason},
                'depends_on': ['discover'],
                'approval_required': True,
                'rollback_kind': 'diagnostic',
                'rollback_payload': {'reason': f'reverse diagnostic for {name}'},
                'read_only': True,
            },
            {
                'id': 'estimate',
                'kind': 'cost_estimate',
                'name': 'Estimate the monthly impact offline',
                'payload': {'resources': []},
                'depends_on': ['diagnose'],
                'approval_required': False,
                'rollback_kind': None,
                'rollback_payload': {},
                'read_only': True,
            },
        ],
    }


def _builtins() -> list[Runbook]:
    specs = (
        {
            'name': 'idle-resource',
            'title': 'Idle resource review',
            'triggers': [{'rule': 'idle'}],
            'severity': 'low',
            'summary': 'Confirm low-usage resources before stopping or resizing them.',
            'steps': [
                'Inspect recent CPU and request metrics for the resource.',
                'Confirm the owner and whether the workload is still needed.',
                'Require human approval; the diagnostic step is reversible.',
                'Estimate the monthly saving with the static rate card.',
            ],
            'estimated_monthly_usd': 100.0,
        },
        {
            'name': 'untagged-resource',
            'title': 'Untagged resource cleanup',
            'triggers': [{'rule': 'untagged'}],
            'severity': 'medium',
            'summary': 'Discover missing owner/environment tags and prepare a tag plan.',
            'steps': [
                'List the missing required tags from the finding evidence.',
                'Identify the owning team from local inventory data.',
                'Require approval before any tag plan is applied.',
                'Estimate the cost of the audit with the offline estimator.',
            ],
            'estimated_monthly_usd': 0.0,
        },
        {
            'name': 'cost-anomaly',
            'title': 'Cost anomaly triage',
            'triggers': [{'intent': 'cost_anomaly'}],
            'severity': 'high',
            'summary': 'Investigate a sharp cost movement without changing billing data.',
            'steps': [
                'Confirm the resource and day behind the anomaly.',
                'Compare actual cost with the expected baseline.',
                'Require approval before anyone acts on the finding.',
                'Estimate the possible monthly impact using local rates.',
            ],
            'estimated_monthly_usd': 0.0,
        },
        {
            'name': 'rightsizing',
            'title': 'Rightsizing review',
            'triggers': [
                {'rule': 'oversized'},
                {'intent': 'savings'},
            ],
            'severity': 'medium',
            'summary': 'Review an oversized resource and propose a smaller size.',
            'steps': [
                'Check the utilization evidence behind the recommendation.',
                'Compare current and projected monthly costs.',
                'Require approval before any size change is considered.',
                'Estimate the savings with the offline rate card.',
            ],
            'estimated_monthly_usd': 50.0,
        },
    )
    return [
        Runbook(
            name=spec['name'],
            title=spec['title'],
            triggers=spec['triggers'],
            severity=spec['severity'],
            summary=spec['summary'],
            steps=spec['steps'],
            workflow_template=_template(
                spec['name'], f'{spec["name"]}: {spec["summary"]}'
            ),
            estimated_monthly_usd=spec['estimated_monthly_usd'],
        )
        for spec in specs
    ]


_RUNBOOKS: dict[str, Runbook] = {}


def _register_defaults() -> None:
    for runbook in _builtins():
        _RUNBOOKS[runbook.name] = runbook


_register_defaults()


def register_runbook(runbook: Runbook) -> Runbook:
    """Add (or replace) one runbook in the process-local catalog."""

    if not isinstance(runbook, Runbook) or not runbook.name.strip():
        raise RunbookError('runbook must be a named Runbook')
    _RUNBOOKS[runbook.name] = runbook
    return runbook


def list_runbooks() -> list[dict]:
    """Return JSON-friendly runbook summaries in deterministic name order."""

    return [_RUNBOOKS[name].to_dict() for name in sorted(_RUNBOOKS)]


def get_runbook(name: str) -> Optional[Runbook]:
    """Return the named runbook, or ``None`` when it is not registered."""

    return _RUNBOOKS.get(name)


def reset() -> None:
    """Restore the built-in catalog, discarding any local registrations."""

    _RUNBOOKS.clear()
    _register_defaults()


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _looks_anomaly(evidence: dict) -> bool:
    """True when the evidence itself describes a cost anomaly."""

    return (
        any(key in evidence for key in ('delta_pct', 'expected', 'actual'))
        or _norm(evidence.get('intent') or evidence.get('kind')) == 'cost_anomaly'
        or 'anomaly' in _norm(evidence.get('id'))
    )


def _looks_recommendation(evidence: dict) -> bool:
    """True when the evidence itself describes a savings recommendation."""

    return (
        any(key in evidence for key in (
            'savings_usd', 'projected_monthly_usd', 'current_monthly_usd'
        ))
        or _norm(
            evidence.get('intent') or evidence.get('kind') or evidence.get('type')
        ) in ('savings', 'rightsizing')
    )


def _trigger_matches(trigger: Any, evidence: dict, source: str) -> bool:
    if not isinstance(trigger, dict) or not evidence:
        return False

    rule = _text(trigger.get('rule'))
    if rule:
        actual = _text(evidence.get('rule') or evidence.get('type'))
        if _rule_matches(rule, actual):
            return True

    severity = _text(trigger.get('severity'))
    if severity and _norm(evidence.get('severity')) == _norm(severity):
        return True

    intent = _norm(trigger.get('intent'))
    if intent:
        actual_intent = _norm(
            evidence.get('intent') or evidence.get('kind')
        )
        if actual_intent and actual_intent == intent:
            return True
        # Evidence from these buckets carries an implicit intent, but only
        # when its own fields look like that kind of evidence.
        if source == 'anomaly' and intent == 'cost_anomaly' and _looks_anomaly(evidence):
            return True
        if (
            source == 'recommendation'
            and intent in ('savings', 'rightsizing')
            and _looks_recommendation(evidence)
        ):
            return True
    return False


def match_runbooks(findings=None, anomalies=None, recommendations=None) -> list[dict]:
    """Match offline evidence to runbooks without proposing any action."""

    buckets = (
        ('finding', findings),
        ('anomaly', anomalies),
        ('recommendation', recommendations),
    )
    results: list[dict] = []
    seen: set[str] = set()
    for name in sorted(_RUNBOOKS):
        runbook = _RUNBOOKS[name]
        for source, raw in buckets:
            for item in _values(raw):
                evidence = _as_dict(item)
                if not evidence:
                    continue
                if not any(
                    _trigger_matches(trigger, evidence, source)
                    for trigger in runbook.triggers
                ):
                    continue
                identity = f'{name}:{_identity(evidence, source)}'
                if identity in seen:
                    continue
                seen.add(identity)
                results.append({
                    'runbook': runbook.to_dict(),
                    'evidence': evidence,
                    'matched': True,
                })
    return results


# ---------------------------------------------------------------------------
# Proposals (never executed)
# ---------------------------------------------------------------------------

def _bucket_for(evidence: dict) -> str:
    intent = _norm(evidence.get('intent') or evidence.get('type') or evidence.get('kind'))
    if intent == 'cost_anomaly' or any(
        key in evidence for key in ('delta_pct', 'expected', 'actual')
    ):
        return 'anomalies'
    if intent in ('savings', 'rightsizing') or any(
        key in evidence for key in ('savings_usd', 'projected_monthly_usd',
                                    'current_monthly_usd')
    ):
        return 'recommendations'
    return 'findings'


def _reason(runbook: Runbook, evidence: dict) -> str:
    parts = [f'runbook {runbook.name}']
    rule = _text(evidence.get('rule'))
    severity = _text(evidence.get('severity'))
    resource = _text(
        evidence.get('resource_id') or evidence.get('resource_name')
        or evidence.get('id') or evidence.get('name')
    )
    if rule:
        parts.append(f'rule {rule}')
    if severity:
        parts.append(f'severity {severity}')
    if resource:
        parts.append(f'resource {resource}')
    return '; '.join(parts)


def _resources_from_evidence(evidence: dict, tenant: str) -> list[dict]:
    resource_id = _text(
        evidence.get('resource_id') or evidence.get('id')
        or evidence.get('resource_name') or evidence.get('name')
    )
    if not resource_id:
        return []
    nested = _as_dict(evidence.get('evidence'))
    resource_type = _text(
        evidence.get('resource_type') or nested.get('type') or nested.get('resource_type')
    )
    return [{
        'id': resource_id,
        'name': _text(evidence.get('resource_name') or evidence.get('name')) or resource_id,
        'type': resource_type or 'unknown',
        'tenant': tenant,
    }]


def _choose_runbook(evidence: dict) -> Runbook:
    explicit = evidence.get('runbook')
    if explicit is not None:
        if isinstance(explicit, Runbook):
            return explicit
        name = _text(
            explicit.get('name') if isinstance(explicit, dict) else explicit
        )
        runbook = get_runbook(name)
        if runbook is None:
            raise RunbookError(f'unknown runbook: {name!r}')
        return runbook

    preferred = _bucket_for(evidence)
    matches = match_runbooks(**{preferred: [evidence]})
    if not matches:
        for bucket in ('findings', 'recommendations', 'anomalies'):
            if bucket == preferred:
                continue
            matches = match_runbooks(**{bucket: [evidence]})
            if matches:
                break
    if not matches:
        severity = _norm(evidence.get('severity'))
        if severity:
            for runbook in list_runbooks():
                if _norm(runbook['severity']) == severity:
                    return get_runbook(runbook['name'])
        raise RunbookError('no runbook matches the supplied evidence')
    return get_runbook(matches[0]['runbook']['name'])


def propose_remediation(evidence: dict, tenant: str) -> dict:
    """Return an unexecuted, approval-gated plan for ``tenant``'s evidence."""

    raw = _as_dict(evidence)
    runbook = _choose_runbook(raw)
    reason = _reason(runbook, raw)
    resources = _resources_from_evidence(raw, tenant)

    steps = []
    for template in runbook.workflow_template.get('steps', []):
        step = copy.deepcopy(template) if isinstance(template, dict) else {}
        payload = step.get('payload') if isinstance(step.get('payload'), dict) else {}
        payload = copy.deepcopy(payload)
        payload.update({'reason': reason, 'tenant': tenant, 'evidence': copy.deepcopy(raw)})
        if step.get('kind') == 'cost_estimate':
            payload['resources'] = copy.deepcopy(resources)
        step['payload'] = payload
        rollback = step.get('rollback_payload')
        if isinstance(rollback, dict) and rollback:
            rollback = copy.deepcopy(rollback)
            rollback.update({'reason': reason, 'tenant': tenant})
            step['rollback_payload'] = rollback
        step['read_only'] = True
        steps.append(step)

    cost_preview = estimates.estimate_job('diagnostic', {'reason': reason})
    context = {
        'tenant': tenant,
        'runbook': runbook.name,
        'reason': reason,
        'evidence': copy.deepcopy(raw),
    }
    return {
        'runbook': runbook.to_dict(),
        'workflow': {
            'name': runbook.workflow_template.get('name') or f'runbook-{runbook.name}',
            'steps': steps,
            'context': context,
        },
        'cost_preview': cost_preview,
        'approval_required': True,
        'executed': False,
        'tenant': tenant,
    }


__all__ = [
    'OFFLINE_KINDS',
    'Runbook',
    'RunbookError',
    'get_runbook',
    'list_runbooks',
    'match_runbooks',
    'propose_remediation',
    'register_runbook',
    'reset',
]
