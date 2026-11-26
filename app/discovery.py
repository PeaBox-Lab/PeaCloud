"""Explicit, read-only multi-account/project discovery configuration registry.

Sources are only the definitions explicitly configured in
``PEACLOUD_DISCOVERY_SOURCES`` or added through :func:`create_source`: nothing
is auto-discovered.  This module is read-only -- it makes no provider calls,
refreshes no inventory, invents no credentials and writes no provider state.
Adapter availability is checked locally by building a provider from a plan
spec (SDK imports stay lazy inside the adapters).  No heuristic of any kind is
applied: a plan is a description of configured scopes, not authoritative
account inventory, an account grant or automatic discovery.
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from app import providers
from app.providers import build_provider

DISCOVERY_ENV = 'PEACLOUD_DISCOVERY_SOURCES'

KINDS = ('aws', 'azure', 'gcp', 'kubernetes')

SCOPE_KEYS = {
    'aws': ('account', 'role_arn', 'regions'),
    'azure': ('subscription', 'resource_groups'),
    'gcp': ('project', 'zones'),
    'kubernetes': ('context', 'cluster_name', 'in_cluster'),
}

_REQUIRED_SCOPE_KEY = {
    'aws': 'account',
    'azure': 'subscription',
    'gcp': 'project',
}

_NAME_RE = re.compile(r'^[A-Za-z0-9_.-]+$')

PLAN_NOTE = 'Plan only: no provider is queried and no inventory is refreshed.'

# Keep a module-level alias so callers (and tests) can replace build_provider
# here while still honouring a replacement on the providers registry itself.
_ORIGINAL_BUILD_PROVIDER = build_provider

_SOURCES: dict[tuple[str, str], 'Source'] = {}
_LOAD_ERRORS: list[str] = []
_LOADED = False


class DiscoveryError(Exception):
    """Invalid discovery configuration, or a source that cannot be found."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = int(status)


@dataclass
class Source:
    """One explicitly configured, tenant-scoped read-only source."""

    name: str
    kind: str
    tenant: str
    scope: dict
    description: str = ''
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Return a detached JSON-ready copy, flagged as validated."""
        data = {
            'name': self.name,
            'kind': self.kind,
            'tenant': self.tenant,
            'scope': copy.deepcopy(self.scope),
            'description': self.description,
            'created_at': self.created_at,
        }
        data['valid'] = True
        return data


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _validate_tenant(tenant: Any) -> str:
    if not isinstance(tenant, str) or not tenant.strip():
        raise DiscoveryError('tenant must be a non-empty string')
    return tenant.strip()


def _validate_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise DiscoveryError('name must be a non-empty string')
    name = name.strip()
    if len(name) > 64:
        raise DiscoveryError('name must be at most 64 characters')
    if not _NAME_RE.fullmatch(name):
        raise DiscoveryError('name may contain only letters, digits, -, _ and .')
    return name


def _validate_kind(kind: Any) -> str:
    if not isinstance(kind, str) or kind.strip().lower() not in KINDS:
        raise DiscoveryError(f'unknown source kind: {kind!r}')
    return kind.strip().lower()


def _non_empty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_scope(kind: str, scope: Any) -> dict:
    """Accept only recognized keys with string / list-of-string values."""
    if scope is None:
        scope = {}
    if not isinstance(scope, dict):
        raise DiscoveryError('scope must be a mapping')

    allowed = frozenset(SCOPE_KEYS[kind])
    cleaned: dict[str, Any] = {}
    for key, value in scope.items():
        if key not in allowed:
            raise DiscoveryError(f'unknown {kind} scope key: {key}')
        if key == 'in_cluster':
            if not isinstance(value, bool):
                raise DiscoveryError('scope.in_cluster must be a bool')
            cleaned[key] = value
        elif isinstance(value, str):
            if not value.strip():
                raise DiscoveryError(f'scope.{key} must be a non-empty string')
            cleaned[key] = value
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            cleaned[key] = list(value)
        else:
            raise DiscoveryError(f'scope.{key} must be a string or a list of strings')

    if kind == 'kubernetes':
        if not (_non_empty_text(cleaned.get('context')) or _non_empty_text(cleaned.get('cluster_name'))):
            raise DiscoveryError('kubernetes requires scope.context or scope.cluster_name')
    else:
        required = _REQUIRED_SCOPE_KEY[kind]
        if not _non_empty_text(cleaned.get(required)):
            raise DiscoveryError(f'{kind} requires scope.{required}')
    return cleaned


def _validate_description(description: Any) -> str:
    if description is None:
        return ''
    if not isinstance(description, str):
        raise DiscoveryError('description must be a string')
    return description


def _validate_created_at(created_at: Any) -> float:
    if created_at is None:
        return time.time()
    if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
        raise DiscoveryError('created_at must be a number')
    return float(created_at)


def _build_source(
    tenant: Any,
    name: Any,
    kind: Any,
    scope: Any,
    description: Any,
    created_at: Any,
) -> Source:
    validated_kind = _validate_kind(kind)
    return Source(
        name=_validate_name(name),
        kind=validated_kind,
        tenant=_validate_tenant(tenant),
        scope=_validate_scope(validated_kind, scope),
        description=_validate_description(description),
        created_at=_validate_created_at(created_at),
    )


# ---------------------------------------------------------------------------
# Lazy environment registry
# ---------------------------------------------------------------------------

def _ensure_loaded() -> None:
    """Parse the env registry once; malformed configuration is non-fatal."""
    global _LOADED
    if _LOADED:
        return
    _LOADED = True  # never re-parse on repeated errors

    raw = os.getenv(DISCOVERY_ENV, '')
    if not raw or not raw.strip():
        return
    try:
        entries = json.loads(raw)
    except (TypeError, ValueError) as exc:
        _LOAD_ERRORS.append(f'Invalid {DISCOVERY_ENV} JSON: {exc}')
        return
    if not isinstance(entries, list):
        _LOAD_ERRORS.append(f'{DISCOVERY_ENV} must be a JSON array')
        return

    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            _LOAD_ERRORS.append(f'Entry {index} is not a mapping')
            continue
        tenant = entry.get('tenant')
        if not isinstance(tenant, str) or not tenant.strip():
            _LOAD_ERRORS.append(f'Entry {index} is missing tenant')
            continue
        try:
            source = _build_source(
                tenant=tenant,
                name=entry.get('name'),
                kind=entry.get('kind', entry.get('type')),
                scope=entry.get('scope', entry.get('config')),
                description=entry.get('description', ''),
                created_at=entry.get('created_at'),
            )
        except DiscoveryError as exc:
            _LOAD_ERRORS.append(f'Entry {index}: {exc}')
            continue
        _SOURCES[(source.tenant, source.name)] = source


def load_errors() -> list[str]:
    """Return a detached copy of the non-fatal configuration load errors."""
    _ensure_loaded()
    return list(_LOAD_ERRORS)


def reset() -> None:
    """Clear the registry and errors so the environment is parsed again."""
    global _LOADED
    _SOURCES.clear()
    _LOAD_ERRORS.clear()
    _LOADED = False


# ---------------------------------------------------------------------------
# Public registry API
# ---------------------------------------------------------------------------

def _visible_sources(tenant: str) -> list[Source]:
    _ensure_loaded()
    found = [source for (owner, _), source in _SOURCES.items() if owner in (tenant, '*')]
    return sorted(found, key=lambda source: (source.name, source.tenant))


def list_sources(tenant: str) -> list[dict]:
    """Return tenant and wildcard sources, sorted by name, as detached dicts."""
    return [source.to_dict() for source in _visible_sources(_validate_tenant(tenant))]


def get_source(name: str, tenant: str) -> Optional[Source]:
    """Return the tenant-specific source for ``name``, else the wildcard one."""
    _ensure_loaded()
    return _SOURCES.get((tenant, name)) or _SOURCES.get(('*', name))


def create_source(
    tenant: str,
    name: str,
    kind: str,
    scope: Optional[dict] = None,
    description: str = '',
    admin: bool = False,
) -> dict:
    """Validate and store one explicit source definition (no provider calls).

    ``admin`` is accepted for API symmetry; the privileged operation is
    deleting a wildcard (``'*'``) source.
    """
    _ensure_loaded()
    tenant = _validate_tenant(tenant)
    name = _validate_name(name)
    if (tenant, name) in _SOURCES:
        raise DiscoveryError(f'source already exists: {name}', status=409)
    source = _build_source(tenant, name, kind, scope, description, None)
    _SOURCES[(tenant, source.name)] = source
    return source.to_dict()


def delete_source(name: str, tenant: str, admin: bool = False) -> bool:
    """Delete a source definition; wildcard sources require ``admin``."""
    _ensure_loaded()
    source = _SOURCES.get((tenant, name)) or _SOURCES.get(('*', name))
    if source is None:
        return False
    if source.tenant == '*' and not admin:
        raise DiscoveryError(
            f'source {name} is shared and requires admin to delete', status=403,
        )
    del _SOURCES[(source.tenant, source.name)]
    return True


# ---------------------------------------------------------------------------
# Plan builder
# ---------------------------------------------------------------------------

def _provider_spec(source: Source) -> dict:
    """Convert a validated source into an inventory-style provider spec."""
    scope = source.scope
    config: dict[str, Any] = {}
    if source.kind == 'azure':
        config['subscription_id'] = scope['subscription']
        for key in SCOPE_KEYS['azure']:
            if key in scope and key != 'subscription':
                config[key] = copy.deepcopy(scope[key])
    elif source.kind == 'gcp':
        for key in SCOPE_KEYS['gcp']:
            if key in scope:
                config[key] = copy.deepcopy(scope[key])
    elif source.kind == 'aws':
        for key in SCOPE_KEYS['aws']:
            if key in scope:
                config[key] = copy.deepcopy(scope[key])
    elif source.kind == 'kubernetes':
        if 'cluster_name' in scope:
            config['cluster_name'] = copy.deepcopy(scope['cluster_name'])
        elif 'context' in scope:
            config['cluster_name'] = copy.deepcopy(scope['context'])
        if 'in_cluster' in scope:
            config['in_cluster'] = scope['in_cluster']
    return {
        'name': source.name,
        'type': source.kind,
        'tenant': source.tenant,
        'config': config,
    }


def _build_provider_for_plan(spec: dict):
    """Use whichever build_provider entry point the caller replaced."""
    builder = build_provider
    if builder is _ORIGINAL_BUILD_PROVIDER:
        builder = providers.build_provider
    return builder(spec)


def plan(tenant: str) -> dict:
    """Build a read-only plan of configured scopes and local adapter support.

    This is not an account grant and not automatic discovery: no provider is
    queried, no credential is invented and no inventory is refreshed.
    """
    tenant = _validate_tenant(tenant)
    rows: list[dict] = []
    for source in _visible_sources(tenant):
        spec = _provider_spec(source)
        supported, reason = True, ''
        try:
            _build_provider_for_plan(spec)
        except Exception as exc:
            supported = False
            reason = str(exc)
        rows.append({
            'name': source.name,
            'kind': source.kind,
            'tenant': source.tenant,
            'scope': copy.deepcopy(source.scope),
            'spec': spec,
            'supported': supported,
            'reason': reason,
        })

    supported_count = sum(1 for row in rows if row['supported'])
    return {
        'tenant': tenant,
        'source_count': len(rows),
        'sources': rows,
        'supported': supported_count,
        'unsupported': len(rows) - supported_count,
        'read_only': True,
        'note': PLAN_NOTE,
    }
