"""Read-only GCP inventory adapter (Compute Engine instances).

``google-cloud-compute`` is imported lazily; tests can replace
``_client_factory`` with a fake.
"""

from __future__ import annotations

from app.providers import ProviderError, Resource, normalize_state, register_provider_factory

PROVIDER = 'GCP'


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
