"""Offline, tenant-scoped workflow DAGs with approval gates and compensation.

A workflow is a small directed acyclic graph of :class:`Step` objects.  Steps
are executed level by level (all dependencies of a level finish before the
next one starts) by an executor.  The default executor delegates to the
existing offline handler registry, so importing this module never causes a
cloud or network call.  Nothing here is durable across processes: the store is
an in-memory, tenant-partitioned dictionary.
"""

from __future__ import annotations

import copy
import inspect
import threading
import time
from dataclasses import dataclass, field, fields
from typing import Callable, Iterable, Optional
from uuid import uuid4

MAX_WORKFLOWS_PER_TENANT = 1000

# Reserved keys used only for non-successful step records.  Successful results
# are stored exactly as the executor returned them (dicts are copied).
_STATUS_KEY = '_wf_status'
_COMPENSATION_KEY = '_wf_compensation'
_FAILED_STATUSES = frozenset({'skipped', 'failed'})


class WorkflowError(Exception):
    """Raised for invalid workflow definitions or missing workflow objects."""


@dataclass
class Step:
    """One node of a workflow DAG."""

    id: str
    kind: str
    name: str = ''
    payload: dict = field(default_factory=dict)
    depends_on: tuple = ()
    approval_required: bool = False
    rollback_kind: Optional[str] = None
    rollback_payload: dict = field(default_factory=dict)
    read_only: bool = True

    def __post_init__(self) -> None:
        # Keep an immutable, predictable dependency sequence while accepting
        # the list form that is natural for JSON payloads.
        deps = self.depends_on
        if deps is None:
            deps = ()
        elif isinstance(deps, str):
            deps = (deps,)
        elif isinstance(deps, (list, tuple, set, frozenset)):
            deps = tuple(deps)
        else:
            deps = tuple(deps) if isinstance(deps, Iterable) else (deps,)
        self.depends_on = deps
        # Defensive copies prevent callers from mutating a stored step through
        # the dict they passed in.
        self.payload = copy.deepcopy(self.payload)
        self.rollback_payload = copy.deepcopy(self.rollback_payload)

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy of the step."""

        return {
            'id': self.id,
            'kind': self.kind,
            'name': self.name,
            'payload': copy.deepcopy(self.payload),
            'depends_on': list(self.depends_on),
            'approval_required': self.approval_required,
            'rollback_kind': self.rollback_kind,
            'rollback_payload': copy.deepcopy(self.rollback_payload),
            'read_only': self.read_only,
        }


_STEP_FIELDS = {item.name for item in fields(Step)}


def _coerce_step(value) -> Step:
    """Accept a :class:`Step` or an equivalent dict."""

    if isinstance(value, Step):
        return value
    if isinstance(value, dict):
        kwargs = {key: item for key, item in value.items() if key in _STEP_FIELDS}
        if 'id' not in kwargs or 'kind' not in kwargs:
            raise WorkflowError('Step dicts require id and kind')
        return Step(**kwargs)
    raise WorkflowError(f'Expected Step or dict, got {type(value).__name__}')


def topological_levels(steps) -> list[list[Step]]:
    """Group steps into levels whose members have no dependencies among them.

    The output is in dependency order; steps inside one level keep the order
    in which they were supplied.  A cycle raises :class:`WorkflowError`.
    """

    parsed = [_coerce_step(item) for item in (steps or ())]
    if not parsed:
        return []
    by_id: dict[str, Step] = {}
    for step in parsed:
        if not isinstance(step.id, str) or not step.id:
            raise WorkflowError('Step id must be a non-empty string')
        if step.id in by_id:
            raise WorkflowError(f'Duplicate step id: {step.id}')
        by_id[step.id] = step

    remaining = set(by_id)
    levels: list[list[Step]] = []
    while remaining:
        ready = [
            step for step in parsed
            if step.id in remaining
            and all(dep not in remaining for dep in step.depends_on)
        ]
        if not ready:
            raise WorkflowError('Cycle detected in workflow steps')
        levels.append(ready)
        remaining.difference_update(step.id for step in ready)
    return levels


def validate_steps(steps) -> list[Step]:
    """Validate and normalize a step collection, preserving its input order."""

    if not isinstance(steps, (list, tuple)) or not steps:
        raise WorkflowError('Workflow requires at least one step')

    parsed: list[Step] = []
    seen: set[str] = set()
    for raw in steps:
        step = _coerce_step(raw)
        if not isinstance(step.id, str) or not step.id.strip():
            raise WorkflowError('Step id must be a non-empty string')
        if not isinstance(step.kind, str) or not step.kind.strip():
            raise WorkflowError(f'Step {step.id!r} requires a non-empty kind')
        if step.id in seen:
            raise WorkflowError(f'Duplicate step id: {step.id}')
        seen.add(step.id)
        if not isinstance(step.payload, dict):
            raise WorkflowError(f'Step {step.id!r} payload must be a dict')
        if not isinstance(step.rollback_payload, dict):
            raise WorkflowError(f'Step {step.id!r} rollback_payload must be a dict')
        parsed.append(step)

    for step in parsed:
        for dep in step.depends_on:
            if dep not in seen:
                raise WorkflowError(f'Unknown dependency {dep!r} for step {step.id!r}')

    # Reject self-loops and longer cycles before a workflow can be stored.
    topological_levels(parsed)
    return parsed


@dataclass
class Workflow:
    """A validated workflow definition plus its execution state."""

    id: str
    tenant: str
    name: str
    steps: list[Step]
    status: str = 'planned'
    context: dict = field(default_factory=dict)
    results: dict = field(default_factory=dict)
    approvals: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy, detached from the stored object."""

        return {
            'id': self.id,
            'tenant': self.tenant,
            'name': self.name,
            'steps': [step.to_dict() for step in self.steps],
            'status': self.status,
            'context': copy.deepcopy(self.context),
            'results': copy.deepcopy(self.results),
            'approvals': copy.deepcopy(self.approvals),
            'errors': copy.deepcopy(self.errors),
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }


_WORKFLOW_FIELDS = {item.name for item in fields(Workflow)}


def _coerce_workflow(value) -> Workflow:
    if isinstance(value, Workflow):
        return value
    if isinstance(value, dict):
        kwargs = {key: item for key, item in value.items() if key in _WORKFLOW_FIELDS}
        required = {'id', 'tenant', 'name', 'steps'}
        missing = required.difference(kwargs)
        if missing:
            raise WorkflowError(f'Workflow dicts require {sorted(missing)}')
        kwargs['steps'] = validate_steps(kwargs['steps'])
        return Workflow(**kwargs)
    raise WorkflowError(f'Expected Workflow or dict, got {type(value).__name__}')


class WorkflowStore:
    """In-memory workflows keyed by ``(tenant, workflow_id)``."""

    MAX_PER_TENANT = MAX_WORKFLOWS_PER_TENANT

    def __init__(self) -> None:
        self._by_tenant: dict[str, dict[str, Workflow]] = {}
        self._lock = threading.Lock()

    def add(self, workflow) -> Workflow:
        """Insert or replace a workflow by id, evicting the oldest past the cap."""

        parsed = _coerce_workflow(workflow)
        if not isinstance(parsed.tenant, str) or not parsed.tenant:
            raise WorkflowError('Workflow requires a non-empty tenant')
        if not isinstance(parsed.id, str) or not parsed.id:
            raise WorkflowError('Workflow requires a non-empty id')
        with self._lock:
            bucket = self._by_tenant.setdefault(parsed.tenant, {})
            if parsed.id not in bucket and len(bucket) >= self.MAX_PER_TENANT:
                oldest = min(bucket.values(), key=lambda item: (item.created_at, item.id))
                del bucket[oldest.id]
            bucket[parsed.id] = parsed
        return parsed

    def get(self, workflow_id: str, tenant: str) -> Optional[Workflow]:
        """Return a workflow only when both its id and tenant match."""

        with self._lock:
            return self._by_tenant.get(tenant, {}).get(workflow_id)

    def for_tenant(self, tenant: str) -> list[Workflow]:
        """Return one tenant's workflows, oldest first (deterministic)."""

        with self._lock:
            workflows = list(self._by_tenant.get(tenant, {}).values())
        return sorted(workflows, key=lambda item: (item.created_at, item.id))

    def clear(self, tenant: Optional[str] = None) -> None:
        """Remove one tenant's workflows, or every workflow when tenant is None."""

        with self._lock:
            if tenant is None:
                self._by_tenant.clear()
            else:
                self._by_tenant.pop(tenant, None)


workflow_store = WorkflowStore()
# Alias for callers that prefer a constant-style name.
WORKFLOW_STORE = workflow_store


def create_workflow(
    tenant: str,
    name: str,
    steps,
    context: Optional[dict] = None,
    workflow_id: Optional[str] = None,
) -> Workflow:
    """Validate ``steps``, create a workflow and add it to the store."""

    if not isinstance(tenant, str) or not tenant.strip():
        raise WorkflowError('Workflow requires a non-empty tenant')
    if not isinstance(name, str) or not name.strip():
        raise WorkflowError('Workflow requires a non-empty name')
    if context is None:
        context = {}
    if not isinstance(context, dict):
        raise WorkflowError('Workflow context must be a dict')
    if workflow_id is None:
        workflow_id = f'wf-{uuid4().hex[:12]}'
    elif not isinstance(workflow_id, str) or not workflow_id.strip():
        raise WorkflowError('Workflow id must be a non-empty string')

    now = time.time()
    workflow = Workflow(
        id=workflow_id,
        tenant=tenant,
        name=name,
        steps=validate_steps(steps),
        status='planned',
        context=copy.deepcopy(context),
        created_at=now,
        updated_at=now,
    )
    return workflow_store.add(workflow)


def _get_workflow(workflow_id: str, tenant: str) -> Workflow:
    workflow = workflow_store.get(workflow_id, tenant)
    if workflow is None:
        raise WorkflowError(f'Workflow not found: {workflow_id!r} for tenant {tenant!r}')
    return workflow


def approve_step(
    workflow_id: str,
    tenant: str,
    step_id: str,
    approver: str = 'user',
) -> Workflow:
    """Record a human approval for one step of a tenant's workflow."""

    workflow = _get_workflow(workflow_id, tenant)
    if not any(step.id == step_id for step in workflow.steps):
        raise WorkflowError(f'Step not found: {step_id!r}')
    if step_id in workflow.approvals:
        raise WorkflowError(f'Step already approved: {step_id!r}')

    now = time.time()
    workflow.approvals[step_id] = {
        'approver': approver,
        'timestamp': now,
        'approved_at': now,
    }
    workflow.updated_at = now
    return workflow_store.add(workflow)


def _default_executor(kind: str, payload: dict, dry_run: bool = True) -> dict:
    """Delegate to the offline handler registry (imported on first use)."""

    from app.handlers import execute as handler_execute

    return handler_execute(kind, payload, dry_run=dry_run)


def _accepts_dry_run(executor: Callable) -> bool:
    try:
        signature = inspect.signature(executor)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if parameter.kind == parameter.VAR_KEYWORD:
            return True
        if parameter.name == 'dry_run' and parameter.kind in (
            parameter.POSITIONAL_OR_KEYWORD,
            parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _is_success(record) -> bool:
    """A stored result is successful unless it carries a failure marker."""

    return isinstance(record, dict) and record.get(_STATUS_KEY) not in _FAILED_STATUSES


def _invoke(
    executor: Callable,
    supports_dry_run: bool,
    kind: str,
    payload: dict,
    context: dict,
    tenant: str,
    dry_run: bool,
) -> dict:
    """Build a tenant-scoped payload, run the executor and normalize its result."""

    effective = {**dict(payload or {}), **context, 'tenant': tenant}
    if supports_dry_run:
        raw = executor(kind, effective, dry_run=dry_run)
    else:
        raw = executor(kind, effective)
    if not isinstance(raw, dict):
        raw = {'value': raw}
    return copy.deepcopy(raw)


def execute_workflow(
    workflow_id: str,
    tenant: str,
    executor: Optional[Callable] = None,
    dry_run: bool = True,
    approved: bool = False,
) -> Workflow:
    """Execute pending steps level by level, honoring gates and compensation.

    Already-successful steps are not re-run, so a workflow stopped at an
    approval gate resumes from that gate.  No exception escapes: step and
    compensation failures are recorded on the returned workflow.
    """

    workflow = _get_workflow(workflow_id, tenant)
    use_executor = executor if executor is not None else _default_executor
    supports_dry_run = _accepts_dry_run(use_executor)
    context = workflow.context if isinstance(workflow.context, dict) else {}

    levels = topological_levels(workflow.steps)
    completed = {
        step.id for step in workflow.steps
        if step.id in workflow.results and _is_success(workflow.results[step.id])
    }

    def persist(status: str) -> Workflow:
        workflow.status = status
        workflow.updated_at = time.time()
        return workflow_store.add(workflow)

    for level in levels:
        for step in level:
            is_approved = bool(approved) or step.id in workflow.approvals
            if step.approval_required and not is_approved and step.id not in completed:
                return persist('awaiting_approval')
            if step.id in completed:
                continue

            missing = [
                dep for dep in step.depends_on
                if dep not in completed or not _is_success(workflow.results.get(dep))
            ]
            if missing:
                workflow.results[step.id] = {
                    _STATUS_KEY: 'skipped',
                    'skipped': True,
                    'reason': f"dependency {missing[0]!r} did not succeed",
                }
                continue

            try:
                result = _invoke(
                    use_executor,
                    supports_dry_run,
                    step.kind,
                    step.payload,
                    context,
                    tenant,
                    dry_run,
                )
            except Exception as exc:
                message = str(exc)
                workflow.results[step.id] = {
                    _STATUS_KEY: 'failed',
                    'failed': True,
                    'error': message,
                    'kind': step.kind,
                }
                workflow.errors.append(f'{step.id}: {message}')

                # Mark steps that can no longer run because of this failure.
                for later_level in levels:
                    for later in later_level:
                        if later.id in completed or later.id in workflow.results:
                            continue
                        blocked = [
                            dep for dep in later.depends_on
                            if dep not in completed
                            or not _is_success(workflow.results.get(dep))
                        ]
                        if blocked:
                            workflow.results[later.id] = {
                                _STATUS_KEY: 'skipped',
                                'skipped': True,
                                'reason': f"dependency {blocked[0]!r} did not succeed",
                            }

                # Compensation runs for successful steps in reverse
                # topological order.  Compensation errors do not stop it.
                rollback_targets = [
                    item
                    for reverse_level in reversed(levels)
                    for item in reversed(reverse_level)
                    if item.id in completed and item.rollback_kind
                ]
                for target in rollback_targets:
                    entry = workflow.results[target.id]
                    record: dict = {'kind': target.rollback_kind, 'dry_run': dry_run}
                    try:
                        record['result'] = _invoke(
                            use_executor,
                            supports_dry_run,
                            target.rollback_kind,
                            target.rollback_payload,
                            context,
                            tenant,
                            dry_run,
                        )
                        record['status'] = 'compensated'
                    except Exception as rollback_exc:
                        rollback_message = str(rollback_exc)
                        record['error'] = rollback_message
                        record['status'] = 'failed'
                        workflow.errors.append(
                            f'{target.id} compensation failed: {rollback_message}'
                        )
                    entry[_COMPENSATION_KEY] = record

                return persist('rolled_back' if rollback_targets else 'failed')

            workflow.results[step.id] = result
            completed.add(step.id)

    return persist('previewed' if dry_run else 'succeeded')


def workflow_status(workflow_id: str, tenant: str) -> dict:
    """Return a compact, JSON-friendly summary of a workflow."""

    workflow = _get_workflow(workflow_id, tenant)
    completed = [
        step for step in workflow.steps
        if _is_success(workflow.results.get(step.id))
    ]
    completed_ids = {step.id for step in completed}
    awaiting = sum(
        1 for step in workflow.steps
        if step.approval_required
        and step.id not in workflow.approvals
        and step.id not in completed_ids
    )
    return {
        'id': workflow.id,
        'name': workflow.name,
        'status': workflow.status,
        'steps_total': len(workflow.steps),
        'steps_completed': len(completed),
        'steps_pending': max(0, len(workflow.steps) - len(completed) - awaiting),
        'steps_awaiting': awaiting,
        'results': sorted(workflow.results),
        'approvals': sorted(workflow.approvals),
        'errors': copy.deepcopy(workflow.errors),
    }


def reset() -> None:
    """Clear every workflow (used to isolate tests)."""

    workflow_store.clear()
