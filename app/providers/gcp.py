"""Read-only GCP inventory adapter (Compute Engine instances).

``google-cloud-compute`` is imported lazily; tests can replace
``_client_factory`` with a fake.

Guarded-write hook: ``apply_action`` is UNGATED write transport only. It makes
no policy decisions and never writes autonomously or in the background.
Callers MUST enforce environment enablement, source allowlists, capability
rules and approval tokens (in the parent apply module) before calling it.
"""

from __future__ import annotations

import re

from app.providers import ProviderError, Resource, normalize_state, register_provider_factory

PROVIDER = 'GCP'
SUPPORTED_ACTIONS: tuple[str, ...] = ('start', 'stop')
REVERSIBLE_ACTIONS: tuple[str, ...] = ('start', 'stop')

_SENSITIVE_WORDS = ('token', 'secret', 'password', 'key', 'credential')
_REDACTED = '***'


def _client_factory():
    """Default Compute Engine client factory; overridden in tests."""
    from google.cloud.compute_v1 import InstancesClient  # optional dependency

    return InstancesClient()


def _get(obj, key: str, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _as_list(value) -> list:
    if not value:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return value.get('instances') or value.get('value') or []
    instances = getattr(value, 'instances', None)
    if instances is not None:
        return _as_list(instances)
    try:
        return list(value)
    except TypeError:
        return [value]


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError(f'GCP compute error: {type(exc).__name__}: {exc}') from exc


def _is_sensitive(name) -> bool:
    text = str(name).lower()
    return any(word in text for word in _SENSITIVE_WORDS)


def _collect_secrets(value, found: set[str], sensitive: bool = False) -> set[str]:
    """Collect values stored under sensitive-looking keys (never the keys)."""
    if isinstance(value, dict):
        for key, item in value.items():
            _collect_secrets(item, found, sensitive or _is_sensitive(key))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _collect_secrets(item, found, sensitive)
    elif sensitive and value is not None:
        text = str(value)
        if len(text) >= 3:
            found.add(text)
    return found


def _safe_text(value, payload=None) -> str:
    """Strip payload secrets and sensitive key/value pairs from error text."""
    text = str(value)
    for secret in sorted(_collect_secrets(payload or {}, set()), key=len, reverse=True):
        text = text.replace(secret, _REDACTED)
    text = re.sub(r'(?i)\bbearer\s+\S+', f'Bearer {_REDACTED}', text)
    pattern = (
        r"(?i)\b(api[_-]?(?:token|key)|token|secret|password|credential|"
        r"private[_-]?key|key)\b(\s*[:=]\s*)(['\"]?)([^\s,;:'\"}\]]+)"
    )
    return re.sub(
        pattern,
        lambda match: f'{match.group(1)}{match.group(2)}{match.group(3)}{_REDACTED}',
        text,
    )


def _required_text(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ProviderError(f'GCP apply payload {key} is required')
    return value


def apply_action(action: str, target: str, payload: dict | None = None) -> dict:
    """Perform one explicit instance power write; policy checks belong to callers.

    This is transport only: it does not read credential keys, consult env
    flags, check approvals, schedule writes or decide what may be applied.
    Ambient credentials come from the existing ``_client_factory`` hook.
    """
    if not isinstance(action, str) or not action.strip():
        raise ProviderError('GCP apply action must be a non-empty string')
    if action not in SUPPORTED_ACTIONS:
        raise ProviderError(f'GCP apply action {_safe_text(action)} is not supported')
    if not isinstance(target, str) or not target.strip():
        raise ProviderError('GCP apply target must be a non-empty string')
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ProviderError('GCP apply payload must be a dict')

    project = _required_text(payload, 'project')
    zone = _required_text(payload, 'zone')
    method = 'start' if action == 'start' else 'stop'

    try:
        client = _call(_client_factory)
        _call(lambda: getattr(client, method)(project=project, zone=zone, instance=target))
    except ProviderError as exc:
        raise ProviderError(_safe_text(exc, payload)) from exc

    return {
        'applied': True,
        'provider': PROVIDER,
        'action': action,
        'target': _safe_text(target, payload),
        'details': {
            'project': _safe_text(project, payload),
            'zone': _safe_text(zone, payload),
        },
    }


class _GcpProvider:
    def __init__(self, spec: dict):
        self.name = spec.get('name') or 'gcp'
        config = spec.get('config') or {}
        self.config = config if isinstance(config, dict) else {}

    def list_resources(self, tenant: str) -> list[Resource]:
        project = self.config.get('project')
        if not project:
            raise ProviderError('GCP project is required')
        client = _call(_client_factory)
        resources: list[Resource] = []

        def add(inst, zone: str) -> None:
            labels = _get(inst, 'labels') or {}
            instance_id = str(_get(inst, 'id', '') or _get(inst, 'name', '') or '')
            resources.append(Resource(
                id=instance_id,
                name=str(_get(inst, 'name', '') or ''),
                provider=PROVIDER,
                type='Virtual machine',
                region=str(zone),
                state=normalize_state(_get(inst, 'status')),
                tenant=tenant,
                tags=dict(labels) if isinstance(labels, dict) else {},
                extra={'machine_type': str(_get(inst, 'machine_type', '') or '')},
                source=self.name,
            ))

        zones = self.config.get('zones') or []
        if isinstance(zones, str):
            zones = [zones]
        if zones:
            for zone in zones:
                for inst in _as_list(_call(client.list, project=project, zone=zone)):
                    add(inst, zone)
        else:
            aggregated = _call(client.aggregated_list, project=project)
            by_zone = _get(aggregated, 'items', aggregated) or {}
            if hasattr(by_zone, 'items'):
                for zone, page in by_zone.items():
                    for inst in _as_list(page):
                        add(inst, zone)
        return resources


def _build(spec: dict) -> _GcpProvider:
    return _GcpProvider(spec)


def register() -> None:
    register_provider_factory('gcp', _build)
