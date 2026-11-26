"""Guarded real provider apply for a self-hosted deployment.

This module is the FIRST opt-in path in PeaCloud that can change cloud state.
It never decides policy on its own: every write goes through the existing
``app.apply`` pipeline (approval token, ``confirm=true``, role/risk gates,
``PEACLOUD_ALLOW_APPLY=true``) and then through two additional gates here
(``PEACLOUD_ALLOW_PROVIDER_APPLY=true`` and an explicit source allowlist).

Provider modules expose only ungated SDK transport. Credentials come from each
SDK's ambient chain; PeaCloud never reads, stores, exports or invents them.
Redaction removes credential-shaped keys from every local record and result.

Limits stated plainly:
- ``dry-run`` remains the default adapter and ``provider-stub`` still refuses.
- Idempotency is an in-process record, NOT HA-safe and NOT cloud-side dedupe.
- Rollback is a best-effort inverse action, not a guaranteed restore.
- Capability coverage is deliberately narrow (see ``CAPABILITIES``).
- No automatic monitoring, autonomous operations or production-readiness claim.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from typing import Any, Callable, Optional

from app import apply as apply_module
from app import discovery, inventory
from app.providers import build_provider
from app.providers import aws, azure, gcp, kubernetes

ALLOW_PROVIDER_APPLY_ENV = 'PEACLOUD_ALLOW_PROVIDER_APPLY'
SOURCES_ENV = 'PEACLOUD_PROVIDER_APPLY_SOURCES'
TRUE_VALUES = frozenset({'1', 'true', 'yes', 'on'})
PROVIDERS = ('aws', 'azure', 'gcp', 'kubernetes')

# Per-provider, per-action capability matrix. Unsupported actions are refused
# before any SDK is imported or called. ``reversible`` means a best-effort
# inverse action exists, not that cloud state is guaranteed to be restored.
CAPABILITIES: dict[str, dict[str, dict]] = {
    'aws': {
        'tag_resource': {'supported': True, 'reversible': True, 'risk': 'low'},
        'start': {'supported': True, 'reversible': True, 'risk': 'medium'},
        'stop': {'supported': True, 'reversible': True, 'risk': 'medium'},
    },
    'azure': {
        'start': {'supported': True, 'reversible': True, 'risk': 'medium'},
        'stop': {'supported': True, 'reversible': True, 'risk': 'medium'},
    },
    'gcp': {
        'start': {'supported': True, 'reversible': True, 'risk': 'medium'},
        'stop': {'supported': True, 'reversible': True, 'risk': 'medium'},
    },
    'kubernetes': {},
}

_DRIVERS: dict[str, Callable[[str, str, dict], dict]] = {
    'aws': aws.apply_action,
    'azure': azure.apply_action,
    'gcp': gcp.apply_action,
    'kubernetes': kubernetes.apply_action,
}
_INVERSE = {'start': 'stop', 'stop': 'start'}
_SENSITIVE = ('token', 'secret', 'password', 'key', 'credential')
_KEEP = frozenset({'idempotency_key', 'credentials'})
_REDACTED = '[redacted]'
_SECRET_PATTERN = re.compile(
    r'(?i)\b(token|secret|password|credential|access[_-]?key)\s*[=:]\s*\S+'
)

_lock = threading.RLock()
_records: list[dict] = []
_idempotency: dict[str, dict] = {}
_load_errors: list[str] = []


class ProviderApplyError(Exception):
    """A provider apply request failed a gate, capability check or SDK call."""

    def __init__(self, message: Any, status: int = 400):
        super().__init__(str(message))
        self.status = int(status)


def _truthy(value: Any) -> bool:
    return str(value or '').strip().lower() in TRUE_VALUES


def _sensitive_name(name: Any) -> bool:
    text = str(name or '').lower()
    if text in _KEEP:
        return False
    return any(word in text for word in _SENSITIVE)


def redact(value: Any) -> Any:
    """Return a detached copy with credential-shaped keys removed."""

    if isinstance(value, dict):
        return {
            key: _REDACTED if _sensitive_name(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def _safe_message(exc: Exception) -> str:
    return _SECRET_PATTERN.sub(r'\1=REDACTED', str(exc))


def capability_matrix() -> dict:
    """Return a detached capability matrix plus explicit gate requirements."""

    return {
        'capabilities': copy.deepcopy(CAPABILITIES),
        'providers': list(PROVIDERS),
        'requirements': [
            apply_module.ALLOW_APPLY_ENV,
            ALLOW_PROVIDER_APPLY_ENV,
            SOURCES_ENV,
            'approval token + confirm=true + role/risk gate',
            "context['idempotency_key']",
        ],
        'default_adapter': 'dry-run',
        'read_only': True,
    }


def allowed_sources() -> list[str]:
    """Parse the explicit source allowlist; unset or invalid means deny all."""

    raw = str(os.getenv(SOURCES_ENV) or '').strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        with _lock:
            if not _load_errors:
                _load_errors.append(f'invalid {SOURCES_ENV}: {exc}')
        return []
    if not isinstance(parsed, list):
        return []
    result: list[str] = []
    for item in parsed:
        if isinstance(item, str) and (
            item.strip().lower() in PROVIDERS or item.strip().lower() == '*'
        ):
            result.append(item.strip().lower())
        elif isinstance(item, dict):
            kind = str(item.get('provider') or item.get('kind') or '').strip().lower()
            if kind in PROVIDERS or kind == '*':
                result.append(kind)
    return sorted(set(result))


def load_errors() -> list[str]:
    with _lock:
        return list(_load_errors)


def gate_status() -> dict:
    """Report gate state without changing anything or contacting a provider."""

    allowed = allowed_sources()
    return {
        'allow_apply_env': _truthy(os.getenv(apply_module.ALLOW_APPLY_ENV)),
        'allow_provider_apply_env': _truthy(os.getenv(ALLOW_PROVIDER_APPLY_ENV)),
        'sources': allowed,
        'enabled': bool(
            allowed
            and _truthy(os.getenv(ALLOW_PROVIDER_APPLY_ENV))
            and _truthy(os.getenv(apply_module.ALLOW_APPLY_ENV))
        ),
        'idempotency_scope': 'in-process',
        'ha_safe': False,
        'credentials': 'ambient-only',
        'load_errors': load_errors(),
        'read_only': True,
    }


def _require_gate(provider: str, action: str, tenant: str, context: dict) -> dict:
    kind = str(provider or '').strip().lower()
    if kind not in CAPABILITIES:
        raise ProviderApplyError(f'unknown provider: {provider}', 400)
    capability = CAPABILITIES[kind].get(str(action or '').strip().lower())
    if not capability or not capability.get('supported'):
        raise ProviderApplyError(
            f'unsupported apply action for {kind}: {action}', 403
        )
    gates = gate_status()
    if not gates['allow_apply_env']:
        raise ProviderApplyError(
            f'mutating adapters require {apply_module.ALLOW_APPLY_ENV}=true', 403
        )
    if not gates['allow_provider_apply_env']:
        raise ProviderApplyError(
            f'provider apply requires {ALLOW_PROVIDER_APPLY_ENV}=true', 403
        )
    if not gates['sources']:
        raise ProviderApplyError(
            f'no provider sources allowed; configure {SOURCES_ENV}', 403
        )
    if kind not in gates['sources'] and '*' not in gates['sources']:
        raise ProviderApplyError(f'provider not in apply allowlist: {kind}', 403)
    key = str((context or {}).get('idempotency_key') or '').strip()
    if not key:
        raise ProviderApplyError(
            "context['idempotency_key'] is required for provider apply", 400
        )
    return {
        'provider': kind,
        'action': str(action).strip().lower(),
        'tenant': str(tenant or '').strip(),
        'idempotency_key': key,
        'capability': capability,
    }


def _action_for(step: Any, context: dict) -> str:
    payload = getattr(step, 'payload', None)
    if not isinstance(payload, dict):
        payload = {}
    return str(payload.get('action') or getattr(step, 'kind', '') or '').strip().lower()


def credential_plan(tenant: str) -> dict:
    """Read-only expansion of configured sources for guarded apply.

    Uses safe inventory metadata and the Phase 11 discovery plan, checks local
    adapter support only, imports no SDK, makes no network call and invents no
    credentials. Per-source errors are isolated.
    """

    name = str(tenant or '').strip()
    if not name:
        raise ProviderApplyError("'tenant' must be a non-empty string", 400)

    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(spec: dict, origin: str) -> None:
        if not isinstance(spec, dict):
            return
        kind = str(spec.get('type') or '').strip().lower()
        source_name = str(spec.get('name') or kind or 'unnamed').strip()
        marker = (origin, source_name, kind)
        if marker in seen:
            return
        seen.add(marker)
        supported, reason = True, ''
        try:
            build_provider(copy.deepcopy(spec))
        except Exception as exc:
            supported, reason = False, _safe_message(exc)
        row = {
            'name': source_name,
            'provider': kind,
            'tenant': str(spec.get('tenant') or name),
            'origin': origin,
            'adapter_available': supported,
            'reason': reason,
            'credentials': 'ambient-only',
            'actions': sorted(CAPABILITIES.get(kind, {})),
            'apply_allowed': kind in allowed_sources() or '*' in allowed_sources(),
        }
        rows.append(redact(row))

    for spec in inventory.sources():
        add(spec, 'inventory')
    try:
        discovery_rows = discovery.plan(name).get('sources') or []
    except Exception as exc:
        discovery_rows = []
        with _lock:
            _load_errors.append(f'discovery plan error: {_safe_message(exc)}')
    for row in discovery_rows:
        if isinstance(row, dict):
            add(row.get('spec'), 'discovery')

    rows.sort(key=lambda item: (item['origin'], item['name'], item['provider']))
    return {
        'tenant': name,
        'sources': rows,
        'source_count': len(rows),
        'gates': gate_status(),
        'read_only': True,
        'note': (
            'Plan only: no SDK import, provider query, credential discovery or '
            'network call. Adapter support is checked locally.'
        ),
    }


def records() -> list[dict]:
    with _lock:
        return copy.deepcopy(_records)


def clear_records() -> dict:
    with _lock:
        _records.clear()
        _idempotency.clear()
    return {'cleared': True, 'records': 0, 'idempotency_keys': 0}


def reset() -> None:
    """Test/ops helper: clear local records, idempotency and parse errors."""

    clear_records()
    with _lock:
        _load_errors.clear()


def register_adapters(registry: Any = None) -> list[dict]:
    """Explicitly register guarded provider adapters into the apply registry."""

    target = registry if registry is not None else apply_module.adapter_registry
    for kind in PROVIDERS:
        target.register(ProviderApplyAdapter(kind), replace=True)
    wanted = {f'provider-{kind}' for kind in PROVIDERS}
    return [
        copy.deepcopy(item)
        for item in target.list_adapters()
        if item.get('name') in wanted
    ]


class ProviderApplyAdapter(apply_module.ApplyAdapter):
    """Apply adapter that dispatches to a provider's ungated SDK transport."""

    mutating = True

    def __init__(self, provider: str):
        self.provider = str(provider or '').strip().lower()
        self.name = f'provider-{self.provider}'

    def preview(self, step: Any, tenant: str, context: dict) -> dict:
        action = _action_for(step, context)
        info = _require_gate(self.provider, action, tenant, context)
        return redact({
            'adapter': self.name,
            'operation': 'preview',
            'step_id': getattr(step, 'id', ''),
            'kind': getattr(step, 'kind', ''),
            'target': getattr(step, 'target', ''),
            'tenant': info['tenant'],
            'provider': info['provider'],
            'action': info['action'],
            'idempotency_key': info['idempotency_key'],
            'capability': info['capability'],
            'credentials': 'ambient-only',
            'simulated': True,
            'applied': False,
        })

    def apply(self, step: Any, tenant: str, context: dict) -> dict:
        action = _action_for(step, context)
        info = _require_gate(self.provider, action, tenant, context)
        key = f"{info['tenant']}:{info['idempotency_key']}"
        with _lock:
            existing = _idempotency.get(key)
            if existing is not None:
                result = copy.deepcopy(existing['result'])
                result['replay'] = True
                return result

        payload = getattr(step, 'payload', None)
        payload = copy.deepcopy(payload) if isinstance(payload, dict) else {}
        payload.pop('action', None)
        driver = _DRIVERS[self.provider]
        try:
            raw = driver(info['action'], getattr(step, 'target', ''), payload)
        except ProviderApplyError:
            raise
        except Exception as exc:
            raise ProviderApplyError(
                f"{info['provider']} apply failed: {_safe_message(exc)}", 502
            ) from exc
        if not isinstance(raw, dict):
            raise ProviderApplyError('provider adapter returned a non-dict result', 502)

        result = redact({
            'adapter': self.name,
            'operation': 'apply',
            'step_id': getattr(step, 'id', ''),
            'kind': getattr(step, 'kind', ''),
            'target': getattr(step, 'target', ''),
            'tenant': info['tenant'],
            'provider': info['provider'],
            'action': info['action'],
            'idempotency_key': info['idempotency_key'],
            'applied': True,
            'simulated': False,
            'details': raw.get('details', {}),
            'replay': False,
        })
        record = copy.deepcopy(result)
        record['recorded_at'] = time.time()
        with _lock:
            _records.append(record)
            _idempotency[key] = {'result': copy.deepcopy(result)}
        return result

    def rollback(self, step: Any, tenant: str, context: dict) -> dict:
        action = _action_for(step, context)
        info = _require_gate(self.provider, action, tenant, context)
        capability = info['capability']
        if not capability.get('reversible'):
            return redact({
                'adapter': self.name, 'operation': 'rollback',
                'step_id': getattr(step, 'id', ''), 'rolled_back': False,
                'reason': 'action is not reversible',
            })

        target = getattr(step, 'target', '')
        payload = getattr(step, 'payload', None)
        payload = copy.deepcopy(payload) if isinstance(payload, dict) else {}
        reverse_action = _INVERSE.get(info['action'])
        reverse_payload = payload
        if info['action'] == 'tag_resource':
            prior = getattr(step, 'rollback_payload', None)
            prior_tags = prior.get('tags') if isinstance(prior, dict) else None
            if not isinstance(prior_tags, dict) or not prior_tags:
                return redact({
                    'adapter': self.name, 'operation': 'rollback',
                    'step_id': getattr(step, 'id', ''), 'rolled_back': False,
                    'reason': 'prior tags were not supplied; cannot restore',
                })
            reverse_action = 'tag_resource'
            reverse_payload = {'tags': copy.deepcopy(prior_tags)}
            for key in ('region',):
                if key in payload:
                    reverse_payload[key] = payload[key]
        if not reverse_action or reverse_action not in CAPABILITIES[self.provider]:
            return redact({
                'adapter': self.name, 'operation': 'rollback',
                'step_id': getattr(step, 'id', ''), 'rolled_back': False,
                'reason': 'no supported inverse action',
            })

        driver = _DRIVERS[self.provider]
        try:
            raw = driver(reverse_action, target, reverse_payload)
        except Exception as exc:
            raise ProviderApplyError(
                f"{info['provider']} rollback failed: {_safe_message(exc)}", 502
            ) from exc
        result = redact({
            'adapter': self.name, 'operation': 'rollback',
            'step_id': getattr(step, 'id', ''), 'target': target,
            'tenant': info['tenant'], 'provider': info['provider'],
            'action': reverse_action, 'applied': True, 'rolled_back': True,
            'details': raw.get('details', {}) if isinstance(raw, dict) else {},
        })
        with _lock:
            _records.append({**result, 'recorded_at': time.time()})
        return result


__all__ = [
    'ALLOW_PROVIDER_APPLY_ENV', 'CAPABILITIES', 'PROVIDERS', 'SOURCES_ENV',
    'ProviderApplyAdapter', 'ProviderApplyError', 'capability_matrix',
    'clear_records', 'credential_plan', 'gate_status', 'load_errors',
    'records', 'redact', 'register_adapters', 'reset',
]
