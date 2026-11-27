"""Phase 15 tenant lifecycle with export on disable/delete.

Tenant records are stored through the opt-in JSON persistence layer. Unknown
tenants remain active so earlier phase previews behave exactly as before; only
explicitly disabled or deleted tenants are denied. Audit events are append-only
and are exported but never secretly rewritten.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from typing import Any, Optional

from app import persistence

FORMAT = 'peacloud-tenant-record-v1'
EXPORT_FORMAT = 'peacloud-tenant-export-v1'
STORE_ENV = 'PEACLOUD_TENANT_FILE'
ACTIVE = 'active'
DISABLED = 'disabled'
DELETED = 'deleted'
STATES = (ACTIVE, DISABLED, DELETED)

store = persistence.JsonStore(STORE_ENV, 'tenants')


class TenantError(Exception):
    """Invalid tenant lifecycle operation."""

    def __init__(self, message: Any, status: int = 400):
        super().__init__(str(message))
        self.status = int(status)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def _stable(value: Any) -> Any:
    """Remove call-time timestamps so repeated exports hash identically."""

    if isinstance(value, dict):
        return {
            key: _stable(item) for key, item in value.items()
            if key not in {'exported_at', 'generated_at'}
        }
    if isinstance(value, (list, tuple)):
        return [_stable(item) for item in value]
    return value


def _name(value: Any) -> str:
    name = str(value or '').strip()
    if not name or len(name) > 128:
        raise TenantError('tenant name must be 1-128 characters')
    return name


def _records() -> dict:
    return copy.deepcopy(store.read('__index__') or {})


def _record(name: str) -> Optional[dict]:
    records = _records()
    value = records.get('tenants', {}).get(name)
    return value if isinstance(value, dict) else None


def get(name: Any) -> dict:
    tenant = _name(name)
    record = _record(tenant)
    if record is None:
        raise TenantError(f'tenant not found: {tenant}', 404)
    return copy.deepcopy(record)


def tenants() -> list[dict]:
    records = _records().get('tenants', {})
    return [
        copy.deepcopy(value) for _, value in sorted(records.items())
        if isinstance(value, dict)
    ]


def create(name: Any, metadata: Optional[dict] = None) -> dict:
    tenant = _name(name)
    if metadata is not None and not isinstance(metadata, dict):
        raise TenantError('metadata must be a mapping')
    records = _records()
    bucket = records.setdefault('tenants', {})
    if tenant in bucket:
        raise TenantError(f'tenant already exists: {tenant}', 409)
    record = {
        'format': FORMAT,
        'name': tenant,
        'status': ACTIVE,
        'metadata': copy.deepcopy(metadata or {}),
        'created_at': time.time(),
    }
    bucket[tenant] = record
    store.replace('__index__', records)
    return copy.deepcopy(record)


def set_state(name: Any, enabled: bool) -> dict:
    tenant = _name(name)
    record = _record(tenant)
    if record is None:
        raise TenantError(f'tenant not found: {tenant}', 404)
    if record['status'] == DELETED:
        raise TenantError('deleted tenants cannot be re-enabled', 403)
    record['status'] = ACTIVE if enabled else DISABLED
    record['updated_at'] = time.time()
    records = _records()
    records.setdefault('tenants', {})[tenant] = record
    store.replace('__index__', records)
    return copy.deepcopy(record)


def ensure_active(name: Any) -> None:
    tenant = _name(name)
    record = _record(tenant)
    if record is None:
        return
    status = str(record.get('status') or ACTIVE)
    if status == DISABLED:
        raise TenantError(f'tenant is disabled: {tenant}', 403)
    if status == DELETED:
        raise TenantError(f'tenant is deleted: {tenant}', 403)


def _safe_collect(fn):
    try:
        return fn()
    except Exception as exc:  # export must survive modules that are not initialized
        return {'error': str(exc)}


def export(tenant: Any) -> dict:
    """Assemble a deterministic export before disable/delete or on request."""

    name = _name(tenant)
    from app import audit_chain, cost_proof, identity, policy_bundles, snapshots, view_sharing

    record = _record(name) or {
        'format': FORMAT, 'name': name, 'status': ACTIVE, 'metadata': {},
    }
    document = {
        'format': EXPORT_FORMAT,
        'tenant': name,
        'tenant_record': copy.deepcopy(record),
        'identity': _safe_collect(lambda: identity.export(name)),
        'cost_proof': _safe_collect(lambda: cost_proof.export_bundle(name)),
        'views': _safe_collect(lambda: {
            'shares': copy.deepcopy(view_sharing.SHARES.get(name, {})),
        }),
        'bundles': _safe_collect(lambda: [
            {'name': item['name']} for item in policy_bundles.list_bundles()
        ]),
        'snapshots': _safe_collect(lambda: snapshots.list_snapshots(name)),
        'audit_chain': _safe_collect(lambda: audit_chain.export_chain(name)),
        'exported_at': time.time(),
    }
    return {
        **document,
        'content_hash': hashlib.sha256(
            _canonical(_stable(document)).encode('utf-8')
        ).hexdigest(),
        'read_only': True,
    }


def _archive(name: str, exported: dict) -> None:
    records = _records()
    bucket = records.setdefault('exports', {})
    history = bucket.setdefault(name, [])
    history.append(exported)
    bucket[name] = history[-20:]
    store.replace('__index__', records)


def archive_export(name: Any) -> dict:
    tenant = _name(name)
    exported = export(tenant)
    _archive(tenant, exported)
    return exported


def delete(name: Any, confirm: bool = False) -> dict:
    """Mark a tenant deleted after archiving an export. No silent purge."""

    tenant = _name(name)
    if confirm is not True:
        raise TenantError('confirm=true is required to delete a tenant', 400)
    record = _record(tenant)
    if record is None:
        raise TenantError(f'tenant not found: {tenant}', 404)
    exported = export(tenant)
    _archive(tenant, exported)

    from app import cost_proof, identity
    identity.purge(tenant)
    cost_proof.purge(tenant)

    record['status'] = DELETED
    record['deleted_at'] = time.time()
    records = _records()
    records.setdefault('tenants', {})[tenant] = record
    store.replace('__index__', records)
    return {
        'tenant': tenant,
        'status': DELETED,
        'export': exported,
        'note': (
            'Local identity and cost-proof state were cleared. The append-only '
            'audit chain and archived export remain for operator retention.'
        ),
    }


def exports(name: Any) -> list[dict]:
    tenant = _name(name)
    return copy.deepcopy(_records().get('exports', {}).get(tenant, []))


def reset() -> None:
    store.reset()
