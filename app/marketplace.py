"""Offline plugin marketplace catalog.

This module is a catalog of *descriptions*, not a plugin loader.  Registering a
manifest, listing it or rendering an install plan never imports, executes or
otherwise resolves the declared entrypoint.  Install plans are read-only,
approval-gated documents; applying them is deliberately out of scope.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import re
import threading
from dataclasses import dataclass
from typing import Optional

class MarketplaceError(Exception):
    """Raised when a plugin manifest or install plan is invalid."""


KNOWN_PERMISSIONS = frozenset({
    'resources:read',
    'job:read',
    'job:create',
    'metrics:read',
    'audit:read',
})

_VERSION_RE = re.compile(r'^\d+\.\d+\.\d+([-A-Za-z0-9.]+)?$')
_CHECKSUM_RE = re.compile(r'^[0-9a-fA-F]{64}$')


@dataclass
class PluginManifest:
    """A declarative, offline description of a plugin."""

    name: str
    version: str
    description: str
    author: str
    permissions: list[str]
    entrypoint: str
    checksum: str
    trust: str = 'community'
    enabled: bool = True
    source: str = 'builtin'

    def __post_init__(self) -> None:
        self.name = str(self.name or '').strip()
        self.version = str(self.version or '').strip()
        self.description = str(self.description or '').strip()
        self.author = str(self.author or '').strip()
        self.entrypoint = str(self.entrypoint or '').strip()
        self.checksum = str(self.checksum or '').strip().lower()
        self.trust = str(self.trust or 'community').strip()
        self.source = str(self.source or 'builtin').strip()
        self.permissions = [str(item).strip() for item in (self.permissions or [])]
        self.enabled = bool(self.enabled)

    def to_dict(self) -> dict:
        """Return a JSON-friendly, independent copy of the manifest."""

        return {
            'name': self.name,
            'version': self.version,
            'description': self.description,
            'author': self.author,
            'permissions': copy.deepcopy(self.permissions),
            'entrypoint': self.entrypoint,
            'checksum': self.checksum,
            'trust': self.trust,
            'enabled': self.enabled,
            'source': self.source,
        }

    def __getitem__(self, key: str):
        return self.to_dict()[key]

    def get(self, key: str, default=None):
        return self.to_dict().get(key, default)


class _Step(dict):
    """Step description that also compares equal to its ``id`` string.

    This keeps the richer dict shape for callers while allowing simple
    membership checks such as ``'verify-checksum' in plan['steps']``.
    """

    def __eq__(self, other):
        if isinstance(other, str):
            return self.get('id') == other
        return dict.__eq__(self, other)


def _required_text(spec: dict, key: str) -> str:
    value = spec.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MarketplaceError(f"'{key}' must be a non-empty string")
    return value.strip()


def validate_manifest(spec: dict) -> dict:
    """Validate a manifest dict and return its normalized representation."""

    if not isinstance(spec, dict):
        raise MarketplaceError('Manifest must be a dict')

    name = _required_text(spec, 'name')
    version = _required_text(spec, 'version')
    description = _required_text(spec, 'description')
    author = _required_text(spec, 'author')
    entrypoint = _required_text(spec, 'entrypoint')
    checksum = _required_text(spec, 'checksum')

    if not _VERSION_RE.match(version):
        raise MarketplaceError(f"Invalid version '{version}'; expected X.Y.Z with an optional suffix")

    if not _CHECKSUM_RE.match(checksum):
        raise MarketplaceError("Invalid checksum; expected 64 hexadecimal characters")

    raw_permissions = spec.get('permissions', [])
    if not isinstance(raw_permissions, list):
        raise MarketplaceError("'permissions' must be a list")

    permissions: list[str] = []
    for raw in raw_permissions:
        if not isinstance(raw, str) or not raw.strip():
            raise MarketplaceError("Every permission must be a non-empty string")
        permission = raw.strip()
        if permission in ('*', 'admin') or permission not in KNOWN_PERMISSIONS:
            raise MarketplaceError(f"Unknown or unsafe permission: {permission}")
        if permission in permissions:
            raise MarketplaceError(f"Duplicate permission: {permission}")
        permissions.append(permission)

    trust = spec.get('trust', 'community')
    source = spec.get('source', 'builtin')
    enabled = spec.get('enabled', True)
    if not isinstance(trust, str) or not trust.strip():
        raise MarketplaceError("'trust' must be a non-empty string")
    if not isinstance(source, str) or not source.strip():
        raise MarketplaceError("'source' must be a non-empty string")
    if not isinstance(enabled, bool):
        raise MarketplaceError("'enabled' must be a bool")

    return {
        'name': name,
        'version': version,
        'description': description,
        'author': author,
        'permissions': permissions,
        'entrypoint': entrypoint,
        'checksum': checksum.lower(),
        'trust': trust.strip(),
        'enabled': enabled,
        'source': source.strip(),
    }


# Registry of manifests keyed by name.  Values are PluginManifest objects that
# also support dict-style reads for API-style callers.
manifests: dict[str, PluginManifest] = {}
_registry_lock = threading.RLock()


def _builtin_specs() -> list[dict]:
    """Build deterministic built-in specs (no random checksums or timestamps)."""

    definitions = (
        (
            'demo-header-plugin',
            '0.1.0',
            'Adds a demo response header; read-only catalog entry.',
            'PeaCloud Core',
            ['resources:read'],
            'plugins/demo_header_plugin.py:register',
        ),
        (
            'cost-annotations',
            '0.2.0',
            'Describes optional cost annotation enrichment.',
            'PeaCloud Core',
            ['resources:read'],
            'plugins/cost_annotations.py:register',
        ),
        (
            'cost-estimate-handler',
            '0.3.0',
            'Describes an approval-gated cost estimate handler.',
            'PeaCloud Core',
            ['resources:read', 'job:create'],
            'plugins/cost_estimate_handler.py:register',
        ),
    )
    specs: list[dict] = []
    for name, version, description, author, permissions, entrypoint in definitions:
        digest_source = f'peacloud-builtin|{name}|{version}|{entrypoint}'.encode('utf-8')
        specs.append({
            'name': name,
            'version': version,
            'description': description,
            'author': author,
            'permissions': permissions,
            'entrypoint': entrypoint,
            'checksum': hashlib.sha256(digest_source).hexdigest(),
            'trust': 'community',
            'enabled': True,
            'source': 'builtin',
        })
    return specs


def clear() -> None:
    """Reset the registry to the built-in catalog only."""

    with _registry_lock:
        manifests.clear()
        for spec in _builtin_specs():
            parsed = PluginManifest(**validate_manifest(spec))
            manifests[parsed.name] = parsed


def register_manifest(spec: dict) -> PluginManifest:
    """Register a validated manifest and return an independent copy."""

    parsed = PluginManifest(**validate_manifest(spec))
    with _registry_lock:
        manifests[parsed.name] = copy.deepcopy(parsed)
        return copy.deepcopy(manifests[parsed.name])


def list_manifests(trust: Optional[str] = None, enabled_only: bool = False) -> list[dict]:
    """Return sorted, JSON-friendly summaries of registered manifests."""

    with _registry_lock:
        found = [copy.deepcopy(item) for item in manifests.values()]

    if trust is not None:
        wanted = str(trust).strip().lower()
        found = [item for item in found if item.trust.lower() == wanted]
    if enabled_only:
        found = [item for item in found if item.enabled]

    found.sort(key=lambda item: (item.name, item.version))
    return [item.to_dict() for item in found]


def get_manifest(name: str) -> Optional[PluginManifest]:
    """Return an independent copy of a registered manifest, or ``None``."""

    with _registry_lock:
        found = manifests.get(str(name or '').strip())
    return copy.deepcopy(found) if found is not None else None


def verify_checksum(name: str, observed: str) -> bool:
    """Compare an observed checksum with the catalog value in constant time."""

    manifest = get_manifest(name)
    if manifest is None or not isinstance(observed, str):
        return False
    normalized = observed.strip().lower()
    if not _CHECKSUM_RE.match(normalized):
        return False
    return hmac.compare_digest(normalized, manifest.checksum.lower())


def install_plan(name: str, tenant: str) -> dict:
    """Build an offline, approval-gated install plan; nothing is executed."""

    manifest = get_manifest(name)
    if manifest is None:
        raise MarketplaceError(f"Unknown plugin: {name}")
    if not isinstance(tenant, str) or not tenant.strip():
        raise MarketplaceError("'tenant' must be a non-empty string")
    tenant_name = tenant.strip()

    scope = f" for tenant '{tenant_name}'"
    steps = [
        _Step({
            'id': 'verify-checksum',
            'description': f"Read-only checksum comparison for '{manifest.name}'{scope}.",
            'read_only': True,
        }),
        _Step({
            'id': 'review-permissions',
            'description': f"Read-only review of declared permissions{scope}.",
            'read_only': True,
        }),
        _Step({
            'id': 'load-in-sandbox',
            'description': f"Read-only sandbox-loading description{scope}; no code is loaded.",
            'read_only': True,
        }),
    ]

    return {
        'name': manifest.name,
        'tenant': tenant_name,
        'manifest': manifest.to_dict(),
        'steps': steps,
        'approval_required': True,
        'executed': False,
        'reason': 'offline plan; no plugin code is loaded',
    }


clear()
