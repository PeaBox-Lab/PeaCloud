"""Tenant-scoped inventory snapshots and deterministic drift diffs.

Snapshots are kept in memory and, when ``PEACLOUD_SNAPSHOT_FILE`` is set, in a
local JSON file. Every operation is scoped to one tenant. Diffs are read-only:
they never refresh inventory or mutate stored snapshots.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

from app import inventory

SNAPSHOT_ENV = 'PEACLOUD_SNAPSHOT_FILE'

_RESOURCE_FIELDS = (
    'id', 'name', 'provider', 'type', 'region', 'state', 'tags', 'extra', 'source',
)
_DIFF_FIELDS = ('name', 'provider', 'type', 'region', 'state', 'tags', 'extra', 'source')
_MEDIUM_FIELDS = frozenset({'region', 'type', 'provider', 'tags'})
_DICT_FIELDS = frozenset({'tags', 'extra'})


class SnapshotError(Exception):
    """Invalid snapshot input or a snapshot storage failure."""


@dataclass
class Snapshot:
    """One stored, tenant-scoped inventory capture."""

    id: str
    tenant: str
    name: str
    created_at: float
    resources: list[dict]
    source: str = 'inventory'

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy detached from this instance."""

        return {
            'id': self.id,
            'tenant': self.tenant,
            'name': self.name,
            'created_at': self.created_at,
            'resources': copy.deepcopy(self.resources),
            'source': self.source,
            'resource_count': len(self.resources),
        }


def _env_path() -> Optional[str]:
    raw = os.environ.get(SNAPSHOT_ENV)
    if not raw or not raw.strip():
        return None
    return raw.strip()


def _require_tenant(tenant: Any) -> str:
    if not isinstance(tenant, str) or not tenant.strip():
        raise SnapshotError('tenant must be a non-empty string')
    return tenant


def _string_value(value: Any) -> str:
    return '' if value is None else str(value)


def _normalize_resources(resources: Any) -> list[dict]:
    """Return JSON-ready resources with only the known fields, sorted by id."""

    if isinstance(resources, Snapshot):
        resources = resources.resources
    if isinstance(resources, (str, bytes, Mapping)):
        raise SnapshotError('resources must be a list of dicts')
    try:
        candidates = list(resources)
    except TypeError as exc:
        raise SnapshotError('resources must be a list of dicts') from exc

    normalized: list[dict] = []
    for position, candidate in enumerate(candidates):
        raw = candidate
        if not isinstance(raw, Mapping):
            to_dict = getattr(raw, 'to_dict', None)
            if callable(to_dict):
                raw = to_dict()
        if not isinstance(raw, Mapping):
            raise SnapshotError(f'resource at position {position} must be a dict')
        resource_id = _string_value(raw.get('id')).strip()
        if not resource_id:
            raise SnapshotError(f'resource at position {position} has no id')

        item = {'id': resource_id}
        for key in _RESOURCE_FIELDS[1:]:
            value = raw.get(key)
            if key in _DICT_FIELDS:
                item[key] = copy.deepcopy(dict(value)) if isinstance(value, Mapping) else {}
            else:
                item[key] = _string_value(value)
        normalized.append(item)
    return sorted(normalized, key=lambda item: item['id'])


def _coerce_snapshot(raw: Any) -> Optional[Snapshot]:
    """Rebuild one stored snapshot, ignoring unusable records."""

    if not isinstance(raw, Mapping):
        return None
    snapshot_id = _string_value(raw.get('id')).strip()
    tenant = raw.get('tenant')
    if not snapshot_id or not isinstance(tenant, str) or not tenant.strip():
        return None
    try:
        created_at = float(raw.get('created_at', 0.0))
    except (TypeError, ValueError):
        return None

    raw_resources = raw.get('resources', [])
    if not isinstance(raw_resources, list):
        raw_resources = []
    try:
        resources = _normalize_resources(raw_resources)
    except SnapshotError:
        resources = []
    return Snapshot(
        id=snapshot_id,
        tenant=tenant,
        name=_string_value(raw.get('name')) or 'manual',
        created_at=created_at,
        resources=resources,
        source=_string_value(raw.get('source')) or 'inventory',
    )


def _endpoint(snapshot: Optional[Snapshot]) -> Optional[dict]:
    if snapshot is None:
        return None
    return {
        'id': snapshot.id,
        'name': snapshot.name,
        'created_at': snapshot.created_at,
    }


def _build_diff(
    tenant: str,
    left_resources: list[dict],
    right_resources: list[dict],
    from_endpoint: Optional[dict],
    to_endpoint: Optional[dict],
) -> dict:
    before_by_id = {item['id']: item for item in left_resources}
    after_by_id = {item['id']: item for item in right_resources}

    added = [copy.deepcopy(after_by_id[key]) for key in sorted(after_by_id) if key not in before_by_id]
    removed = [copy.deepcopy(before_by_id[key]) for key in sorted(before_by_id) if key not in after_by_id]

    changed: list[dict] = []
    for resource_id in sorted(before_by_id.keys() & after_by_id.keys()):
        before = before_by_id[resource_id]
        after = after_by_id[resource_id]
        changes = [
            {
                'field': key,
                'before': copy.deepcopy(before.get(key)),
                'after': copy.deepcopy(after.get(key)),
            }
            for key in _DIFF_FIELDS
            if before.get(key) != after.get(key)
        ]
        if not changes:
            continue
        changed_fields = {entry['field'] for entry in changes}
        if 'state' in changed_fields:
            severity = 'high'
        elif changed_fields & _MEDIUM_FIELDS:
            severity = 'medium'
        else:
            severity = 'low'
        changed.append({
            'id': resource_id,
            'name': after.get('name') or before.get('name') or '',
            'changes': changes,
            'severity': severity,
        })

    return {
        'tenant': tenant,
        'from': from_endpoint,
        'to': to_endpoint,
        'added': added,
        'removed': removed,
        'changed': changed,
        'summary': {
            'added': len(added),
            'removed': len(removed),
            'changed': len(changed),
            'total_changes': sum(len(entry['changes']) for entry in changed),
        },
        'read_only': True,
    }


class SnapshotStore:
    """In-memory store with optional JSON-file durability.

    With no explicit ``path``, the path is read lazily from :data:`SNAPSHOT_ENV`.
    An unset path means memory-only operation.
    """

    def __init__(self, path: Optional[str] = None):
        self._explicit_path = str(path) if path else None
        self._active_path: Optional[str] = None
        self._snapshots: list[Snapshot] = []
        self._loaded = False

    @property
    def path(self) -> Optional[str]:
        return self._explicit_path or self._active_path or _env_path()

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        self._active_path = self._explicit_path or _env_path()
        if not self._active_path:
            return
        try:
            with open(self._active_path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
        except (OSError, ValueError, TypeError):
            # Missing, empty or corrupt files simply start an empty store.
            return
        raw_snapshots = payload.get('snapshots', []) if isinstance(payload, Mapping) else payload
        if not isinstance(raw_snapshots, list):
            raw_snapshots = []
        self._snapshots = [
            entry for raw in raw_snapshots
            if (entry := _coerce_snapshot(raw)) is not None
        ]

    def _persist(self) -> None:
        path = self.path
        if not path:
            return
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        payload = {
            'version': 1,
            'snapshots': [snapshot.to_dict() for snapshot in self._snapshots],
        }
        fd, temp_path = tempfile.mkstemp(
            prefix='.snapshots-', suffix='.tmp', dir=directory
        )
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
            raise SnapshotError(f'could not persist snapshots: {path}') from exc

    def _matching(self, tenant: str) -> list[tuple[int, Snapshot]]:
        return [
            (position, snapshot)
            for position, snapshot in enumerate(self._snapshots)
            if snapshot.tenant == tenant
        ]

    def _ordered(self, tenant: str) -> list[Snapshot]:
        # Insertion order breaks timestamp ties deterministically.
        return [
            snapshot for _, snapshot in sorted(
                self._matching(tenant),
                key=lambda pair: (pair[1].created_at, pair[0]),
            )
        ]

    def _find(self, snapshot_id: Any, tenant: str) -> Optional[Snapshot]:
        self._ensure_loaded()
        target = _string_value(snapshot_id)
        for snapshot in self._snapshots:
            if snapshot.id == target and snapshot.tenant == tenant:
                return copy.deepcopy(snapshot)
        return None

    def _find_or_raise(self, snapshot_id: Any, tenant: str, label: str) -> Snapshot:
        snapshot = self._find(snapshot_id, tenant)
        if snapshot is None:
            raise SnapshotError(f'unknown {label} snapshot: {snapshot_id}')
        return snapshot

    def create(
        self,
        tenant: str,
        name: str = 'manual',
        resources: Any = None,
        source: str = 'inventory',
    ) -> Snapshot:
        """Capture ``tenant``'s inventory (or supplied resources) and persist it."""

        _require_tenant(tenant)
        if not isinstance(name, str) or not name.strip():
            raise SnapshotError('name must be a non-empty string')
        if resources is None:
            resources = inventory.resource_dicts(tenant)
        normalized = _normalize_resources(resources)

        stored = Snapshot(
            id=uuid.uuid4().hex,
            tenant=tenant,
            name=name,
            created_at=time.time(),
            resources=normalized,
            source=_string_value(source) or 'inventory',
        )
        self._ensure_loaded()
        self._snapshots.append(stored)
        try:
            self._persist()
        except SnapshotError:
            self._snapshots.pop()
            raise
        return copy.deepcopy(stored)

    def list(self, tenant: str) -> list[dict]:
        """Return detached snapshot summaries/records for ``tenant``."""

        _require_tenant(tenant)
        self._ensure_loaded()
        return [snapshot.to_dict() for snapshot in self._ordered(tenant)]

    def get(self, snapshot_id: Any, tenant: str) -> Optional[Snapshot]:
        """Return the tenant's snapshot, or ``None`` when it is not found."""

        _require_tenant(tenant)
        return self._find(snapshot_id, tenant)

    def latest(self, tenant: str) -> Optional[Snapshot]:
        """Return the tenant's snapshot with the highest ``created_at``."""

        _require_tenant(tenant)
        self._ensure_loaded()
        matches = self._matching(tenant)
        if not matches:
            return None
        winner = max(matches, key=lambda pair: (pair[1].created_at, pair[0]))
        return copy.deepcopy(winner[1])

    def delete(self, snapshot_id: Any, tenant: str) -> bool:
        """Delete one tenant-scoped snapshot; return whether it existed."""

        _require_tenant(tenant)
        self._ensure_loaded()
        target = _string_value(snapshot_id)
        for position, snapshot in enumerate(self._snapshots):
            if snapshot.id == target and snapshot.tenant == tenant:
                removed = self._snapshots.pop(position)
                try:
                    self._persist()
                except SnapshotError:
                    self._snapshots.insert(position, removed)
                    raise
                return True
        return False

    def diff(
        self,
        tenant: str,
        from_id: Any = None,
        to_id: Any = None,
        left: Any = None,
        right: Any = None,
    ) -> dict:
        """Diff two tenant-scoped snapshots, or supplied resource lists."""

        _require_tenant(tenant)
        self._ensure_loaded()
        ordered = self._ordered(tenant)
        first = ordered[0] if ordered else None
        last = ordered[-1] if ordered else None

        from_snapshot = (
            self._find_or_raise(from_id, tenant, 'from') if from_id is not None else first
        )
        to_snapshot = (
            self._find_or_raise(to_id, tenant, 'to') if to_id is not None else last
        )

        if left is None:
            left_resources = copy.deepcopy(
                from_snapshot.resources if from_snapshot is not None else []
            )
        else:
            left_resources = _normalize_resources(left)
        if right is None:
            right_resources = copy.deepcopy(
                to_snapshot.resources if to_snapshot is not None else []
            )
        else:
            right_resources = _normalize_resources(right)

        # Explicit resource lists are programmatic inputs: unless an id was
        # supplied for that side, there is no snapshot to report as endpoint.
        from_endpoint = _endpoint(from_snapshot) if from_id is not None or left is None else None
        to_endpoint = _endpoint(to_snapshot) if to_id is not None or right is None else None
        return _build_diff(
            tenant,
            left_resources,
            right_resources,
            from_endpoint,
            to_endpoint,
        )

    def diff_latest(self, tenant: str) -> dict:
        """Diff the tenant's last two snapshots (or empty state -> only one)."""

        _require_tenant(tenant)
        self._ensure_loaded()
        ordered = self._ordered(tenant)
        if not ordered:
            return _build_diff(tenant, [], [], None, None)
        if len(ordered) == 1:
            return _build_diff(
                tenant, [], copy.deepcopy(ordered[0].resources), None, _endpoint(ordered[0])
            )
        return _build_diff(
            tenant,
            copy.deepcopy(ordered[-2].resources),
            copy.deepcopy(ordered[-1].resources),
            _endpoint(ordered[-2]),
            _endpoint(ordered[-1]),
        )

    def reset(self) -> None:
        """Clear memory and remove any backing file for this store."""

        self._ensure_loaded()
        paths = {
            path for path in (
                self._explicit_path, self._active_path, _env_path()
            ) if path
        }
        self._snapshots = []
        self._loaded = False
        self._active_path = None
        for path in paths:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise SnapshotError(f'could not remove snapshots file: {path}') from exc


_store = SnapshotStore()


def create_snapshot(
    tenant: str,
    name: str = 'manual',
    resources: Any = None,
    source: str = 'inventory',
) -> Snapshot:
    """Capture a tenant's inventory snapshot using the module-level store."""

    return _store.create(tenant, name=name, resources=resources, source=source)


def list_snapshots(tenant: str) -> list[dict]:
    """List the tenant's snapshots using the module-level store."""

    return _store.list(tenant)


def get_snapshot(snapshot_id: Any, tenant: str) -> Optional[Snapshot]:
    """Fetch one tenant-scoped snapshot, or ``None`` if it does not exist."""

    return _store.get(snapshot_id, tenant)


def latest(tenant: str) -> Optional[Snapshot]:
    """Return the tenant's newest snapshot, or ``None``."""

    return _store.latest(tenant)


def delete_snapshot(snapshot_id: Any, tenant: str) -> bool:
    """Delete one tenant-scoped snapshot; return whether it existed."""

    return _store.delete(snapshot_id, tenant)


def diff_snapshots(
    tenant: str,
    from_id: Any = None,
    to_id: Any = None,
    left: Any = None,
    right: Any = None,
) -> dict:
    """Diff two snapshots by id, or explicit resource lists, for one tenant."""

    return _store.diff(tenant, from_id=from_id, to_id=to_id, left=left, right=right)


def diff_latest(tenant: str) -> dict:
    """Diff the tenant's latest two snapshots without touching inventory."""

    return _store.diff_latest(tenant)


def reset() -> None:
    """Clear module-level snapshot state and any configured backing file."""

    _store.reset()


__all__ = [
    'SNAPSHOT_ENV',
    'Snapshot',
    'SnapshotError',
    'SnapshotStore',
    'create_snapshot',
    'delete_snapshot',
    'diff_latest',
    'diff_snapshots',
    'get_snapshot',
    'latest',
    'list_snapshots',
    'reset',
]
