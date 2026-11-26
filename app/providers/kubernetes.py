"""Read-only Kubernetes inventory adapter (pods and namespaces).

The kubernetes client is imported lazily; tests can replace ``_api_factory``
with a fake CoreV1Api-like object.

Guarded-write hook: ``apply_action`` is UNGATED transport but Kubernetes has
NO supported writes; it always raises without importing or calling the SDK.
Callers MUST enforce environment enablement, source allowlists, capability
rules and approval tokens (in the parent apply module) for any write at all.
"""

from __future__ import annotations

from app.providers import ProviderError, Resource, normalize_state, register_provider_factory

PROVIDER = 'Kubernetes'
SUPPORTED_ACTIONS: tuple[str, ...] = ()
REVERSIBLE_ACTIONS: tuple[str, ...] = ()


def _api_factory(in_cluster: bool = False):
    """Default CoreV1Api factory; overridden in tests."""
    from kubernetes import client as k8s_client  # optional dependency
    from kubernetes import config as k8s_config  # optional dependency

    if in_cluster:
        k8s_config.load_incluster_config()
    else:
        k8s_config.load_kube_config()
    return k8s_client.CoreV1Api()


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
        return value.get('items') or value.get('value') or []
    items = getattr(value, 'items', None)
    if isinstance(items, list):
        return items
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
        raise ProviderError(f'Kubernetes API error: {type(exc).__name__}: {exc}') from exc


def apply_action(action: str, target: str, payload: dict | None = None) -> dict:
    """Refuse every apply action: this adapter has no write transport at all.

    No policy/gate checks are performed here; the parent apply module owns
    them. This hook does not import or call the Kubernetes SDK.
    """
    raise ProviderError('Kubernetes apply actions are not supported')


class _KubernetesProvider:
    def __init__(self, spec: dict):
        self.name = spec.get('name') or 'kubernetes'
        config = spec.get('config') or {}
        self.config = config if isinstance(config, dict) else {}

    def list_resources(self, tenant: str) -> list[Resource]:
        api = _call(_api_factory, bool(self.config.get('in_cluster')))
        cluster = str(self.config.get('cluster_name') or 'default')
        resources: list[Resource] = []

        pods_method = getattr(api, 'list_pod_for_all_namespaces', None)
        if pods_method is None:
            pods_method = getattr(api, 'list_namespaced_pod', None)
        if pods_method is not None:
            kwargs = {} if hasattr(api, 'list_pod_for_all_namespaces') else {'namespace': 'default'}
            for pod in _as_list(_call(pods_method, **kwargs)):
                metadata = _get(pod, 'metadata') or {}
                status = _get(pod, 'status') or {}
                labels = _get(metadata, 'labels') or {}
                name = str(_get(metadata, 'name', '') or '')
                resources.append(Resource(
                    id=str(_get(metadata, 'uid', '') or name),
                    name=name,
                    provider=PROVIDER,
                    type='Pod',
                    region=cluster,
                    state=normalize_state(_get(status, 'phase')),
                    tenant=tenant,
                    tags=dict(labels) if isinstance(labels, dict) else {},
                    extra={'namespace': str(_get(metadata, 'namespace', '') or '')},
                    source=self.name,
                ))

        namespaces_method = getattr(api, 'list_namespace', None) or getattr(api, 'list_namespaces', None)
        if namespaces_method is not None:
            for ns in _as_list(_call(namespaces_method)):
                metadata = _get(ns, 'metadata') or {}
                status = _get(ns, 'status') or {}
                labels = _get(metadata, 'labels') or {}
                name = str(_get(metadata, 'name', '') or '')
                resources.append(Resource(
                    id=str(_get(metadata, 'uid', '') or name),
                    name=name,
                    provider=PROVIDER,
                    type='Namespace',
                    region=cluster,
                    state=normalize_state(_get(status, 'phase')),
                    tenant=tenant,
                    tags=dict(labels) if isinstance(labels, dict) else {},
                    extra={},
                    source=self.name,
                ))
        return resources


def _build(spec: dict) -> _KubernetesProvider:
    return _KubernetesProvider(spec)


def register() -> None:
    register_provider_factory('kubernetes', _build)
