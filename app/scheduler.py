"""Explicitly started, opt-in scheduling of read-only tenant checks.

This module is **not** a compliance monitor and is not a background service:
importing it (or starting the application) never creates threads, polls a
provider or runs a check. A schedule is only executed when a caller explicitly
invokes :func:`process_due`, or when the caller opts in by setting
``PEACLOUD_SCHEDULER_ENABLED`` to a truthy value and calling :func:`start`.

Every built-in runner is read-only and offline: it evaluates already-available
local state (snapshots, cached inventory and ingested cost records) and never
writes to a provider, queues work or executes a proposed action. Runs are
recorded per tenant with status, duration, errors and alert delivery count.
Alerting is delegated lazily to :mod:`app.alerts` through the injectable
:data:`ALERT_DISPATCHER`, so this module has no import-time dependency on it.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app import cost, drift_rules, inventory
from app.policy import SEVERITIES

logger = logging.getLogger(__name__)

SCHEDULE_ENV = 'PEACLOUD_SCHEDULE_FILE'
ENABLE_ENV = 'PEACLOUD_SCHEDULER_ENABLED'

KINDS = ('drift_check', 'inventory_refresh', 'cost_scan')
SINKS = ('log', 'file', 'webhook')

_TRUTHY = frozenset({'true', '1', 'yes', 'on'})
_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}
_STATUSES = frozenset({'success', 'failed', 'skipped'})
_MAX_INTERVAL = 86400.0
_MAX_BACKOFF = 3600.0
_MAX_BACKOFF_FAILURES = 5
_STOP_TIMEOUT = 2.0


class SchedulerError(Exception):
    """Invalid schedule input or a schedule storage failure."""


@dataclass
class Schedule:
    """One tenant-scoped, read-only check with an interval and alert sinks."""

    id: str
    tenant: str
    kind: str
    interval_seconds: float
    enabled: bool = True
    severity_threshold: str = 'medium'
    sinks: list[str] = field(default_factory=lambda: ['log'])
    description: str = ''
    created_at: float = field(default_factory=time.time)
    last_run_at: Optional[float] = None
    next_run_at: float = field(default_factory=time.time)
    failures: int = 0

    def to_dict(self) -> dict:
        """Return a detached, JSON-friendly copy of this schedule."""

        return {
            'id': self.id,
            'tenant': self.tenant,
            'kind': self.kind,
            'interval_seconds': self.interval_seconds,
            'enabled': self.enabled,
            'severity_threshold': self.severity_threshold,
            'sinks': list(self.sinks),
            'description': self.description,
            'created_at': self.created_at,
            'last_run_at': self.last_run_at,
            'next_run_at': self.next_run_at,
            'failures': self.failures,
        }


@dataclass
class ScheduleRun:
    """One recorded execution (or skip) of a tenant's schedule."""

    id: str
    schedule_id: str
    tenant: str
    started_at: float
    finished_at: float
    status: str
    duration_ms: float = 0.0
    summary: dict = field(default_factory=dict)
    error: str = ''
    alerts_sent: int = 0

    def to_dict(self) -> dict:
        """Return a detached, JSON-friendly copy of this run."""

        return {
            'id': self.id,
            'schedule_id': self.schedule_id,
            'tenant': self.tenant,
            'started_at': self.started_at,
            'finished_at': self.finished_at,
            'status': self.status,
            'duration_ms': self.duration_ms,
            'summary': copy.deepcopy(self.summary),
            'error': self.error,
            'alerts_sent': self.alerts_sent,
        }


# ---------------------------------------------------------------------------
# Validation and normalization
# ---------------------------------------------------------------------------

def _require_tenant(tenant: Any) -> str:
    if not isinstance(tenant, str) or not tenant.strip():
        raise SchedulerError('tenant must be a non-empty string')
    return tenant.strip()


def _validate_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise SchedulerError(f'unsupported schedule kind: {kind!r}')
    return kind


def _validate_interval(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchedulerError('interval_seconds must be a number')
    interval = float(value)
    if not math.isfinite(interval) or interval <= 0 or interval > _MAX_INTERVAL:
        raise SchedulerError(f'interval_seconds must be between 0 and {_MAX_INTERVAL:g}')
    return interval


def _validate_severity(value: Any) -> str:
    if value not in SEVERITIES:
        raise SchedulerError(f'invalid severity threshold: {value!r}')
    return value


def _validate_sinks(value: Any) -> list[str]:
    if value is None:
        return ['log']
    if not isinstance(value, list):
        raise SchedulerError('sinks must be a non-empty list')
    sinks = list(value)
    if not sinks:
        raise SchedulerError('sinks must be a non-empty list')
    for sink in sinks:
        if sink not in SINKS:
            raise SchedulerError(f'unsupported sink: {sink!r}')
    return list(sinks)


def _validate_time(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchedulerError(f'{label} must be a number')
    moment = float(value)
    if not math.isfinite(moment):
        raise SchedulerError(f'{label} must be finite')
    return moment


def _float_or(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if math.isfinite(parsed) else default


def _int_or(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _text(value: Any) -> str:
    return '' if value is None else str(value)


def _coerce_schedule(raw: Any) -> Optional[Schedule]:
    """Rebuild one stored schedule, ignoring unusable records."""

    if not isinstance(raw, Mapping):
        return None
    schedule_id = _text(raw.get('id')).strip()
    tenant = raw.get('tenant')
    if not schedule_id or not isinstance(tenant, str) or not tenant.strip():
        return None
    kind = raw.get('kind')
    interval = _float_or(raw.get('interval_seconds'), 0.0)
    if kind not in KINDS or interval <= 0 or interval > _MAX_INTERVAL:
        return None
    raw_sinks = raw.get('sinks', ['log'])
    sinks = list(raw_sinks) if isinstance(raw_sinks, (list, tuple)) else ['log']
    sinks = [sink for sink in sinks if sink in SINKS] or ['log']
    severity = raw.get('severity_threshold', 'medium')
    created_at = _float_or(raw.get('created_at'), 0.0)
    next_run_at = _float_or(raw.get('next_run_at'), created_at)
    raw_last_run = raw.get('last_run_at')
    last_run_at = _float_or(raw_last_run, created_at) if raw_last_run is not None else None
    return Schedule(
        id=schedule_id,
        tenant=tenant.strip(),
        kind=kind,
        interval_seconds=interval,
        enabled=bool(raw.get('enabled', True)),
        severity_threshold=severity if severity in SEVERITIES else 'medium',
        sinks=sinks,
        description=_text(raw.get('description')),
        created_at=created_at,
        last_run_at=last_run_at,
        next_run_at=next_run_at,
        failures=max(_int_or(raw.get('failures'), 0), 0),
    )


def _coerce_run(raw: Any) -> Optional[ScheduleRun]:
    """Rebuild one stored run, ignoring unusable records."""

    if not isinstance(raw, Mapping):
        return None
    run_id = _text(raw.get('id')).strip()
    schedule_id = _text(raw.get('schedule_id')).strip()
    tenant = raw.get('tenant')
    if not run_id or not schedule_id or not isinstance(tenant, str) or not tenant.strip():
        return None
    status = raw.get('status')
    summary = raw.get('summary')
    return ScheduleRun(
        id=run_id,
        schedule_id=schedule_id,
        tenant=tenant.strip(),
        started_at=_float_or(raw.get('started_at'), 0.0),
        finished_at=_float_or(raw.get('finished_at'), 0.0),
        status=status if status in _STATUSES else 'failed',
        duration_ms=max(_float_or(raw.get('duration_ms'), 0.0), 0.0),
        summary=copy.deepcopy(dict(summary)) if isinstance(summary, Mapping) else {},
        error=_text(raw.get('error')),
        alerts_sent=max(_int_or(raw.get('alerts_sent'), 0), 0),
    )


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def _env_path() -> Optional[str]:
    raw = os.environ.get(SCHEDULE_ENV)
    return raw.strip() if raw and raw.strip() else None


class ScheduleStore:
    """Tenant-scoped schedules and run history, with optional JSON durability.

    The backing file is resolved and loaded lazily on first use, so merely
    creating a store does not touch the filesystem. Missing or corrupt files
    start an empty store; every mutation is written through an atomic
    temporary-file replacement.
    """

    def __init__(self, path: Optional[str] = None) -> None:
        self._explicit_path = path
        self._active_path: Optional[str] = None
        self._loaded = False
        self._loaded_signature: Optional[tuple[int, int]] = None
        self._schedules: dict[str, dict[str, Schedule]] = {}
        self._runs: dict[str, dict[str, ScheduleRun]] = {}
        self._lock = threading.RLock()

    @property
    def path(self) -> Optional[str]:
        return self._explicit_path or _env_path()

    @staticmethod
    def _signature(path: Optional[str]) -> Optional[tuple[int, int]]:
        if not path:
            return None
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _ensure_loaded(self) -> None:
        with self._lock:
            path = self.path
            signature = self._signature(path)
            if (
                self._loaded
                and self._active_path == path
                and self._loaded_signature == signature
            ):
                return
            self._loaded = True
            self._active_path = path
            self._loaded_signature = signature
            self._schedules = {}
            self._runs = {}
            if not path:
                return
            try:
                with open(path, 'r', encoding='utf-8') as handle:
                    payload = json.load(handle)
            except (OSError, ValueError, TypeError) as exc:
                # Missing, empty or corrupt files simply start an empty store.
                logger.warning('Ignoring unreadable schedule file %s: %s', path, exc)
                return
            if isinstance(payload, Mapping):
                raw_schedules = payload.get('schedules', [])
                raw_runs = payload.get('runs', [])
            elif isinstance(payload, list):
                raw_schedules, raw_runs = payload, []
            else:
                raw_schedules, raw_runs = [], []
            if not isinstance(raw_schedules, list):
                raw_schedules = []
            if not isinstance(raw_runs, list):
                raw_runs = []
            for raw in raw_schedules:
                schedule = _coerce_schedule(raw)
                if schedule is not None:
                    self._schedules.setdefault(schedule.tenant, {})[schedule.id] = schedule
            for raw in raw_runs:
                run = _coerce_run(raw)
                if run is not None:
                    self._runs.setdefault(run.tenant, {})[run.id] = run

    def _persist(self) -> None:
        path = self.path
        if not path:
            return
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        payload = {
            'version': 1,
            'schedules': [
                schedule.to_dict()
                for bucket in self._schedules.values()
                for schedule in sorted(bucket.values(), key=lambda item: item.id)
            ],
            'runs': [
                run.to_dict()
                for bucket in self._runs.values()
                for run in sorted(bucket.values(), key=lambda item: item.id)
            ],
        }
        fd, temp_path = tempfile.mkstemp(prefix='.schedules-', suffix='.tmp', dir=directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, sort_keys=True, indent=2, default=str)
                handle.write('\n')
            os.replace(temp_path, path)
        except (OSError, TypeError, ValueError) as exc:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            raise SchedulerError(f'could not persist schedules: {path}') from exc
        self._active_path = path
        self._loaded_signature = self._signature(path)

    def create(self, schedule: Schedule) -> Schedule:
        with self._lock:
            self._ensure_loaded()
            self._schedules.setdefault(schedule.tenant, {})[schedule.id] = schedule
            try:
                self._persist()
            except SchedulerError:
                self._schedules[schedule.tenant].pop(schedule.id, None)
                raise
            return copy.deepcopy(schedule)

    def list(self, tenant: str) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            bucket = self._schedules.get(tenant, {})
            return [
                schedule.to_dict()
                for schedule in sorted(
                    bucket.values(), key=lambda item: (item.created_at, item.id)
                )
            ]

    def get(self, schedule_id: Any, tenant: str) -> Optional[Schedule]:
        with self._lock:
            self._ensure_loaded()
            schedule = self._schedules.get(tenant, {}).get(_text(schedule_id))
            return copy.deepcopy(schedule) if schedule is not None else None

    def delete(self, schedule_id: Any, tenant: str) -> bool:
        with self._lock:
            self._ensure_loaded()
            bucket = self._schedules.get(tenant, {})
            schedule = bucket.pop(_text(schedule_id), None)
            if schedule is None:
                return False
            try:
                self._persist()
            except SchedulerError:
                bucket[schedule.id] = schedule
                raise
            return True

    def set_enabled(self, schedule_id: Any, tenant: str, enabled: Any) -> Schedule:
        with self._lock:
            self._ensure_loaded()
            schedule = self._schedules.get(tenant, {}).get(_text(schedule_id))
            if schedule is None:
                raise SchedulerError(f'unknown schedule: {schedule_id}')
            previous = schedule.enabled
            schedule.enabled = bool(enabled)
            try:
                self._persist()
            except SchedulerError:
                schedule.enabled = previous
                raise
            return copy.deepcopy(schedule)

    def due(self, tenant: Optional[str], now: float) -> list[Schedule]:
        with self._lock:
            self._ensure_loaded()
            if tenant is None:
                candidates = [
                    schedule
                    for bucket in self._schedules.values()
                    for schedule in bucket.values()
                ]
            else:
                candidates = list(self._schedules.get(tenant, {}).values())
            matches = [
                schedule for schedule in candidates
                if schedule.enabled and schedule.next_run_at <= now
            ]
            return copy.deepcopy(sorted(
                matches, key=lambda item: (item.tenant, item.next_run_at, item.id)
            ))

    def record_run(self, run: ScheduleRun, updates: Optional[dict] = None) -> ScheduleRun:
        """Store one run and apply any schedule state changes from that run."""

        with self._lock:
            self._ensure_loaded()
            schedule = self._schedules.get(run.tenant, {}).get(run.schedule_id)
            previous: dict[str, Any] = {}
            if schedule is not None:
                for key, value in (updates or {}).items():
                    previous[key] = getattr(schedule, key)
                    setattr(schedule, key, value)
            self._runs.setdefault(run.tenant, {})[run.id] = run
            try:
                self._persist()
            except SchedulerError:
                self._runs.get(run.tenant, {}).pop(run.id, None)
                for key, value in previous.items():
                    setattr(schedule, key, value)
                raise
            return copy.deepcopy(run)

    def list_runs(self, tenant: str, schedule_id: Any = None) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            bucket = self._runs.get(tenant, {})
            runs = [
                run for run in bucket.values()
                if schedule_id is None or run.schedule_id == _text(schedule_id)
            ]
            return [
                run.to_dict() for run in sorted(
                    runs, key=lambda item: (item.started_at, item.id)
                )
            ]

    def get_run(self, run_id: Any, tenant: str) -> Optional[ScheduleRun]:
        with self._lock:
            self._ensure_loaded()
            run = self._runs.get(tenant, {}).get(_text(run_id))
            return copy.deepcopy(run) if run is not None else None

    def counts(self) -> tuple[int, int]:
        with self._lock:
            self._ensure_loaded()
            return (
                sum(len(bucket) for bucket in self._schedules.values()),
                sum(len(bucket) for bucket in self._runs.values()),
            )

    def reset(self) -> None:
        """Clear memory and remove every backing file this store may use."""

        with self._lock:
            self._ensure_loaded()
            paths = {
                path for path in (
                    self._explicit_path, self._active_path, _env_path()
                ) if path
            }
            self._schedules = {}
            self._runs = {}
            self._loaded = False
            self._active_path = None
            self._loaded_signature = None
            for path in paths:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.warning('Could not remove schedule file %s: %s', path, exc)


_store = ScheduleStore()


# ---------------------------------------------------------------------------
# Public store functions (module-level store)
# ---------------------------------------------------------------------------

def create_schedule(
    tenant: str,
    kind: str,
    interval_seconds: float,
    sinks: Optional[list[str]] = None,
    severity_threshold: str = 'medium',
    description: str = '',
) -> Schedule:
    """Create an enabled schedule for one tenant, due immediately."""

    tenant = _require_tenant(tenant)
    kind = _validate_kind(kind)
    interval = _validate_interval(interval_seconds)
    validated_sinks = _validate_sinks(sinks)
    severity = _validate_severity(severity_threshold)
    if not isinstance(description, str):
        raise SchedulerError('description must be a string')
    now = time.time()
    schedule = Schedule(
        id=f'sch-{uuid.uuid4().hex}',
        tenant=tenant,
        kind=kind,
        interval_seconds=interval,
        enabled=True,
        severity_threshold=severity,
        sinks=validated_sinks,
        description=description,
        created_at=now,
        last_run_at=None,
        next_run_at=now,
        failures=0,
    )
    return _store.create(schedule)


def list_schedules(tenant: str) -> list[dict]:
    """List detached schedule records for one tenant, oldest first."""

    return _store.list(_require_tenant(tenant))


def get_schedule(schedule_id: Any, tenant: str) -> Optional[Schedule]:
    """Fetch one tenant's schedule, or ``None`` when it is unknown."""

    return _store.get(schedule_id, _require_tenant(tenant))


def delete_schedule(schedule_id: Any, tenant: str) -> bool:
    """Delete one tenant's schedule; return whether it existed."""

    return _store.delete(schedule_id, _require_tenant(tenant))


def set_enabled(schedule_id: Any, tenant: str, enabled: bool) -> Schedule:
    """Enable or disable one tenant's schedule; raise when it is unknown."""

    return _store.set_enabled(schedule_id, _require_tenant(tenant), enabled)


def list_runs(tenant: str, schedule_id: Any = None) -> list[dict]:
    """List recorded runs for a tenant, optionally for one schedule only."""

    return _store.list_runs(_require_tenant(tenant), schedule_id)


def get_run(run_id: Any, tenant: str) -> Optional[ScheduleRun]:
    """Fetch one recorded run, or ``None`` when it is unknown."""

    return _store.get_run(run_id, _require_tenant(tenant))


def replay_run(run_id: Any, tenant: str) -> dict:
    """Return a recorded run's detail; this never executes the check again."""

    run = get_run(run_id, tenant)
    if run is None:
        raise SchedulerError(f'unknown schedule run: {run_id}')
    return run.to_dict()


def status() -> dict:
    """Report opt-in state, background-loop state and stored record counts."""

    schedule_count, run_count = _store.counts()
    return {
        'enabled_env': _env_enabled(),
        'running': is_running(),
        'schedule_count': schedule_count,
        'run_count': run_count,
    }


def reset() -> None:
    """Clear module-level state and remove the configured schedule file."""

    _store.reset()
    with _LOCKS_GUARD:
        _RUN_LOCKS.clear()


# ---------------------------------------------------------------------------
# Runners and alerting
# ---------------------------------------------------------------------------

def _drift_check(tenant: str) -> tuple[dict, str]:
    result = drift_rules.run_drift_check(tenant)
    raw_summary = result.get('summary', {}) if isinstance(result, Mapping) else {}
    findings = result.get('findings', []) if isinstance(result, Mapping) else []
    if not isinstance(findings, (list, tuple)):
        findings = []
    findings = [item for item in findings if isinstance(item, Mapping)]
    count = _int_or(
        raw_summary.get('findings', len(findings)) if isinstance(raw_summary, Mapping)
        else len(findings),
        len(findings),
    )
    severity = next(
        (name for name in SEVERITIES if any(item.get('severity') == name for item in findings)),
        'info',
    )
    return {'findings': count}, severity


def _inventory_refresh(tenant: str) -> tuple[dict, str]:
    resources = inventory.refresh(tenant)
    errors = inventory.last_errors(tenant)
    summary = {
        'resources': len(resources) if isinstance(resources, (list, tuple)) else 0,
        'errors': len(errors) if isinstance(errors, (list, tuple)) else 0,
    }
    return summary, 'high' if summary['errors'] else 'info'


def _cost_scan(tenant: str) -> tuple[dict, str]:
    records = cost.costs_for(tenant) or []
    total = 0.0
    for record in records:
        value = getattr(record, 'effective_cost', 0.0)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            total += float(value)
    return {'rows': len(records), 'total_effective': total}, 'info'


RUNNERS: dict[str, Callable[[str], tuple[dict, str]]] = {
    'drift_check': _drift_check,
    'inventory_refresh': _inventory_refresh,
    'cost_scan': _cost_scan,
}


def _dispatch_alert(event: dict, tenant: str, sinks: list[str], threshold: str) -> Any:
    """Default dispatcher; import the alert module only when actually needed."""

    from app.alerts import dispatch_alert

    return dispatch_alert(event, tenant, sinks=sinks, threshold=threshold)


# Injectable so callers/tests can replace alert delivery without importing alerts.
ALERT_DISPATCHER: Callable[[dict, str, list[str], str], Any] = _dispatch_alert


def _delivery_count(result: Any) -> int:
    """Count delivered entries from a dispatcher's return value."""

    if result is None:
        return 0
    if isinstance(result, bool):
        return int(result)
    if isinstance(result, int):
        return max(result, 0)
    if isinstance(result, (list, tuple, set)):
        return len(result)
    if isinstance(result, Mapping):
        for key in ('sent', 'delivered', 'deliveries', 'results', 'entries'):
            value = result.get(key)
            if isinstance(value, (list, tuple, set)):
                return len(value)
            if isinstance(value, int) and not isinstance(value, bool):
                return max(value, 0)
        return 0
    return 1


def backoff(interval_seconds: float, failures: int) -> float:
    """Exponential retry delay, capped at one hour."""

    interval = _validate_interval(interval_seconds)
    count = max(_int_or(failures, 0), 0)
    return min(interval * 2 ** min(count, _MAX_BACKOFF_FAILURES), _MAX_BACKOFF)


# ---------------------------------------------------------------------------
# Explicit processing
# ---------------------------------------------------------------------------

_RUN_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _run_lock(key: tuple[str, str]) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _RUN_LOCKS.get(key)
        if lock is None:
            lock = _RUN_LOCKS[key] = threading.Lock()
        return lock


def _record_run(run: ScheduleRun, updates: Optional[dict] = None) -> ScheduleRun:
    try:
        return _store.record_run(run, updates)
    except SchedulerError as exc:
        # A storage problem must not turn a completed read-only check into a
        # raised exception; the in-memory run is still returned to the caller.
        logger.warning('Could not persist schedule run %s: %s', run.id, exc)
        return copy.deepcopy(run)


def process_due(tenant: Optional[str] = None, now: Optional[float] = None) -> list[dict]:
    """Run every enabled schedule that is due and return the recorded runs.

    Runner and dispatcher exceptions are captured as ``failed`` runs; they are
    never propagated. A per-``(tenant, schedule_id)`` non-blocking lock makes a
    concurrent attempt produce a ``skipped`` run instead of a second execution.
    """

    moment = time.time() if now is None else _validate_time(now, 'now')
    if tenant is not None:
        tenant = _require_tenant(tenant)
    results: list[dict] = []
    for schedule in _store.due(tenant, moment):
        key = (schedule.tenant, schedule.id)
        lock = _run_lock(key)
        if not lock.acquire(blocking=False):
            skipped = ScheduleRun(
                id=f'run-{uuid.uuid4().hex}',
                schedule_id=schedule.id,
                tenant=schedule.tenant,
                started_at=moment,
                finished_at=moment,
                status='skipped',
                summary={'reason': 'concurrent_run'},
            )
            results.append(_record_run(skipped).to_dict())
            continue
        try:
            current = _store.get(schedule.id, schedule.tenant)
            if current is None or not current.enabled or current.next_run_at > moment:
                continue
            started = time.monotonic()
            status_name = 'failed'
            error = ''
            summary: dict = {}
            alerts_sent = 0
            failures = current.failures
            next_run_at = current.next_run_at
            try:
                runner = RUNNERS.get(current.kind)
                if not callable(runner):
                    raise SchedulerError(f'no runner registered for {current.kind!r}')
                summary, severity = runner(current.tenant)
                if not isinstance(summary, Mapping):
                    raise SchedulerError('runner summary must be a dict')
                summary = copy.deepcopy(dict(summary))
                if severity not in _SEVERITY_RANK:
                    severity = 'info'
                event = {
                    'kind': current.kind,
                    'severity': severity,
                    'title': f'{current.kind} scheduled check',
                    'summary': summary,
                    'schedule_id': current.id,
                    'tenant': current.tenant,
                }
                delivered = ALERT_DISPATCHER(
                    event, current.tenant, list(current.sinks), current.severity_threshold
                )
                alerts_sent = _delivery_count(delivered)
                status_name = 'success'
                failures = 0
                next_run_at = moment + current.interval_seconds
            except Exception as exc:
                error = f'{type(exc).__name__}: {exc}' if str(exc) else type(exc).__name__
                summary = {}
                failures = current.failures + 1
                next_run_at = moment + backoff(current.interval_seconds, failures)
            duration_ms = (time.monotonic() - started) * 1000.0
            run = ScheduleRun(
                id=f'run-{uuid.uuid4().hex}',
                schedule_id=current.id,
                tenant=current.tenant,
                started_at=moment,
                finished_at=moment + duration_ms / 1000.0,
                status=status_name,
                duration_ms=duration_ms,
                summary=summary,
                error=error,
                alerts_sent=alerts_sent,
            )
            updates = {
                'last_run_at': moment,
                'next_run_at': next_run_at,
                'failures': failures,
            }
            results.append(_record_run(run, updates).to_dict())
        finally:
            lock.release()
    return results


# ---------------------------------------------------------------------------
# Optional background loop (never started automatically)
# ---------------------------------------------------------------------------

def _env_enabled() -> bool:
    return os.getenv(ENABLE_ENV, '').strip().lower() in _TRUTHY


_THREAD_LOCK = threading.Lock()
_THREAD: Optional[threading.Thread] = None
_STOP: Optional[threading.Event] = None


def _loop(stop_event: threading.Event, poll_seconds: float) -> None:
    while not stop_event.wait(poll_seconds):
        try:
            process_due()
        except Exception:  # a bad poll must never kill the loop or the process
            logger.exception('Scheduled check failed')


def is_running() -> bool:
    """Return whether the opt-in background loop is currently alive."""

    with _THREAD_LOCK:
        return _THREAD is not None and _THREAD.is_alive()


def start(poll_seconds: float = 5) -> threading.Thread:
    """Start one daemon polling thread; requires an explicit env opt-in."""

    if not _env_enabled():
        raise SchedulerError(
            f'{ENABLE_ENV} must be true/1/yes/on before starting the scheduler'
        )
    poll = _validate_time(poll_seconds, 'poll_seconds')
    if poll <= 0:
        raise SchedulerError('poll_seconds must be greater than zero')
    with _THREAD_LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return _THREAD
        stop_event = threading.Event()
        thread = threading.Thread(
            target=_loop,
            args=(stop_event, poll),
            name='peacloud-scheduler',
            daemon=True,
        )
        globals()['_STOP'] = stop_event
        globals()['_THREAD'] = thread
        thread.start()
        return thread


def stop() -> bool:
    """Signal the background loop to stop and join it briefly."""

    with _THREAD_LOCK:
        thread, stop_event = _THREAD, _STOP
        globals()['_THREAD'] = None
        globals()['_STOP'] = None
    if stop_event is not None:
        stop_event.set()
    if thread is None:
        return True
    if thread is not threading.current_thread():
        thread.join(timeout=_STOP_TIMEOUT)
    return not thread.is_alive()


__all__ = [
    'ALERT_DISPATCHER',
    'ENABLE_ENV',
    'KINDS',
    'RUNNERS',
    'SCHEDULE_ENV',
    'SINKS',
    'Schedule',
    'ScheduleRun',
    'SchedulerError',
    'ScheduleStore',
    'backoff',
    'create_schedule',
    'delete_schedule',
    'get_run',
    'get_schedule',
    'is_running',
    'list_runs',
    'list_schedules',
    'process_due',
    'replay_run',
    'reset',
    'set_enabled',
    'start',
    'status',
    'stop',
]
