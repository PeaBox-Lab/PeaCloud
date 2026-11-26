"""Guarded plan -> approve -> apply pipeline for PeaCloud.

Everything in this module is offline.  Plans are in-memory and tenant scoped,
approval uses the HMAC tokens owned by :mod:`app.mcp` (there is no second
secret), and the default adapter is a deterministic dry run.  Mutating adapters
are inert unless ``PEACLOUD_ALLOW_APPLY`` is explicitly enabled, and the
built-in ``provider-stub`` adapter never contacts a provider in this build.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from uuid import uuid4

from app import mcp

TRUE_VALUES = frozenset({'1', 'true', 'yes', 'on'})
ALLOW_APPLY_ENV = 'PEACLOUD_ALLOW_APPLY'

# Allowlisted mutation kinds and their risk.  Anything else is rejected when a
# plan is created.
STEP_KINDS: dict[str, str] = {
    'tag_resource': 'low',
    'set_property': 'medium',
    'start': 'medium',
    'stop': 'medium',
    'resize': 'high',
    'scale': 'high',
    'delete': 'critical',
}

_HIGH_RISKS = frozenset({'high', 'critical'})


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class ApplyError(Exception):
    """Base error for invalid plans, approvals and execution."""


class ApplyApprovalRequired(ApplyError):
    """A guarded apply needs a valid approval token.

    ``requirements`` mirrors the public requirements reported by
    :class:`app.mcp.ApprovalRequired`.
    """

    def __init__(self, message: Any = 'approval required', requirements=None) -> None:
        if isinstance(message, dict) and requirements is None:
            requirements, message = message, 'approval required'
        elif isinstance(message, dict) and isinstance(requirements, str):
            message, requirements = requirements, message
        super().__init__(message)
        supplied = requirements if isinstance(requirements, dict) else {}
        self.requirements = {
            'tool': supplied.get('tool'),
            'arguments_hash': supplied.get('arguments_hash'),
            'expires_at': supplied.get('expires_at'),
        }


class AdapterError(ApplyError):
    """An adapter could not be resolved or refused an operation."""


class PlanNotFound(ApplyError):
    """No plan with that id exists for the requested tenant."""


# ---------------------------------------------------------------------------
# Plan objects
# ---------------------------------------------------------------------------

@dataclass
class Step:
    """One allowlisted, potentially reversible mutation."""

    id: str
    kind: str
    target: str
    payload: dict = field(default_factory=dict)
    risk: str = field(init=False, default='')
    reversible: bool = True
    rollback_payload: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.risk = STEP_KINDS.get(self.kind, '')
        self.payload = copy.deepcopy(self.payload) if isinstance(self.payload, dict) else self.payload
        self.rollback_payload = (
            copy.deepcopy(self.rollback_payload)
            if isinstance(self.rollback_payload, dict)
            else self.rollback_payload
        )

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy of the step."""
        return {
            'id': self.id,
            'kind': self.kind,
            'target': self.target,
            'payload': copy.deepcopy(self.payload),
            'risk': self.risk,
            'reversible': bool(self.reversible),
            'rollback_payload': copy.deepcopy(self.rollback_payload),
        }


@dataclass
class ChangePlan:
    """A validated change plan together with its approval and result state."""

    id: str
    tenant: str
    name: str
    steps: list[Step]
    context: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    status: str = 'planned'
    result: Optional[dict] = None
    approval: Optional[dict] = None

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy, detached from the stored object."""
        return {
            'id': self.id,
            'tenant': self.tenant,
            'name': self.name,
            'steps': [step.to_dict() for step in self.steps],
            'context': copy.deepcopy(self.context),
            'created_at': self.created_at,
            'status': self.status,
            'result': copy.deepcopy(self.result),
            'approval': copy.deepcopy(self.approval),
        }


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

class ApplyAdapter(ABC):
    """Interface for previewing, applying and rolling back plan steps."""

    name: str = ''
    mutating: bool = False

    @abstractmethod
    def preview(self, step: Step, tenant: str, context: dict) -> dict:
        """Describe what would happen without changing anything."""

    @abstractmethod
    def apply(self, step: Step, tenant: str, context: dict) -> dict:
        """Perform (or simulate) one step."""

    @abstractmethod
    def rollback(self, step: Step, tenant: str, context: dict) -> dict:
        """Compensate one previously applied step."""


def _result(adapter: str, operation: str, step: Step, tenant: str, **extra) -> dict:
    """Build a deterministic, JSON-friendly adapter result."""
    record = {
        'adapter': adapter,
        'operation': operation,
        'step_id': step.id,
        'kind': step.kind,
        'target': step.target,
        'tenant': tenant,
        'payload': copy.deepcopy(step.payload),
    }
    record.update(extra)
    return record


class DryRunAdapter(ApplyAdapter):
    """Default adapter: returns simulated results and changes nothing."""

    name = 'dry-run'
    mutating = False

    def preview(self, step: Step, tenant: str, context: dict) -> dict:
        return _result(
            self.name, 'preview', step, tenant,
            applied=False, simulated=True,
            description=f'would {step.kind} {step.target}',
        )

    def apply(self, step: Step, tenant: str, context: dict) -> dict:
        return _result(
            self.name, 'apply', step, tenant,
            applied=False, simulated=True,
            description=f'simulated {step.kind} {step.target}',
        )

    def rollback(self, step: Step, tenant: str, context: dict) -> dict:
        return _result(
            self.name, 'rollback', step, tenant,
            applied=False, simulated=True, rolled_back=False,
            description=f'simulated rollback of {step.kind} {step.target}',
            payload=copy.deepcopy(step.rollback_payload),
        )


class LocalLogAdapter(ApplyAdapter):
    """In-memory mutation log: no files, network or provider calls."""

    name = 'local-log'
    mutating = True

    # Shared by instances so ``reset()`` can clear every record.
    _records: list[dict] = []

    def records(self) -> list[dict]:
        """Return copies of the recorded apply/rollback operations."""
        return copy.deepcopy(self._records)

    def clear(self) -> None:
        """Drop all recorded operations."""
        self._records.clear()

    def preview(self, step: Step, tenant: str, context: dict) -> dict:
        return _result(
            self.name, 'preview', step, tenant,
            applied=False, simulated=False,
            description=f'would log {step.kind} for {step.target}',
        )

    def apply(self, step: Step, tenant: str, context: dict) -> dict:
        self._records.append({
            'operation': 'apply',
            'adapter': self.name,
            'step': step.to_dict(),
            'step_id': step.id,
            'kind': step.kind,
            'target': step.target,
            'tenant': tenant,
            'payload': copy.deepcopy(step.payload),
            'context': copy.deepcopy(context) if isinstance(context, dict) else {},
        })
        return _result(
            self.name, 'apply', step, tenant,
            applied=True, simulated=False,
            description=f'logged {step.kind} for {step.target}',
        )

    def rollback(self, step: Step, tenant: str, context: dict) -> dict:
        self._records.append({
            'operation': 'rollback',
            'adapter': self.name,
            'step': step.to_dict(),
            'step_id': step.id,
            'kind': step.kind,
            'target': step.target,
            'tenant': tenant,
            'payload': copy.deepcopy(step.rollback_payload),
            'rollback_payload': copy.deepcopy(step.rollback_payload),
            'context': copy.deepcopy(context) if isinstance(context, dict) else {},
            'rolled_back': True,
        })
        return _result(
            self.name, 'rollback', step, tenant,
            applied=True, simulated=False, rolled_back=True,
            description=f'logged rollback of {step.kind} for {step.target}',
            payload=copy.deepcopy(step.rollback_payload),
        )


class ProviderStubAdapter(ApplyAdapter):
    """Describes provider changes but refuses to perform them."""

    name = 'provider-stub'
    mutating = True

    def preview(self, step: Step, tenant: str, context: dict) -> dict:
        return _result(
            self.name, 'preview', step, tenant,
            applied=False, simulated=True,
            description=f'provider plan: {step.kind} {step.target}',
            plan={
                'operation': step.kind,
                'target': step.target,
                'payload': copy.deepcopy(step.payload),
            },
        )

    def apply(self, step: Step, tenant: str, context: dict) -> dict:
        raise AdapterError('provider apply is not configured in this build')

    def rollback(self, step: Step, tenant: str, context: dict) -> dict:
        raise AdapterError('provider apply is not configured in this build')


class _CallableAdapter(ApplyAdapter):
    """Adapter built from a dict, for callers that prefer declarative config."""

    def __init__(self, name: str, mutating: bool, preview: Callable,
                 apply: Callable, rollback: Callable) -> None:
        self.name = name
        self.mutating = bool(mutating)
        self._preview = preview
        self._apply = apply
        self._rollback = rollback

    def preview(self, step: Step, tenant: str, context: dict) -> dict:
        return self._preview(step, tenant, context)

    def apply(self, step: Step, tenant: str, context: dict) -> dict:
        return self._apply(step, tenant, context)

    def rollback(self, step: Step, tenant: str, context: dict) -> dict:
        return self._rollback(step, tenant, context)


def _builtin_adapters() -> dict[str, ApplyAdapter]:
    adapters = (
        DryRunAdapter(),
        LocalLogAdapter(),
        ProviderStubAdapter(),
    )
    return {adapter.name: adapter for adapter in adapters}


class AdapterRegistry:
    """In-memory adapter catalog; ``clear()`` restores the built-ins."""

    def __init__(self) -> None:
        self._adapters: dict[str, ApplyAdapter] = {}
        self._builtins: dict[str, ApplyAdapter] = {}
        for name, adapter in _builtin_adapters().items():
            self._register_builtin(name, adapter)

    @staticmethod
    def _coerce(adapter: Any) -> ApplyAdapter:
        if isinstance(adapter, dict):
            for field_name in ('name', 'preview', 'apply', 'rollback'):
                if field_name not in adapter:
                    raise AdapterError(f'adapter dict requires {field_name!r}')
            parsed: ApplyAdapter = _CallableAdapter(
                name=adapter['name'],
                mutating=adapter.get('mutating', False),
                preview=adapter['preview'],
                apply=adapter['apply'],
                rollback=adapter['rollback'],
            )
        else:
            parsed = adapter
        name = getattr(parsed, 'name', None)
        if not isinstance(name, str) or not name.strip():
            raise AdapterError('adapter requires a non-empty name')
        for method in ('preview', 'apply', 'rollback'):
            if not callable(getattr(parsed, method, None)):
                raise AdapterError(f'adapter {name!r} requires a callable {method}')
        parsed.mutating = bool(getattr(parsed, 'mutating', False))
        return parsed

    def register(self, adapter: Any, replace: bool = False) -> ApplyAdapter:
        """Register an adapter; duplicates require ``replace=True``."""
        parsed = self._coerce(adapter)
        if parsed.name in self._adapters and not replace:
            raise AdapterError(f'adapter already registered: {parsed.name}')
        self._adapters[parsed.name] = parsed
        return parsed

    def _register_builtin(self, name: str, adapter: ApplyAdapter) -> None:
        self._adapters[name] = adapter
        self._builtins[name] = adapter

    def get(self, name: str) -> Optional[ApplyAdapter]:
        """Return the named adapter, or ``None`` when it is unknown."""
        return self._adapters.get(name)

    def list_adapters(self) -> list[dict]:
        """Describe adapters without exposing any callable."""
        return [
            {'name': adapter.name, 'mutating': bool(adapter.mutating)}
            for adapter in self._adapters.values()
        ]

    def clear(self) -> None:
        """Drop custom adapters and restore fresh built-in instances."""
        self._adapters = _builtin_adapters()
        self._builtins = dict(self._adapters)


adapter_registry = AdapterRegistry()


# ---------------------------------------------------------------------------
# Plan store
# ---------------------------------------------------------------------------

class ApplyStore:
    """In-memory change plans partitioned by tenant."""

    def __init__(self) -> None:
        self._by_tenant: dict[str, dict[str, ChangePlan]] = {}
        self._lock = threading.Lock()

    def create(self, plan: ChangePlan) -> ChangePlan:
        """Store a plan under its own tenant."""
        if not isinstance(plan, ChangePlan):
            raise ApplyError('create expects a ChangePlan')
        if not isinstance(plan.tenant, str) or not plan.tenant:
            raise ApplyError('plan requires a non-empty tenant')
        if not isinstance(plan.id, str) or not plan.id:
            raise ApplyError('plan requires a non-empty id')
        with self._lock:
            self._by_tenant.setdefault(plan.tenant, {})[plan.id] = plan
        return plan

    def get(self, plan_id: str, tenant: str) -> Optional[ChangePlan]:
        """Return a plan only when both its id and tenant match."""
        with self._lock:
            return self._by_tenant.get(tenant, {}).get(plan_id)

    def for_tenant(self, tenant: str) -> list[ChangePlan]:
        """Return one tenant's plans in deterministic creation order."""
        with self._lock:
            plans = list(self._by_tenant.get(tenant, {}).values())
        return sorted(plans, key=lambda item: (item.created_at, item.id))

    def save(self, plan: ChangePlan) -> ChangePlan:
        """Upsert a plan (used after approval or execution)."""
        return self.create(plan)

    def clear(self) -> None:
        """Remove every plan."""
        with self._lock:
            self._by_tenant.clear()


apply_store = ApplyStore()


# ---------------------------------------------------------------------------
# Plan creation and fingerprints
# ---------------------------------------------------------------------------

def _coerce_step(raw: Any) -> Step:
    if isinstance(raw, Step):
        step = Step(
            id=raw.id,
            kind=raw.kind,
            target=raw.target,
            payload=copy.deepcopy(raw.payload) if isinstance(raw.payload, dict) else raw.payload,
            reversible=bool(raw.reversible),
            rollback_payload=(
                copy.deepcopy(raw.rollback_payload)
                if isinstance(raw.rollback_payload, dict)
                else raw.rollback_payload
            ),
        )
    elif isinstance(raw, dict):
        step = Step(
            id=raw.get('id'),
            kind=raw.get('kind'),
            target=raw.get('target'),
            payload=raw.get('payload', {}),
            reversible=bool(raw.get('reversible', True)),
            rollback_payload=raw.get('rollback_payload', {}),
        )
    else:
        raise ApplyError('each step must be a dict or Step')

    step_id = step.id
    if not isinstance(step_id, str) or not step_id.strip():
        raise ApplyError('step id must be a non-empty string')
    if not isinstance(step.kind, str) or step.kind not in STEP_KINDS:
        raise ApplyError(f'unknown step kind: {step.kind!r}')
    if not isinstance(step.target, str) or not step.target.strip():
        raise ApplyError(f'step {step_id!r} requires a non-empty target')
    if not isinstance(step.payload, dict):
        raise ApplyError(f'step {step_id!r} payload must be a dict')
    if not isinstance(step.rollback_payload, dict):
        raise ApplyError(f'step {step_id!r} rollback_payload must be a dict')
    return step


def create_plan(
    tenant: str,
    name: str,
    steps: Any,
    context: Optional[dict] = None,
) -> ChangePlan:
    """Validate raw steps and store a new ``planned`` tenant-scoped plan."""
    if not isinstance(tenant, str) or not tenant.strip():
        raise ApplyError('plan requires a non-empty tenant')
    if not isinstance(name, str) or not name.strip():
        raise ApplyError('plan requires a non-empty name')
    if not isinstance(steps, (list, tuple)) or not steps:
        raise ApplyError('plan requires a non-empty list of steps')
    if context is None:
        context = {}
    if not isinstance(context, dict):
        raise ApplyError('plan context must be a dict')

    plan = ChangePlan(
        id=uuid4().hex,
        tenant=tenant,
        name=name,
        steps=[_coerce_step(raw) for raw in steps],
        context=copy.deepcopy(context),
        created_at=time.time(),
    )
    return apply_store.create(plan)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def plan_fingerprint(plan: ChangePlan) -> str:
    """SHA-256 over canonical JSON of the plan's approvable content."""
    document = {
        'name': plan.name,
        'steps': [step.to_dict() for step in plan.steps],
        'tenant': plan.tenant,
        'context': plan.context,
    }
    return hashlib.sha256(_canonical(document).encode('utf-8')).hexdigest()


def _token_arguments(plan: ChangePlan) -> dict:
    return {'plan_id': plan.id, 'fingerprint': plan_fingerprint(plan)}


def _get_plan(plan_id: str, tenant: str) -> ChangePlan:
    plan = apply_store.get(plan_id, tenant)
    if plan is None:
        raise PlanNotFound(f'plan not found: {plan_id!r} for tenant {tenant!r}')
    return plan


# ---------------------------------------------------------------------------
# Approval gate
# ---------------------------------------------------------------------------

def issue_apply_token(
    plan_id: str,
    principal: Any,
    ttl_seconds: int = 300,
) -> dict:
    """Issue an mcp approval token bound to the plan's current fingerprint."""
    plan = _get_plan(plan_id, getattr(principal, 'tenant', ''))
    try:
        return mcp.issue_approval_token(
            'apply_plan', _token_arguments(plan), principal, ttl_seconds=ttl_seconds
        )
    except mcp.ToolError as exc:
        raise ApplyError(str(exc)) from exc


def approve_plan(
    plan_id: str,
    principal: Any,
    approval_token: Optional[str],
    confirm: bool = False,
) -> dict:
    """Approve a planned change after permission, risk and token checks."""
    plan = _get_plan(plan_id, getattr(principal, 'tenant', ''))
    if plan.status != 'planned':
        raise ApplyError(f'plan is not awaiting approval: status={plan.status!r}')

    permissions = getattr(principal, 'permissions', frozenset()) or frozenset()
    if 'job:create' not in permissions:
        raise ApplyError('permission job:create required')
    if any(step.risk in _HIGH_RISKS for step in plan.steps):
        if getattr(principal, 'role', '') != 'admin' and 'admin:apply' not in permissions:
            raise ApplyError('admin approval required for high or critical risk steps')
    if confirm is not True:
        raise ApplyError('explicit confirm=true is required')

    try:
        metadata = mcp.verify_approval_token(
            approval_token, 'apply_plan', _token_arguments(plan), principal
        )
    except mcp.ApprovalRequired as exc:
        raise ApplyApprovalRequired(str(exc), exc.requirements) from exc
    except mcp.ToolError as exc:
        raise ApplyError(str(exc)) from exc

    plan.status = 'approved'
    plan.approval = {
        'subject': metadata.get('subject'),
        'approved_at': time.time(),
        'token_hash': hashlib.sha256(str(approval_token).encode('utf-8')).hexdigest(),
    }
    apply_store.save(plan)
    return plan.to_dict()


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _as_result(value: Any) -> dict:
    return value if isinstance(value, dict) else {'value': value}


def _emit(
    log_event: Optional[Callable],
    principal: Any,
    plan_id: str,
    status: str,
    adapter: str,
    mutating: bool,
) -> None:
    if not callable(log_event):
        return
    try:
        log_event(
            user=getattr(principal, 'subject', None),
            action='apply_plan_executed',
            resource=plan_id,
            details={'status': status, 'adapter': adapter, 'mutating': mutating},
            tenant=getattr(principal, 'tenant', None),
        )
    except Exception:
        # Observability must never turn a finished apply into a failure.
        pass


def execute_plan(
    plan_id: str,
    principal: Any,
    adapter_name: str = 'dry-run',
    log_event: Optional[Callable] = None,
) -> dict:
    """Preview and apply every step, compensating applied steps on failure."""
    tenant = getattr(principal, 'tenant', '')
    plan = _get_plan(plan_id, tenant)
    if plan.status != 'approved':
        raise ApplyError(f'plan is not approved: status={plan.status!r}')

    adapter = adapter_registry.get(adapter_name)
    if adapter is None:
        raise AdapterError(f'unknown adapter: {adapter_name!r}')
    mutating = bool(adapter.mutating)
    if mutating and os.getenv(ALLOW_APPLY_ENV, '').strip().lower() not in TRUE_VALUES:
        raise AdapterError('mutating adapters require PEACLOUD_ALLOW_APPLY=true')

    fingerprint = plan_fingerprint(plan)
    context = plan.context if isinstance(plan.context, dict) else {}
    steps: list[dict] = []
    applied_steps: list[Step] = []
    error: Optional[str] = None
    status = 'applied' if mutating else 'simulated'

    for step in plan.steps:
        preview: Optional[dict] = None
        try:
            preview = _as_result(adapter.preview(step, tenant, context))
            apply_result = _as_result(adapter.apply(step, tenant, context))
        except Exception as exc:
            error = str(exc)
            steps.append({
                'id': step.id,
                'step_id': step.id,
                'kind': step.kind,
                'target': step.target,
                'preview': preview,
                'result': None,
                'applied': False,
                'error': error,
            })
            status = 'failed'
            break

        applied_steps.append(step)
        steps.append({
            'id': step.id,
            'step_id': step.id,
            'kind': step.kind,
            'target': step.target,
            'preview': preview,
            'result': apply_result,
            'applied': bool(apply_result.get('applied', mutating)),
        })

    rollbacks: list[dict] = []
    if status == 'failed':
        for step in reversed(applied_steps):
            entry: dict = {
                'id': step.id,
                'step_id': step.id,
                'kind': step.kind,
                'target': step.target,
            }
            try:
                entry['result'] = _as_result(adapter.rollback(step, tenant, context))
                entry['status'] = 'rolled_back'
                entry['error'] = None
            except Exception as rollback_exc:
                entry['result'] = None
                entry['status'] = 'failed'
                entry['error'] = str(rollback_exc)
            rollbacks.append(entry)
        plan.status = 'failed'
    else:
        plan.status = status

    result = {
        'plan_id': plan.id,
        'tenant': plan.tenant,
        'name': plan.name,
        'adapter': adapter.name,
        'mutating': mutating,
        'applied': mutating,
        'status': plan.status,
        'steps': steps,
        'rollbacks': rollbacks,
        'error': error,
        'fingerprint': fingerprint,
    }
    plan.result = result
    apply_store.save(plan)
    _emit(log_event, principal, plan.id, plan.status, adapter.name, mutating)
    return result


def plan_status(plan_id: str, tenant: str) -> dict:
    """Return the JSON-friendly state of one tenant's plan."""
    return _get_plan(plan_id, tenant).to_dict()


def list_plans(tenant: str) -> list[dict]:
    """Return every plan owned by ``tenant``, oldest first."""
    return [plan.to_dict() for plan in apply_store.for_tenant(tenant)]


def reset() -> None:
    """Clear plans, approvals, custom adapters and the local mutation log."""
    apply_store.clear()
    mcp.clear_approvals()
    adapter_registry.clear()
    local_log_adapter = adapter_registry.get(LocalLogAdapter.name)
    if isinstance(local_log_adapter, LocalLogAdapter):
        local_log_adapter.clear()
    else:
        LocalLogAdapter._records.clear()


__all__ = [
    'ALLOW_APPLY_ENV',
    'AdapterError',
    'ApplyAdapter',
    'ApplyApprovalRequired',
    'ApplyError',
    'ChangePlan',
    'DryRunAdapter',
    'LocalLogAdapter',
    'PlanNotFound',
    'ProviderStubAdapter',
    'STEP_KINDS',
    'Step',
    'adapter_registry',
    'apply_store',
    'approve_plan',
    'create_plan',
    'execute_plan',
    'issue_apply_token',
    'list_plans',
    'plan_fingerprint',
    'plan_status',
    'reset',
]
