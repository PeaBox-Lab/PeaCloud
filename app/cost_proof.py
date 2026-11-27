"""Phase 14 cost reconciliation and delivery proof.

This module turns *operator-supplied* FOCUS exports into reproducible variance
reports and stores delivery evidence for guarded preview environments. It is
offline: no cloud API, network call or credential access happens here.

Honesty boundaries:
- Cost numbers come only from the supplied export. Nothing is fabricated.
- Expected values come from an operator-supplied plan or the documented local
  rate card; the source is always recorded in the report.
- Savings are never asserted unless an operator supplies a verified figure
  together with the reconciliation report it is based on.
- Rightsizing acceptance only creates a change plan. It never approves or
  executes anything, and only AWS tag acceptance is available in this build.
- Preview teardown verification is based on observed states supplied by the
  operator or a read-only inventory check; Phase 13 has no delete action.
"""

from __future__ import annotations

import copy
import hashlib
from datetime import date
import hmac
import json
import math
import os
import re
import threading
import time
from typing import Any, Iterable, Optional
from uuid import uuid4

from app import apply as apply_module
from app import cost as cost_module
from app import inventory, persistence, provider_apply, rightsizing

FORMAT = 'peacloud-cost-proof-v1'
APPROVAL_ENV = 'PEACLOUD_APPROVAL_SECRET'
PREVIEW_MAX_SECONDS = 600
STORE_ENV = 'PEACLOUD_COST_PROOF_FILE'
MAX_ROWS = 100_000
DEFAULT_VARIANCE_THRESHOLD = 10.0
COST_BASES = ('billed', 'effective')
_SENSITIVE = ('token', 'secret', 'password', 'key', 'credential')
_KEEP = frozenset({'idempotency_key'})
_REDACTED = '[redacted]'
_TEARDOWN_STATES = frozenset({'stopped', 'terminated', 'deleted', 'absent'})

_lock = threading.RLock()
_reconciliations: dict[str, list[dict]] = {}
_previews: dict[str, list[dict]] = {}
_case_studies: dict[str, list[dict]] = {}
_store = persistence.JsonStore(STORE_ENV, 'cost_proof')
_loaded = False


def _load_persisted() -> None:
    """Load operator-configured durable state once per process."""

    global _loaded
    if _loaded or not _store.path:
        return
    for tenant in _store.tenants():
        values = _store.read(tenant) or {}
        _reconciliations[tenant] = copy.deepcopy(values.get('reconciliations') or [])
        _previews[tenant] = copy.deepcopy(values.get('previews') or [])
        _case_studies[tenant] = copy.deepcopy(values.get('case_studies') or [])
    _loaded = True


def _persist(tenant: str) -> None:
    if not _store.path:
        return
    _store.replace(tenant, {
        'reconciliations': copy.deepcopy(_reconciliations.get(tenant, [])),
        'previews': copy.deepcopy(_previews.get(tenant, [])),
        'case_studies': copy.deepcopy(_case_studies.get(tenant, [])),
    })


class CostProofError(Exception):
    """Invalid cost-proof input or a failed proof gate."""

    def __init__(self, message: Any, status: int = 400):
        super().__init__(str(message))
        self.status = int(status)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def _require_tenant(tenant: Any) -> str:
    if not isinstance(tenant, str) or not tenant.strip():
        raise CostProofError('tenant must be a non-empty string')
    return tenant.strip()


def _fold(name: Any) -> str:
    return re.sub(r'[^a-z0-9]', '', str(name or '').lower())


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _REDACTED if (
                str(key).lower() not in _KEEP
                and any(word in str(key).lower() for word in _SENSITIVE)
            ) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _secret() -> Optional[bytes]:
    configured = str(os.getenv(APPROVAL_ENV) or '').strip()
    return configured.encode('utf-8') if configured else None


def _attest(payload: dict) -> dict:
    content_hash = hashlib.sha256(_canonical(payload).encode('utf-8')).hexdigest()
    secret = _secret()
    if secret is None:
        return {
            'content_hash': content_hash,
            'attestation': None,
            'attestation_note': 'deployment-local approval secret not configured',
        }
    signature = hmac.new(secret, _canonical(payload).encode('utf-8'), hashlib.sha256).hexdigest()
    return {
        'content_hash': content_hash,
        'attestation': signature,
        'attestation_note': 'deployment-local HMAC integrity hint; not a signed software release',
    }


def _hash_rows(rows: Any) -> str:
    return hashlib.sha256(_canonical(rows).encode('utf-8')).hexdigest()


def _period(source_meta: dict) -> dict:
    """Require and describe the export period for honest proration."""

    try:
        start = date.fromisoformat(source_meta['period_start'])
        end = date.fromisoformat(source_meta['period_end'])
    except (TypeError, ValueError):
        raise CostProofError(
            'source.period_start and source.period_end are required ISO dates '
            '(YYYY-MM-DD) so monthly expected values can be prorated'
        ) from None
    days = (end - start).days + 1
    if days <= 0:
        raise CostProofError('period_end must be on or after period_start')
    return {
        'start': start.isoformat(),
        'end': end.isoformat(),
        'days': days,
        'proration_basis_days': 30,
        'factor': round(days / 30.0, 8),
        'note': 'Expected monthly values are prorated linearly to the export period.',
    }


def _valid_source(source: Any) -> dict:
    if source is None:
        source = {}
    if not isinstance(source, dict):
        raise CostProofError('source must be a mapping')
    name = str(source.get('name') or 'operator-export').strip()
    return _redact({
        'name': name,
        'period_start': str(source.get('period_start') or ''),
        'period_end': str(source.get('period_end') or ''),
        'currency': str(source.get('currency') or ''),
        'path': str(source.get('path') or ''),
    })


# ---------------------------------------------------------------------------
# FOCUS ingestion and reconciliation
# ---------------------------------------------------------------------------

def parse_focus(rows: Any) -> list[dict]:
    """Validate a list of FOCUS-like rows and return normalized raw rows."""

    if isinstance(rows, dict):
        rows = rows.get('rows')
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Iterable):
        raise CostProofError('rows must be a list of FOCUS mappings')
    materialized = list(rows)
    if not materialized:
        raise CostProofError('a FOCUS export must contain at least one row')
    if len(materialized) > MAX_ROWS:
        raise CostProofError(f'FOCUS export exceeds {MAX_ROWS} rows')
    normalized: list[dict] = []
    cost_keys = {_fold('BilledCost'), _fold('EffectiveCost'), _fold('PreTaxCost'), _fold('Cost')}
    for index, row in enumerate(materialized):
        if not isinstance(row, dict):
            raise CostProofError(f'row {index} must be a mapping')
        folded = {_fold(key) for key in row}
        if not folded & cost_keys:
            raise CostProofError(f'row {index} has no FOCUS cost column')
        normalized.append({str(key): value for key, value in row.items()})
    return normalized


def _expected_from_inventory(tenant: str) -> tuple[dict[str, float], dict]:
    """Derive monthly estimates from the documented offline rate card."""

    expected: dict[str, float] = {}
    try:
        resources = inventory.resource_dicts(tenant)
        recommendations = rightsizing.evaluate(resources, tenant)
    except Exception as exc:
        raise CostProofError(
            f'could not build rate-card estimates: {exc}'
        ) from exc
    for recommendation in recommendations:
        key = str(recommendation.resource_id or recommendation.resource_name)
        current = float(recommendation.current_monthly_usd or 0.0)
        expected[key] = max(expected.get(key, 0.0), current)
    for resource in resources:
        key = str(resource.get('id') or resource.get('name') or '')
        if not key or key in expected:
            continue
        rate = rightsizing._rate(resource.get('type'))  # documented local rate card
        if rate is not None:
            expected[key] = float(rate)
    return expected, {
        'source': 'rightsizing-rate-card',
        'resource_count': len(resources),
        'note': 'Illustrative local rate card, not a cloud price list or a savings claim.',
    }


def _expected_mapping(expected: Any, tenant: str) -> tuple[dict[str, float], dict]:
    if expected is None:
        return _expected_from_inventory(tenant)
    if not isinstance(expected, dict):
        raise CostProofError('expected must be a mapping of resource id to monthly USD')
    result: dict[str, float] = {}
    for key, value in expected.items():
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise CostProofError(f'invalid expected cost for {key!r}') from None
        result[str(key)] = number
    return result, {
        'source': 'operator-supplied',
        'resource_count': len(result),
        'note': 'Values were supplied by the operator; PeaCloud did not invent them.',
    }


def _money(value: float) -> float:
    return round(float(value), 4)


def _variance(actual: float, expected: float) -> tuple[float, Optional[float]]:
    delta = actual - expected
    pct = (delta / expected * 100.0) if expected else None
    return _money(delta), round(pct, 4) if pct is not None else None


def reconcile_focus(
    tenant: Any,
    rows: Any,
    source: Any = None,
    cost_basis: str = 'billed',
    threshold_pct: float = DEFAULT_VARIANCE_THRESHOLD,
    expected: Optional[dict] = None,
) -> dict:
    """Reconcile a real FOCUS export and store a hash-addressed variance report."""

    name = _require_tenant(tenant)
    _load_persisted()
    basis = str(cost_basis or 'billed').strip().lower()
    if basis not in COST_BASES:
        raise CostProofError(f'cost_basis must be one of {COST_BASES}')
    try:
        threshold = float(threshold_pct)
    except (TypeError, ValueError):
        raise CostProofError('threshold_pct must be a number') from None
    if not math.isfinite(threshold) or threshold < 0:
        raise CostProofError('threshold_pct must be a finite non-negative number')

    raw_rows = parse_focus(rows)
    source_meta = _valid_source(source)
    period = _period(source_meta)
    declared_currency = str(source_meta.get('currency') or '').strip().upper()
    source_meta['row_count'] = len(raw_rows)
    source_meta['content_sha256'] = _hash_rows(raw_rows)

    expected_map, expected_meta = _expected_mapping(expected, name)
    expected_meta['proration'] = period
    factor = period['factor']
    expected_map = {key: value * factor for key, value in expected_map.items()}

    actual_by_resource: dict[str, float] = {}
    unmatched: list[str] = []
    currencies: set[str] = set()
    for index, raw in enumerate(raw_rows):
        try:
            record = cost_module.normalize_focus_row(raw)
        except cost_module.CostError as exc:
            raise CostProofError(f'row {index}: {exc}') from exc
        currency = str(record.currency or '').strip().upper()
        if currency:
            currencies.add(currency)
        if len(currencies) > 1:
            raise CostProofError(
                'FOCUS export mixes currencies; normalize the export before reconciling'
            )
        key = record.resource_id if record.resource_id != 'unknown' else record.service
        if key == 'unknown':
            raise CostProofError(f'row {index} has no resource id or service')
        amount = record.billed_cost if basis == 'billed' else record.effective_cost
        actual_by_resource[key] = actual_by_resource.get(key, 0.0) + amount
        if key not in expected_map:
            unmatched.append(key)

    groups: list[dict] = []
    for key in sorted(actual_by_resource):
        actual = actual_by_resource[key]
        estimate = expected_map.get(key, 0.0)
        variance, variance_pct = _variance(actual, estimate)
        groups.append({
            'resource_id': key,
            'actual_usd': _money(actual),
            'expected_usd': _money(estimate),
            'variance_usd': variance,
            'variance_pct': variance_pct,
            'matched': key in expected_map,
        })

    actual_total = sum(actual_by_resource.values())
    expected_total = sum(
        expected_map.get(key, 0.0) for key in actual_by_resource
    )
    total_variance, total_pct = _variance(actual_total, expected_total)
    reasons: list[str] = []
    if total_pct is not None and abs(total_pct) > threshold:
        reasons.append(f'total variance {total_pct}% exceeds threshold {threshold}%')
    if unmatched:
        reasons.append(f'{len(set(unmatched))} export resource(s) had no expected value')

    if currencies:
        detected = sorted(currencies)[0]
        source_meta['currency'] = detected
        if declared_currency and declared_currency != detected:
            raise CostProofError('source.currency does not match the export currency')

    document = {
        'format': FORMAT,
        'tenant': name,
        'source': source_meta,
        'period': period,
        'cost_basis': basis,
        'threshold_pct': threshold,
        'expected': expected_meta,
        'groups': groups,
        'totals': {
            'actual_usd': _money(actual_total),
            'expected_usd': _money(expected_total),
            'variance_usd': total_variance,
            'variance_pct': total_pct,
        },
        'gate': {
            'passed': not reasons,
            'threshold_pct': threshold,
            'reasons': reasons,
            'unmatched_resources': sorted(set(unmatched)),
        },
    }
    evidence = _attest(document)
    report = {
        'id': uuid4().hex,
        **document,
        'evidence': evidence,
        'created_at': time.time(),
        'read_only': True,
    }
    with _lock:
        _reconciliations.setdefault(name, []).append(report)
        _persist(name)
    return copy.deepcopy(report)


def reconciliations(tenant: Any) -> list[dict]:
    name = _require_tenant(tenant)
    _load_persisted()
    with _lock:
        return copy.deepcopy(_reconciliations.get(name, []))


def get_reconciliation(tenant: Any, report_id: str) -> dict:
    for report in reconciliations(tenant):
        if report['id'] == report_id:
            return report
    raise CostProofError(f'reconciliation not found: {report_id}', 404)


# ---------------------------------------------------------------------------
# Rightsizing acceptance handoff
# ---------------------------------------------------------------------------

def accept_rightsizing(
    tenant: Any,
    recommendation_id: str,
    idempotency_key: str,
) -> dict:
    """Create (but never approve or execute) a guarded acceptance change plan."""

    name = _require_tenant(tenant)
    rid = str(recommendation_id or '').strip()
    key = str(idempotency_key or '').strip()
    if not rid:
        raise CostProofError('recommendation_id is required')
    if not key:
        raise CostProofError('idempotency_key is required')

    match = None
    for item in rightsizing.recommendation_store.for_tenant(name):
        if item.get('id') == rid:
            match = item
            break
    if match is None:
        raise CostProofError(f'recommendation not found: {rid}', 404)

    provider = str(match.get('provider') or '').strip().lower()
    if provider != 'aws':
        raise CostProofError(
            'rightsizing acceptance tags are supported only for AWS in this build',
            403,
        )

    evidence = match.get('evidence') or {}
    prior_tags = evidence.get('tags') if isinstance(evidence.get('tags'), dict) else {}
    tags = {
        'peacloud:rightsizing': 'accepted',
        'peacloud:recommendation': rid,
    }
    payload: dict[str, Any] = {'action': 'tag_resource', 'tags': tags}
    region = evidence.get('region')
    if region:
        payload['region'] = str(region)
    step = {
        'id': f'accept-{rid}'.replace(':', '-')[:64],
        'kind': 'tag_resource',
        'target': str(match.get('resource_id') or ''),
        'payload': payload,
        'rollback_payload': {'tags': copy.deepcopy(prior_tags) or {'peacloud:rightsizing': 'pending'}},
    }
    plan = apply_module.create_plan(
        name,
        f'rightsizing-accept-{rid}',
        [step],
        {
            'idempotency_key': key,
            'origin': 'rightsizing-acceptance',
            'recommendation_id': rid,
            'acceptance_only': True,
        },
    )
    return {
        'plan': plan.to_dict(),
        'acceptance_only': True,
        'resize_execution_supported': False,
        'recommendation': match,
        'next_steps': [
            'Issue an approval token with POST /api/apply/approvals.',
            'Approve with confirm=true via POST /api/apply/plans/{id}/approve.',
            'Execute with adapter provider-aws via POST /api/apply/plans/{id}/execute.',
            'Resize actions remain blocked by the Phase 13 capability matrix.',
        ],
        'read_only': True,
    }


# ---------------------------------------------------------------------------
# Preview environment delivery proof
# ---------------------------------------------------------------------------

def _preview_capability(provider: Any, kind: Any) -> bool:
    name = str(provider or '').strip().lower()
    action = str(kind or '').strip().lower()
    return action in apply_module.STEP_KINDS and bool(
        provider_apply.CAPABILITIES.get(name, {}).get(action, {}).get('supported')
    )


def plan_preview(
    tenant: Any,
    name: str,
    resources: Any,
    idempotency_key: str,
    max_monthly_usd: float,
    ttl_seconds: int = PREVIEW_MAX_SECONDS,
) -> dict:
    """Create a guarded, time-bounded preview plan with explicit guardrails."""

    owner = _require_tenant(tenant)
    _load_persisted()
    title = str(name or '').strip()
    if not title:
        raise CostProofError('name is required')
    key = str(idempotency_key or '').strip()
    if not key:
        raise CostProofError('idempotency_key is required')
    try:
        cap = float(max_monthly_usd)
    except (TypeError, ValueError):
        raise CostProofError('max_monthly_usd must be a number') from None
    if not math.isfinite(cap) or cap <= 0:
        raise CostProofError('max_monthly_usd must be a finite positive number')
    try:
        ttl = int(ttl_seconds)
    except (TypeError, ValueError):
        raise CostProofError('ttl_seconds must be an integer') from None
    if ttl <= 0 or ttl > PREVIEW_MAX_SECONDS:
        raise CostProofError(f'ttl_seconds must be between 1 and {PREVIEW_MAX_SECONDS}')
    if not isinstance(resources, list) or not resources:
        raise CostProofError('resources must be a non-empty list')

    steps: list[dict] = []
    resource_ids: list[str] = []
    for index, resource in enumerate(resources):
        if not isinstance(resource, dict):
            raise CostProofError(f'resource {index} must be a mapping')
        target = str(resource.get('id') or resource.get('target') or '').strip()
        kind = str(resource.get('kind') or '').strip().lower()
        provider = str(resource.get('provider') or '').strip().lower()
        if not target or not _preview_capability(provider, kind):
            raise CostProofError(
                f'resource {index} uses an unsupported preview action '
                f'({provider}/{kind or "missing"})'
            )
        tags = resource.get('tags') if isinstance(resource.get('tags'), dict) else {}
        required = {'peacloud:preview': 'true', 'peacloud:owner': title}
        for tag, value in required.items():
            if str(tags.get(tag, '')).strip().lower() != value.strip().lower():
                raise CostProofError(f'resource {index} is missing required tag {tag}={value}')
        payload = {'action': kind, 'tags': dict(tags)}
        if kind in {'start', 'stop'}:
            for field in ('region', 'project', 'zone', 'subscription_id', 'resource_group'):
                if resource.get(field) is not None:
                    payload[field] = resource[field]
        steps.append({
            'id': f'preview-{index + 1}',
            'kind': kind,
            'target': target,
            'payload': payload,
            'rollback_payload': {'tags': dict(tags)},
        })
        resource_ids.append(target)

    plan = apply_module.create_plan(
        owner,
        f'preview-{title}',
        steps,
        {
            'idempotency_key': key,
            'origin': 'preview-environment',
            'preview_name': title,
            'ttl_seconds': ttl,
        },
    )
    proof_id = uuid4().hex
    proof = {
        'id': proof_id,
        'tenant': owner,
        'name': title,
        'plan_id': plan.id,
        'resource_ids': resource_ids,
        'started_at': time.time(),
        'status': 'planned',
        'budget_seconds': PREVIEW_MAX_SECONDS,
        'guardrails': {
            'ttl_seconds': ttl,
            'max_monthly_usd': _money(cap),
            'required_tags': ['peacloud:preview=true', f'peacloud:owner={title}'],
            'supported_actions_only': True,
        },
        'read_only': True,
    }
    with _lock:
        _previews.setdefault(owner, []).append(proof)
        _persist(owner)
    return {
        'proof': copy.deepcopy(proof),
        'plan': plan.to_dict(),
        'note': 'Plan only. Approval, guarded apply and teardown verification are separate steps.',
    }


def get_preview(tenant: Any, proof_id: str) -> dict:
    for proof in previews(tenant):
        if proof['id'] == proof_id:
            return proof
    raise CostProofError(f'preview proof not found: {proof_id}', 404)


def previews(tenant: Any) -> list[dict]:
    name = _require_tenant(tenant)
    _load_persisted()
    with _lock:
        return copy.deepcopy(_previews.get(name, []))


def verify_preview(
    tenant: Any,
    proof_id: str,
    observed_states: Any,
) -> dict:
    """Verify delivery time and teardown using operator-supplied observations."""

    name = _require_tenant(tenant)
    proof = get_preview(name, proof_id)
    if not isinstance(observed_states, dict):
        raise CostProofError('observed_states must be a mapping of resource id to state')
    missing = [rid for rid in proof['resource_ids'] if rid not in observed_states]
    if missing:
        raise CostProofError(f'no observed state for: {", ".join(sorted(missing))}')

    states = {
        rid: str(observed_states[rid]).strip().lower()
        for rid in proof['resource_ids']
    }
    teardown_verified = all(state in _TEARDOWN_STATES for state in states.values())
    duration = max(0.0, time.time() - float(proof['started_at']))
    delivered_in_time = duration <= float(proof['budget_seconds'])
    document = {
        'format': FORMAT,
        'tenant': name,
        'proof_id': proof_id,
        'plan_id': proof['plan_id'],
        'resource_ids': proof['resource_ids'],
        'observed_states': states,
        'duration_seconds': round(duration, 3),
        'budget_seconds': proof['budget_seconds'],
        'delivered_in_time': delivered_in_time,
        'teardown_verified': teardown_verified,
        'teardown_kind': 'stopped-or-absent',
    }
    passed = delivered_in_time and teardown_verified
    document['passed'] = passed
    document['evidence'] = _attest(document)
    result = {**proof, **document, 'status': 'verified' if passed else 'failed'}
    with _lock:
        for index, existing in enumerate(_previews.get(name, [])):
            if existing['id'] == proof_id:
                _previews[name][index] = result
        _persist(name)
    return copy.deepcopy(result)


# ---------------------------------------------------------------------------
# Reproducible case study
# ---------------------------------------------------------------------------

def build_case_study(
    tenant: Any,
    reconciliation_id: str,
    assumptions: Any = None,
    verified_savings_usd: Any = None,
) -> dict:
    """Publish a case study only from a real, stored reconciliation report."""

    name = _require_tenant(tenant)
    _load_persisted()
    report = get_reconciliation(name, reconciliation_id)
    if assumptions is None:
        assumptions = []
    if isinstance(assumptions, str) or not isinstance(assumptions, Iterable):
        raise CostProofError('assumptions must be a list of strings')
    assumption_list = [str(item).strip() for item in assumptions if str(item).strip()]
    if not assumption_list:
        raise CostProofError('at least one assumption is required')

    savings: Optional[float] = None
    if verified_savings_usd is not None:
        try:
            savings = float(verified_savings_usd)
        except (TypeError, ValueError):
            raise CostProofError('verified_savings_usd must be a number') from None

    document = {
        'format': FORMAT,
        'tenant': name,
        'reconciliation_id': report['id'],
        'inputs': {
            'source': report['source'],
            'cost_basis': report['cost_basis'],
            'expected': report['expected'],
            'totals': report['totals'],
        },
        'assumptions': assumption_list,
        'verified_savings_usd': savings,
        'savings_claim_status': 'verified-by-operator' if savings is not None else 'unclaimed',
        'reproduction': [
            'Export FOCUS rows from the billing account named in inputs.source.',
            'Run `pea cost-reconcile --file <export> --format csv --period-start <start> --period-end <end>` with the same cost basis.',
            'Compare the report content_hash and totals shown above.',
        ],
    }
    document['evidence'] = _attest(document)
    study = {
        'id': uuid4().hex,
        **document,
        'created_at': time.time(),
        'read_only': True,
    }
    with _lock:
        _case_studies.setdefault(name, []).append(study)
        _persist(name)
    return copy.deepcopy(study)


def case_studies(tenant: Any) -> list[dict]:
    name = _require_tenant(tenant)
    _load_persisted()
    with _lock:
        return copy.deepcopy(_case_studies.get(name, []))


def evidence_snapshot(tenant: Any) -> dict:
    """Detached proof data for the evidence pack's ``cost_proof`` section."""

    return _redact({
        'reconciliations': reconciliations(tenant),
        'previews': previews(tenant),
        'case_studies': case_studies(tenant),
        'format': FORMAT,
        'note': 'Numbers come only from operator-supplied exports and observations.',
    })


def export_bundle(tenant: Any) -> dict:
    """Export all durable cost-proof records for one tenant."""

    name = _require_tenant(tenant)
    document = {
        'format': FORMAT,
        'tenant': name,
        'reconciliations': reconciliations(name),
        'previews': previews(name),
        'case_studies': case_studies(name),
    }
    return {
        **document,
        'content_hash': hashlib.sha256(_canonical(document).encode('utf-8')).hexdigest(),
        'read_only': True,
    }


def apply_retention(tenant: Any, retention_days: float) -> dict:
    """Drop records older than ``retention_days``. Explicit and audited only."""

    name = _require_tenant(tenant)
    _load_persisted()
    try:
        days = float(retention_days)
    except (TypeError, ValueError):
        raise CostProofError('retention_days must be a number') from None
    if not math.isfinite(days) or days <= 0:
        raise CostProofError('retention_days must be a finite positive number')
    cutoff = time.time() - days * 86400.0

    def keep(item: dict) -> bool:
        return float(item.get('created_at') or item.get('started_at') or 0.0) >= cutoff

    with _lock:
        counts = {
            'reconciliations': len(_reconciliations.get(name, [])),
            'previews': len(_previews.get(name, [])),
            'case_studies': len(_case_studies.get(name, [])),
        }
        _reconciliations[name] = [
            item for item in _reconciliations.get(name, []) if keep(item)
        ]
        _previews[name] = [item for item in _previews.get(name, []) if keep(item)]
        _case_studies[name] = [
            item for item in _case_studies.get(name, []) if keep(item)
        ]
        _persist(name)
    removed = {
        key: counts[key] - len({
            'reconciliations': _reconciliations[name],
            'previews': _previews[name],
            'case_studies': _case_studies[name],
        }[key])
        for key in counts
    }
    return {
        'tenant': name,
        'retention_days': days,
        'removed': removed,
        'note': 'Explicit retention only; no background cleanup runs.',
    }


def purge(tenant: Any) -> None:
    name = _require_tenant(tenant)
    with _lock:
        _reconciliations.pop(name, None)
        _previews.pop(name, None)
        _case_studies.pop(name, None)
        if _store.path:
            _store.delete(name)


def reset() -> None:
    global _loaded
    with _lock:
        _reconciliations.clear()
        _previews.clear()
        _case_studies.clear()
        if _store.path:
            _store.reset()
        _loaded = False


__all__ = [
    'APPROVAL_ENV', 'COST_BASES', 'DEFAULT_VARIANCE_THRESHOLD', 'FORMAT',
    'MAX_ROWS', 'PREVIEW_MAX_SECONDS', 'STORE_ENV', 'CostProofError',
    'accept_rightsizing', 'apply_retention', 'build_case_study', 'case_studies',
    'evidence_snapshot', 'export_bundle', 'get_preview', 'get_reconciliation',
    'parse_focus', 'previews', 'purge', 'reconcile_focus', 'reconciliations',
    'reset', 'verify_preview',
]
