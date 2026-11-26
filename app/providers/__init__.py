"""Read-only, normalized multi-cloud provider adapters.

The cloud SDKs are optional: they are imported lazily inside each adapter's
``list_resources`` method, so importing this package never requires boto3,
azure-*, google-cloud-* or kubernetes to be installed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


class ProviderError(Exception):
    """A provider could not be built or its inventory could not be read."""


@dataclass
class Resource:
    """Provider-independent view of one inventoried resource."""

    id: str
    name: str
    provider: str
    type: str
    region: str
    state: str
    tenant: str
    tags: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)
    source: str = ''

    def to_dict(self) -> dict:
        """Return a JSON-safe copy (callers cannot mutate the stored dicts)."""
        return {
            'id': self.id,
            'name': self.name,
            'provider': self.provider,
            'type': self.type,
            'region': self.region,
            'state': self.state,
            'tenant': self.tenant,
            'tags': dict(self.tags or {}),
            'extra': dict(self.extra or {}),
            'source': self.source,
        }


@runtime_checkable
class Provider(Protocol):
    """Interface every read-only adapter implements."""

    name: str

    def list_resources(self, tenant: str) -> list[Resource]:
        ...


_RUNNING_STATES = frozenset({
    'running', 'active', 'online', 'ready', 'started', 'succeeded',
    'in_use', 'healthy', 'ok',
})
_STOPPED_STATES = frozenset({
    'stopped', 'stopping', 'terminated', 'terminating', 'deallocated',
    'deallocating', 'shut_down', 'shutdown', 'offline', 'inactive',
    'suspended', 'paused', 'failed', 'pending', 'provisioning', 'staging',
    'deleting',
})
_AVAILABLE_STATES = frozenset({'available', 'exists'})


def normalize_state(value) -> str:
    """Map vendor state strings onto running / stopped / available / unknown."""
    if value is None:
        return 'unknown'
    text = str(value).strip().lower().replace('-', '_').replace(' ', '_')
    if '/' in text:  # e.g. Azure's "PowerState/deallocated"
        text = text.rsplit('/', 1)[-1]
    if text in _RUNNING_STATES:
        return 'running'
    if text in _STOPPED_STATES:
        return 'stopped'
    if text in _AVAILABLE_STATES:
        return 'available'
    return 'unknown'


_FACTORIES: dict[str, Callable[[dict], Provider]] = {}


def register_provider_factory(type_name: str, factory: Callable[[dict], Provider]) -> None:
    """Register (or replace) the factory for a provider type name."""
    if not callable(factory):
        raise TypeError('provider factory must be callable')
    _FACTORIES[str(type_name).strip().lower()] = factory


def build_provider(spec: dict) -> Provider:
    """Build a provider from a config spec such as the ones in inventory env."""
    if not isinstance(spec, dict):
        raise ProviderError('Provider spec must be a mapping')
    type_name = str(spec.get('type', '')).strip().lower()
    factory = _FACTORIES.get(type_name)
    if factory is None:
        raise ProviderError(f'Unknown provider type: {type_name or "<missing>"}')
    try:
        return factory(spec)
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError(
            f'Failed to build provider {type_name}: {type(exc).__name__}: {exc}'
        ) from exc


# Imported last: each module defines register() and calls it, which populates
# _FACTORIES without any circular-import or missing-SDK problems.
from app.providers import aws, azure, gcp, kubernetes  # noqa: E402

for _module in (aws, azure, gcp, kubernetes):
    _module.register()
