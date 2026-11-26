"""Read-only Azure inventory adapter (virtual machines).

The Azure SDK is imported lazily; tests can replace ``_credential_factory``
and ``_client_factory`` with fakes.
"""

from __future__ import annotations

from app.providers import ProviderError, Resource, normalize_state, register_provider_factory

PROVIDER = 'Azure'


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
