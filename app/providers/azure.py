"""Read-only Azure inventory adapter (virtual machines).

The Azure SDK is imported lazily; tests can replace ``_credential_factory``
and ``_client_factory`` with fakes.

Guarded-write hook: ``apply_action`` is UNGATED write transport only. It makes
no policy decisions and never writes autonomously or in the background.
Callers MUST enforce environment enablement, source allowlists, capability
rules and approval tokens (in the parent apply module) before calling it.
"""

from __future__ import annotations

import re

from app.providers import ProviderError, Resource, normalize_state, register_provider_factory

PROVIDER = 'Azure'
SUPPORTED_ACTIONS: tuple[str, ...] = ('start', 'stop')
REVERSIBLE_ACTIONS: tuple[str, ...] = ('start', 'stop')

_SENSITIVE_WORDS = ('token', 'secret', 'password', 'key', 'credential')
_REDACTED = '***'


def _credential_factory():
    """Default credential factory; overridden in tests."""
    from azure.identity import DefaultAzureCredential  # optional dependency

    return DefaultAzureCredential()


def _client_factory(credential, subscription_id: str):
    """Default compute client factory; overridden in tests."""
    from azure.mgmt.compute import ComputeManagementClient  # optional dependency

    return ComputeManagementClient(credential, subscription_id)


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
        return value.get('value', []) or []
    try:
        return list(value)
    except TypeError:
        return [value]


def _tags(vm) -> dict:
    raw = _get(vm, 'tags') or {}
    if isinstance(raw, dict):
        return dict(raw)
    result = {}
    for item in raw:
        if isinstance(item, dict):
            key, value = item.get('Key'), item.get('Value')
        else:
            key, value = getattr(item, 'Key', None), getattr(item, 'Value', None)
        if key is not None:
            result[str(key)] = value
    return result


def _power_state(vm):
    view = _get(vm, 'instance_view') or _get(vm, 'instanceView') or {}
    for status in _as_list(_get(view, 'statuses')):
        code = str(_get(status, 'code') or '')
        if '/' not in code:
            continue
        prefix, value = code.rsplit('/', 1)
        if prefix.lower() == 'powerstate' and value:
            return value
    return _get(vm, 'power_state')


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError(f'Azure compute error: {type(exc).__name__}: {exc}') from exc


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
        raise ProviderError(f'Azure apply payload {key} is required')
    return value


def apply_action(action: str, target: str, payload: dict | None = None) -> dict:
    """Perform one explicit VM power write; policy/gate checks belong to callers.

    This is transport only: it does not read credential keys, consult env
    flags, check approvals, schedule writes or decide what may be applied.
    Ambient credentials come from the existing ``_credential_factory`` hook.
    """
    if not isinstance(action, str) or not action.strip():
        raise ProviderError('Azure apply action must be a non-empty string')
    if action not in SUPPORTED_ACTIONS:
        raise ProviderError(f'Azure apply action {_safe_text(action)} is not supported')
    if not isinstance(target, str) or not target.strip():
        raise ProviderError('Azure apply target must be a non-empty string')
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ProviderError('Azure apply payload must be a dict')

    subscription_id = _required_text(payload, 'subscription_id')
    resource_group = _required_text(payload, 'resource_group')
    method = 'begin_start' if action == 'start' else 'begin_stop'

    try:
        credential = _call(_credential_factory)
        client = _call(_client_factory, credential, subscription_id)
        _call(lambda: getattr(client.virtual_machines, method)(resource_group, target))
    except ProviderError as exc:
        raise ProviderError(_safe_text(exc, payload)) from exc

    return {
        'applied': True,
        'provider': PROVIDER,
        'action': action,
        'target': _safe_text(target, payload),
        'details': {
            'subscription_id': _safe_text(subscription_id, payload),
            'resource_group': _safe_text(resource_group, payload),
        },
    }


class _AzureProvider:
    def __init__(self, spec: dict):
        self.name = spec.get('name') or 'azure'
        config = spec.get('config') or {}
        self.config = config if isinstance(config, dict) else {}

    def list_resources(self, tenant: str) -> list[Resource]:
        subscription_id = self.config.get('subscription_id')
        if not subscription_id:
            raise ProviderError('Azure subscription_id is required')
        try:
            credential = _credential_factory()
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                f'Azure identity error: {type(exc).__name__}: {exc}'
            ) from exc
        client = _call(_client_factory, credential, subscription_id)

        groups = self.config.get('resource_groups') or []
        if isinstance(groups, str):
            groups = [groups]
        if groups:
            vms = []
            for group in groups:
                vms.extend(_as_list(_call(
                    client.virtual_machines.list_by_resource_group, group
                )))
        else:
            vms = _as_list(_call(client.virtual_machines.list_all))

        resources: list[Resource] = []
        for vm in vms:
            power = _power_state(vm)
            state = normalize_state(power or _get(vm, 'provisioning_state'))
            vm_id = str(_get(vm, 'id', '') or '')
            resources.append(Resource(
                id=vm_id,
                name=str(_get(vm, 'name', '') or ''),
                provider=PROVIDER,
                type='Virtual machine',
                region=str(_get(vm, 'location', '') or ''),
                state=state,
                tenant=tenant,
                tags=_tags(vm),
                extra={'resource_group': _get(vm, 'resource_group', '') or ''},
                source=self.name,
            ))
        return resources


def _build(spec: dict) -> _AzureProvider:
    return _AzureProvider(spec)


def register() -> None:
    register_provider_factory('azure', _build)
