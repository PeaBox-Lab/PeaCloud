"""Metadata-only sharing over the existing tenant-scoped saved views.

This module is a role-gated, tenant-isolated metadata layer: it adds an owner,
a visibility level and a set of allowed roles to views already stored by
:mod:`app.ownership`.  It is not a public link or a hosted collaboration
service, it performs no provider writes, and it does not execute any view.
"""

from __future__ import annotations

from typing import Any

from app import ownership

VISIBILITIES = ('private', 'tenant', 'shared')
SHARE_ROLES = ('viewer', 'operator', 'auditor', 'admin')

_ADMIN_ROLE = 'admin'
_DEFAULT_METADATA = {'owner': '', 'visibility': 'tenant', 'shared_with': []}

# {tenant: {view name: {'owner': str, 'visibility': str, 'shared_with': list}}}
SHARES: dict[str, dict[str, dict]] = {}


class SharingError(Exception):
    """A saved-view sharing operation was invalid or forbidden."""

    status = 400

    def __init__(self, message: str = '', status: int = 400):
        super().__init__(message)
        self.status = status


def _text(value: Any) -> str:
    """Normalize an optional value to a stripped string."""
    if value is None:
        return ''
    return str(value).strip()


def _require_view(tenant: Any, name: Any) -> tuple[str, str]:
    """Resolve a saved view, or fail with a 404."""
    tenant_key, name_key = _text(tenant), _text(name)
    if ownership.get_view(tenant_key, name_key) is None:
        raise SharingError(f'unknown view: {name_key}', 404)
    return tenant_key, name_key


def _metadata(tenant_key: str, name_key: str) -> dict:
    """Return a detached copy of a view's share metadata."""
    record = SHARES.get(tenant_key, {}).get(name_key)
    if record is None:
        return {
            'owner': _DEFAULT_METADATA['owner'],
            'visibility': _DEFAULT_METADATA['visibility'],
            'shared_with': list(_DEFAULT_METADATA['shared_with']),
        }
    visibility = _text(record.get('visibility'))
    if visibility not in VISIBILITIES:
        visibility = _DEFAULT_METADATA['visibility']
    return {
        'owner': _text(record.get('owner')),
        'visibility': visibility,
        'shared_with': sorted({
            _text(role) for role in (record.get('shared_with') or [])
            if _text(role) in SHARE_ROLES
        }),
    }


def _can_read(metadata: dict, subject: str, role: str) -> bool:
    if role == _ADMIN_ROLE or metadata['visibility'] == 'tenant':
        return True
    if metadata['visibility'] == 'shared' and role in metadata['shared_with']:
        return True
    return bool(subject) and metadata['owner'] == subject


def _can_write(metadata: dict, subject: str, role: str) -> bool:
    if role == _ADMIN_ROLE or not metadata['owner']:
        return True
    return bool(subject) and metadata['owner'] == subject


def _view_dict(tenant_key: str, name_key: str) -> dict:
    view = ownership.get_view(tenant_key, name_key)
    if view is None:  # pragma: no cover - _require_view normally catches this
        raise SharingError(f'unknown view: {name_key}', 404)
    return view.to_dict()


def access(tenant: str, name: str, subject: str = '', role: str = '') -> dict:
    """Describe one view's sharing metadata and the caller's permissions."""
    tenant_key, name_key = _require_view(tenant, name)
    metadata = _metadata(tenant_key, name_key)
    subject, role = _text(subject), _text(role)
    return {
        'tenant': tenant_key,
        'name': name_key,
        'owner': metadata['owner'],
        'visibility': metadata['visibility'],
        'shared_with': list(metadata['shared_with']),
        'can_read': _can_read(metadata, subject, role),
        'can_write': _can_write(metadata, subject, role),
        'read_only': True,
    }


def visible_views(tenant: str, subject: str = '', role: str = '') -> list[dict]:
    """Return readable saved views for ``tenant``, with share metadata."""
    tenant_key = _text(tenant)
    subject, role = _text(subject), _text(role)
    result = []
    for view in ownership.list_views(tenant_key):
        metadata = _metadata(tenant_key, view['name'])
        if not _can_read(metadata, subject, role):
            continue
        item = dict(view)
        item.update({
            'owner': metadata['owner'],
            'visibility': metadata['visibility'],
            'shared_with': list(metadata['shared_with']),
            'can_write': _can_write(metadata, subject, role),
        })
        result.append(item)
    return sorted(result, key=lambda item: item['name'])


def ensure_read(tenant: str, name: str, subject: str = '', role: str = '') -> dict:
    """Return the saved view if the caller may read it, otherwise raise 403."""
    tenant_key, name_key = _require_view(tenant, name)
    if not access(tenant_key, name_key, subject, role)['can_read']:
        raise SharingError(f'view is not readable: {name_key}', 403)
    return _view_dict(tenant_key, name_key)


def ensure_write(tenant: str, name: str, subject: str = '', role: str = '') -> dict:
    """Return the saved view if the caller may change it, otherwise raise 403."""
    tenant_key, name_key = _require_view(tenant, name)
    if not access(tenant_key, name_key, subject, role)['can_write']:
        raise SharingError(f'view is not writable: {name_key}', 403)
    return _view_dict(tenant_key, name_key)


def claim_view(tenant: str, name: str, subject: str, role: str = '') -> dict:
    """Set an unowned view's owner; only an admin may take over an owner."""
    tenant_key, name_key = _require_view(tenant, name)
    subject = _text(subject)
    if not subject:
        raise SharingError('subject must be a non-empty string', 400)
    metadata = _metadata(tenant_key, name_key)
    if metadata['owner'] and metadata['owner'] != subject and _text(role) != _ADMIN_ROLE:
        raise SharingError(f'view is owned by {metadata["owner"]}', 409)
    SHARES.setdefault(tenant_key, {})[name_key] = {
        'owner': subject,
        'visibility': metadata['visibility'],
        'shared_with': list(metadata['shared_with']),
    }
    return access(tenant_key, name_key, subject, role)


def share_view(
    tenant: str,
    name: str,
    visibility: str,
    shared_with: Any = None,
    owner: Any = None,
    subject: str = '',
    role: str = '',
) -> dict:
    """Update a view's visibility, shared roles and (as admin) its owner."""
    tenant_key, name_key = _require_view(tenant, name)
    ensure_write(tenant_key, name_key, subject, role)

    visibility = _text(visibility)
    if visibility not in VISIBILITIES:
        raise SharingError(f'unknown visibility: {visibility}', 400)

    if shared_with is None:
        requested: list[str] = []
    elif isinstance(shared_with, (str, bytes)) or not hasattr(shared_with, '__iter__'):
        raise SharingError('shared_with must be a list of roles', 400)
    else:
        requested = []
        for item in shared_with:
            share_role = _text(item)
            if share_role not in SHARE_ROLES:
                raise SharingError(f'unknown share role: {share_role}', 400)
            if share_role not in requested:
                requested.append(share_role)

    if visibility == 'shared' and not requested:
        raise SharingError('shared views require at least one role', 400)
    if visibility != 'shared':
        requested = []

    metadata = _metadata(tenant_key, name_key)
    if owner is not None and (not isinstance(owner, str) or not owner.strip()):
        raise SharingError('owner must be a non-empty string', 400)
    new_owner = metadata['owner'] if owner is None else _text(owner)
    if new_owner != metadata['owner'] and _text(role) != _ADMIN_ROLE:
        raise SharingError('only an admin may change the owner', 403)

    SHARES.setdefault(tenant_key, {})[name_key] = {
        'owner': new_owner,
        'visibility': visibility,
        'shared_with': sorted(requested),
    }
    return access(tenant_key, name_key, subject, role)


def reset() -> None:
    """Drop every share record (used by tests and process restarts)."""
    SHARES.clear()
