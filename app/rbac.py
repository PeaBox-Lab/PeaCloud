"""Centralized RBAC decisions for saved views, shares and bundles.

Existing routes keep their own permission dependencies; this module adds one
explicit decision surface for delegated identity roles. It is policy
scaffolding, not a replacement for route-level enforcement.
"""

from __future__ import annotations

import copy
from typing import Any, Optional

ROLE_RANK = {'viewer': 0, 'operator': 1, 'auditor': 2, 'admin': 3}
POLICIES = {
    'view:read': {
        'permissions': ['resources:read'],
        'note': 'Owner, tenant-visible, explicitly shared role, or admin.',
    },
    'view:share': {
        'permissions': ['job:create'],
        'note': 'Owner or admin only; viewer/auditor cannot share.',
    },
    'bundle:evaluate': {
        'permissions': ['resources:read'],
        'note': 'Quarantined bundles are denied.',
    },
    'bundle:apply': {
        'permissions': ['job:create'],
        'note': 'Operator/admin only; attested tier may be required by config.',
    },
    'tenant:manage': {
        'permissions': ['tenant:read'],
        'note': 'Admin-only tenant lifecycle.',
    },
    'identity:provision': {
        'permissions': ['tenant:read'],
        'note': 'Admin-only SCIM provisioning.',
    },
}


class RbacError(Exception):
    """A denied RBAC decision."""


def policies() -> dict:
    return {
        'format': 'peacloud-rbac-policy-v1',
        'policies': copy.deepcopy(POLICIES),
        'role_rank': copy.deepcopy(ROLE_RANK),
        'read_only': True,
    }


def decision(principal: Any, resource: str, action: str,
             metadata: Optional[dict] = None) -> dict:
    """Return a deterministic allow/deny decision for a principal."""

    key = f'{resource}:{action}'
    policy = POLICIES.get(key)
    if policy is None:
        return {
            'allowed': False, 'reason': f'unknown policy {key}',
            'resource': resource, 'action': action,
        }
    meta = metadata or {}
    role = str(getattr(principal, 'role', '') or '').lower()
    permissions = set(getattr(principal, 'permissions', frozenset()) or set())
    subject = str(getattr(principal, 'subject', '') or '')
    tenant = str(getattr(principal, 'tenant', '') or '')
    missing = [item for item in policy['permissions'] if item not in permissions]
    allowed = not missing
    reason = 'permission granted' if allowed else 'missing ' + ', '.join(missing)

    if allowed and key == 'view:read':
        visible = (
            role == 'admin'
            or meta.get('owner') == subject
            or str(meta.get('visibility', 'private')) == 'tenant'
            or role in (meta.get('shared_with') or [])
        )
        if not visible or str(meta.get('tenant') or tenant) != tenant:
            allowed, reason = False, 'view is not visible to this principal'
    elif allowed and key == 'view:share':
        if role not in {'admin', 'operator'}:
            allowed, reason = False, 'view sharing requires operator or admin'
        elif meta.get('owner') not in {subject, None, ''} and role != 'admin':
            allowed, reason = False, 'only the owner or admin can share this view'
    elif allowed and key == 'bundle:evaluate':
        if meta.get('quarantined') is True:
            allowed, reason = False, 'bundle is quarantined'
    elif allowed and key == 'bundle:apply':
        if role not in {'operator', 'admin'}:
            allowed, reason = False, 'bundle apply requires operator or admin'
        elif meta.get('require_attested') and str(meta.get('tier', 'community')) not in {
            'attested', 'signed',
        }:
            allowed, reason = False, 'an attested or signed bundle tier is required'

    return {
        'allowed': allowed,
        'reason': reason,
        'resource': resource,
        'action': action,
        'role': role,
        'tenant': tenant,
        'required_permissions': list(policy['permissions']),
        'read_only': True,
    }


def enforce(principal: Any, resource: str, action: str,
            metadata: Optional[dict] = None) -> dict:
    result = decision(principal, resource, action, metadata)
    if not result['allowed']:
        raise RbacError(result['reason'])
    return result
