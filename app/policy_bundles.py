"""Declarative, offline policy bundles evaluated against tenant inventory.

A bundle is a JSON-friendly description of a few simple checks.  Validating,
registering, verifying, evaluating or exporting a bundle never loads code,
contacts a provider, writes findings, or touches the global rule registry in
:mod:`app.policy`.  Evaluation only returns read-only finding dicts.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Optional

from app import inventory
from app.policy import SEVERITIES

logger = logging.getLogger(__name__)


class BundleError(Exception):
    """Raised when a bundle spec is invalid or a bundle request cannot be met."""


ALLOWED_FIELDS = (
    'name', 'provider', 'type', 'region', 'state', 'source',
    'tags.owner', 'tags.team', 'tags.cost_center', 'tags.environment',
)
ALLOWED_OPERATORS = ('eq', 'ne', 'in', 'not_in', 'contains', 'exists')

_VERSION_RE = re.compile(r'^\d+\.\d+\.\d+([-A-Za-z0-9.]+)?$')
_CHECKSUM_RE = re.compile(r'^[0-9a-fA-F]{64}$')


@dataclass
class Bundle:
    """A validated, declarative bundle description."""

    name: str
    version: str
    description: str
    author: str
    rules: list[dict]
    checksum: str
    trust: str = 'community'
    enabled: bool = True
    source: str = 'builtin'

    def __post_init__(self) -> None:
        self.name = str(self.name or '').strip()
        self.version = str(self.version or '').strip()
        self.description = str(self.description or '').strip()
        self.author = str(self.author or '').strip()
        self.checksum = str(self.checksum or '').strip().lower()
        self.trust = str(self.trust or 'community').strip()
        self.source = str(self.source or 'builtin').strip()
        self.enabled = bool(self.enabled)
        self.rules = copy.deepcopy(list(self.rules or []))

    def to_dict(self) -> dict:
        """Return a detached, JSON-friendly copy of this bundle."""

        return {
            'name': self.name,
            'version': self.version,
            'description': self.description,
            'author': self.author,
            'rules': copy.deepcopy(self.rules),
            'checksum': self.checksum,
            'trust': self.trust,
            'enabled': self.enabled,
            'source': self.source,
        }

    def __getitem__(self, key: str):
        return self.to_dict()[key]

    def get(self, key: str, default=None):
        return self.to_dict().get(key, default)


def _required_text(spec: dict, key: str, subject: str = 'Bundle') -> str:
    value = spec.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BundleError(f"{subject} '{key}' must be a non-empty string")
    return value.strip()


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _checksum(spec: dict) -> str:
    """Deterministic SHA-256 over the canonical name/version/rules payload."""

    payload = {
        'name': spec.get('name'),
        'version': spec.get('version'),
        'rules': spec.get('rules'),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _validate_value(operator: str, value, rule_name: str):
    if operator == 'exists':
        # 'exists' is about the observed field, so a declared value is ignored.
        return None
    if operator in ('in', 'not_in'):
        if not isinstance(value, list):
            raise BundleError(f"Rule '{rule_name}' needs a list value for '{operator}'")
        items = []
        for item in value:
            if isinstance(item, str):
                if not item.strip():
                    raise BundleError(f"Rule '{rule_name}' has an empty value item")
                items.append(item.strip())
            elif _is_number(item):
                items.append(copy.deepcopy(item))
            else:
                raise BundleError(
                    f"Rule '{rule_name}' value items must be strings or numbers"
                )
        return items
    if isinstance(value, str):
        if not value.strip():
            raise BundleError(f"Rule '{rule_name}' needs a non-empty value")
        return value.strip()
    if _is_number(value):
        return copy.deepcopy(value)
    raise BundleError(
        f"Rule '{rule_name}' needs a string or number value for '{operator}'"
    )


def _normalize_rule(raw) -> dict:
    if not isinstance(raw, dict):
        raise BundleError('Each bundle rule must be a dict')
    name = _required_text(raw, 'name', subject='Rule')
    description = _required_text(raw, 'description', subject='Rule')
    severity = _required_text(raw, 'severity', subject='Rule')
    if severity not in SEVERITIES:
        raise BundleError(f"Rule '{name}' has invalid severity: {severity!r}")
    field_name = _required_text(raw, 'field', subject='Rule')
    if field_name not in ALLOWED_FIELDS:
        raise BundleError(f"Rule '{name}' has unsupported field: {field_name!r}")
    operator = _required_text(raw, 'operator', subject='Rule')
    if operator not in ALLOWED_OPERATORS:
        raise BundleError(f"Rule '{name}' has unsupported operator: {operator!r}")
    return {
        'name': name,
        'description': description,
        'severity': severity,
        'field': field_name,
        'operator': operator,
        'value': _validate_value(operator, raw.get('value'), name),
    }


def validate_bundle(spec: dict) -> dict:
    """Validate a bundle spec and return a normalized, detached dict."""

    if not isinstance(spec, dict):
        raise BundleError('Bundle spec must be a dict')

    name = _required_text(spec, 'name')
    version = _required_text(spec, 'version')
    description = _required_text(spec, 'description')
    author = _required_text(spec, 'author')

    if not _VERSION_RE.match(version):
        raise BundleError(
            f"Invalid version '{version}'; expected X.Y.Z with an optional suffix"
        )

    checksum = _required_text(spec, 'checksum')
    if not _CHECKSUM_RE.match(checksum):
        raise BundleError('Invalid checksum; expected 64 hexadecimal characters')

    raw_rules = spec.get('rules')
    if not isinstance(raw_rules, list) or not raw_rules:
        raise BundleError("'rules' must be a non-empty list")

    rules: list[dict] = []
    seen: set[str] = set()
    for raw in raw_rules:
        rule = _normalize_rule(raw)
        if rule['name'] in seen:
            raise BundleError(f"Duplicate rule name: {rule['name']}")
        seen.add(rule['name'])
        rules.append(rule)

    trust = spec.get('trust', 'community')
    source = spec.get('source', 'builtin')
    enabled = spec.get('enabled', True)
    if not isinstance(trust, str) or not trust.strip():
        raise BundleError("'trust' must be a non-empty string")
    if not isinstance(source, str) or not source.strip():
        raise BundleError("'source' must be a non-empty string")
    if not isinstance(enabled, bool):
        raise BundleError("'enabled' must be a bool")

    return {
        'name': name,
        'version': version,
        'description': description,
        'author': author,
        'rules': rules,
        'checksum': checksum.lower(),
        'trust': trust.strip(),
        'enabled': enabled,
        'source': source.strip(),
    }


# Registry of validated bundles keyed by name.  Values are detached copies.
bundles: dict[str, Bundle] = {}
_registry_lock = threading.RLock()


def _builtin_specs() -> list[dict]:
    """Build the built-in catalog with deterministic, content-based checksums."""

    definitions = (
        (
            'baseline-v1',
            '1.0.0',
            'Baseline owner and state checks for every resource.',
            'PeaCloud Core',
            (
                {
                    'name': 'owner-required',
                    'description': 'Resources carrying an owner tag are flagged for review.',
                    'severity': 'medium',
                    'field': 'tags.owner',
                    'operator': 'exists',
                },
                {
                    'name': 'stopped-instance',
                    'description': 'Stopped resources are flagged for review.',
                    'severity': 'low',
                    'field': 'state',
                    'operator': 'eq',
                    'value': 'stopped',
                },
            ),
        ),
        (
            'cost-hygiene-v1',
            '1.0.0',
            'Basic cost hygiene checks for tagged and named resources.',
            'PeaCloud Core',
            (
                {
                    'name': 'team-required',
                    'description': 'Resources carrying a team tag are flagged for review.',
                    'severity': 'medium',
                    'field': 'tags.team',
                    'operator': 'exists',
                },
                {
                    'name': 'named-resource',
                    'description': 'Resources with a name are flagged for review.',
                    'severity': 'low',
                    'field': 'name',
                    'operator': 'exists',
                },
            ),
        ),
    )

    specs: list[dict] = []
    for name, version, description, author, rules in definitions:
        spec = {
            'name': name,
            'version': version,
            'description': description,
            'author': author,
            'rules': copy.deepcopy(list(rules)),
            'checksum': '0' * 64,  # placeholder, replaced from normalized content
            'trust': 'community',
            'enabled': True,
            'source': 'builtin',
        }
        normalized = validate_bundle(spec)
        normalized['checksum'] = _checksum(normalized)
        specs.append(normalized)
    return specs


def clear() -> None:
    """Reset the registry to the built-in catalog only."""

    with _registry_lock:
        bundles.clear()
        for spec in _builtin_specs():
            parsed = Bundle(**validate_bundle(spec))
            bundles[parsed.name] = parsed


def reset() -> None:
    """Restore the built-in catalog, discarding all custom registrations."""

    clear()


def register_bundle(spec: dict, replace: bool = False) -> Bundle:
    """Register a validated bundle and return an independent copy.

    Re-registering an existing name requires ``replace=True``.
    """

    parsed = Bundle(**validate_bundle(spec))
    with _registry_lock:
        if parsed.name in bundles and not replace:
            raise BundleError(
                f"Bundle '{parsed.name}' is already registered; pass replace=True"
            )
        bundles[parsed.name] = copy.deepcopy(parsed)
        return copy.deepcopy(bundles[parsed.name])


def delete_bundle(name: str) -> bool:
    """Remove a bundle from the registry, including built-ins.

    Deletion is an explicit, process-local catalog action; ``reset()`` restores
    the built-in catalog afterwards.
    """

    key = str(name or '').strip()
    with _registry_lock:
        return bundles.pop(key, None) is not None


def set_bundle_trust(name: str, trust: str) -> bool:
    """Set the deployment-local trust label on a registered bundle.

    This only records a trust decision made by a verified caller (attestation
    or public-key signature). It does not perform verification itself.
    """

    key = str(name or '').strip()
    value = str(trust or '').strip().lower()
    if not key or not value:
        return False
    with _registry_lock:
        bundle = bundles.get(key)
        if bundle is None:
            return False
        bundle.trust = value
        return True


def list_bundles(trust: Optional[str] = None, enabled_only: bool = False) -> list[dict]:
    """Return sorted, detached catalog entries, optionally filtered."""

    with _registry_lock:
        found = [copy.deepcopy(item) for item in bundles.values()]

    if trust is not None:
        wanted = str(trust).strip().lower()
        found = [item for item in found if item.trust.lower() == wanted]
    if enabled_only:
        found = [item for item in found if item.enabled]

    found.sort(key=lambda item: (item.name, item.version))
    return [item.to_dict() for item in found]


def get_bundle(name: str) -> Optional[Bundle]:
    """Return an independent copy of a registered bundle, or ``None``."""

    with _registry_lock:
        found = bundles.get(str(name or '').strip())
    return copy.deepcopy(found) if found is not None else None


def verify_checksum(name: str, observed: str) -> bool:
    """Compare an observed checksum to the catalog value in constant time."""

    bundle = get_bundle(name)
    if bundle is None or not isinstance(observed, str):
        return False
    normalized = observed.strip().lower()
    if not _CHECKSUM_RE.match(normalized):
        return False
    return hmac.compare_digest(normalized, bundle.checksum.lower())


def _resolve_field(resource: dict, field_name: str):
    if field_name.startswith('tags.'):
        wanted = field_name.split('.', 1)[1].strip().lower()
        tags = resource.get('tags')
        if not isinstance(tags, dict):
            return None
        for key, value in tags.items():
            if isinstance(key, str) and key.strip().lower() == wanted:
                return value
        return None
    return resource.get(field_name)


def _exists(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        return bool(value)
    return True


def _compare(left, right) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if _is_number(left) and _is_number(right):
        return left == right
    return type(left) is type(right) and left == right


def _matches(observed, operator: str, expected) -> bool:
    if operator == 'exists':
        return _exists(observed)
    if operator == 'eq':
        return _compare(observed, expected)
    if operator == 'ne':
        return not _compare(observed, expected)
    if operator == 'in':
        return any(_compare(observed, item) for item in expected)
    if operator == 'not_in':
        return not any(_compare(observed, item) for item in expected)
    if operator == 'contains':
        if isinstance(observed, str) and isinstance(expected, str):
            return expected.casefold() in observed.casefold()
        if isinstance(observed, dict):
            return any(_compare(key, expected) for key in observed.keys())
        if isinstance(observed, (list, tuple, set, frozenset)):
            return any(_compare(item, expected) for item in observed)
        return _compare(observed, expected)
    raise BundleError(f"Unsupported operator: {operator}")


def _evidence_value(value):
    try:
        return copy.deepcopy(value)
    except Exception:
        return str(value)


def evaluate_bundle(name: str, tenant: str, resources=None) -> dict:
    """Evaluate a bundle offline against one tenant's resources.

    Faulty resources and rules are skipped individually.  The returned finding
    dicts are read-only snapshots; nothing is stored or applied.
    """

    bundle = get_bundle(name)
    if bundle is None:
        raise BundleError(f"Unknown bundle: {name}")
    if not bundle.enabled:
        raise BundleError(f"Bundle '{bundle.name}' is disabled")
    if not isinstance(tenant, str) or not tenant.strip():
        raise BundleError("'tenant' must be a non-empty string")
    tenant_name = tenant.strip()

    if resources is None:
        resources = inventory.resource_dicts(tenant_name)

    findings: list[dict] = []
    for resource in resources or []:
        if not isinstance(resource, dict):
            logger.warning('Skipping non-dict resource in bundle evaluation')
            continue
        try:
            if resource.get('tenant') != tenant_name:
                continue
        except Exception as exc:
            logger.warning('Skipping resource with unreadable tenant: %s', exc)
            continue

        try:
            resource_id = str(resource.get('id') or resource.get('name') or 'unknown')
        except Exception as exc:
            logger.warning('Skipping resource with unreadable id: %s', exc)
            continue

        for rule in bundle.rules:
            try:
                observed = _resolve_field(resource, rule['field'])
                if not _matches(observed, rule['operator'], rule.get('value')):
                    continue
                findings.append({
                    'id': (
                        f'{tenant_name}:bundle:{bundle.name}:'
                        f"{rule['name']}:{resource_id}"
                    ),
                    'rule': f"{bundle.name}/{rule['name']}",
                    'severity': rule['severity'],
                    'resource_id': resource_id,
                    'resource_name': str(resource.get('name') or resource_id),
                    'message': f"{bundle.name}/{rule['name']}: {rule['description']}",
                    'proposed_action': None,
                    'evidence': {
                        'field': rule['field'],
                        'operator': rule['operator'],
                        'value': _evidence_value(rule.get('value')),
                        'observed': _evidence_value(observed),
                        'provider': _evidence_value(resource.get('provider')),
                        'type': _evidence_value(resource.get('type')),
                        'region': _evidence_value(resource.get('region')),
                        'state': _evidence_value(resource.get('state')),
                        'tags': _evidence_value(resource.get('tags') or {}),
                    },
                    'read_only': True,
                })
            except Exception as exc:  # one faulty rule must not abort the scan
                logger.warning(
                    'Bundle rule %r failed: %s: %s',
                    rule.get('name'), type(exc).__name__, exc,
                )
                continue

    return {
        'tenant': tenant_name,
        'bundle': bundle.name,
        'findings': findings,
        'summary': {'findings': len(findings)},
        'read_only': True,
    }


def export_bundle(name: str) -> dict:
    """Return a detached, JSON-friendly export of a registered bundle."""

    bundle = get_bundle(name)
    if bundle is None:
        raise BundleError(f"Unknown bundle: {name}")
    exported = bundle.to_dict()
    exported['format'] = 'peacloud-policy-bundle-v1'
    return exported


clear()
