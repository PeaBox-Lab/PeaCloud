"""Aggregated, tenant-scoped inventory built from configured providers.

Sources come from ``PEACLOUD_INVENTORY_SOURCES`` (a JSON array of provider
specs). With no sources configured, a fixed demo inventory is used so the API
keeps working out of the box.
"""

from __future__ import annotations

import json
import logging
import os

from app.providers import ProviderError, Resource, build_provider

logger = logging.getLogger(__name__)

SOURCES_ENV = 'PEACLOUD_INVENTORY_SOURCES'

SAFE_SOURCE_KEYS = ('name', 'type', 'tenant')
SAFE_CONFIG_KEYS = ('regions', 'zones', 'project', 'subscription_id')

_cache: dict[str, list[Resource]] = {}
# {tenant: [{'source': name, 'error': str}, ...]}
LAST_ERRORS: dict[str, list[dict]] = {}

_DEMO_RESOURCES = (
    ('vm-01', 'payments-api', 'AWS', 'Virtual machine', 'ap-south-1', 'running'),
    ('vm-02', 'hr-platform', 'Azure', 'Virtual machine', 'centralindia', 'stopped'),
    ('db-01', 'customer-db', 'GCP', 'Database', 'asia-south1', 'available'),
    ('obj-01', 'pea-artifacts', 'AWS', 'Object storage', 'ap-south-1', 'available'),
)


def demo_resources(tenant: str = 'demo') -> list[Resource]:
    """The four hardcoded demo resources, in the legacy API's shape."""
    return [
        Resource(
            id=resource_id,
            name=name,
            provider=provider,
            type=resource_type,
            region=region,
            state=state,
            tenant=tenant,
            tags={},
            extra={},
            source='demo',
        )
        for resource_id, name, provider, resource_type, region, state in _DEMO_RESOURCES
    ]


def _read_sources() -> list[dict]:
    raw = os.getenv(SOURCES_ENV, '')
    if not raw or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.warning('Invalid %s JSON, using no sources: %s', SOURCES_ENV, exc)
        return []
    if not isinstance(parsed, list):
        logger.warning('%s must be a JSON array of provider specs', SOURCES_ENV)
        return []
    return [spec for spec in parsed if isinstance(spec, dict)]


def sources() -> list[dict]:
    """Return sanitized source descriptions; config secrets are never included."""
    result = []
    for spec in _read_sources():
        info = {key: spec[key] for key in SAFE_SOURCE_KEYS if key in spec}
        config = spec.get('config') or {}
        if isinstance(config, dict):
            for key in SAFE_CONFIG_KEYS:
                if key in config:
                    info[key] = config[key]
        result.append(info)
    return result


def refresh(tenant: str) -> list[Resource]:
    """Re-read every matching source, isolating per-provider failures."""
    specs = _read_sources()
    if not specs:
        LAST_ERRORS[tenant] = []
        result = demo_resources(tenant)
        _cache[tenant] = result
        return result

    collected: list[Resource] = []
    errors: list[dict] = []
    for spec in specs:
        if spec.get('tenant') not in (tenant, '*'):
            continue
        source = str(spec.get('name') or spec.get('type') or 'unknown')
        try:
            provider = build_provider(spec)
            found = provider.list_resources(tenant) or []
        except ProviderError as exc:
            errors.append({'source': source, 'error': str(exc)})
            continue
        except Exception as exc:
            errors.append({
                'source': source,
                'error': f'{type(exc).__name__}: {exc}',
            })
            continue
        collected.extend(found)

    LAST_ERRORS[tenant] = errors
    deduped: dict[str, Resource] = {}
    for resource in collected:  # last occurrence of an id wins
        deduped[resource.id] = resource
    result = list(deduped.values())
    _cache[tenant] = result
    return result


def get_resources(tenant: str) -> list[Resource]:
    """Return cached resources for a tenant, refreshing on a cache miss."""
    if tenant not in _cache:
        return refresh(tenant)
    return _cache[tenant]


def invalidate(tenant: str) -> None:
    """Drop the cached inventory for a tenant so the next read refreshes."""
    _cache.pop(tenant, None)


def last_errors(tenant: str) -> list[dict]:
    """Return the per-source errors recorded by the last refresh."""
    return list(LAST_ERRORS.get(tenant, []))


def resource_dicts(tenant: str) -> list[dict]:
    """JSON-ready resources for API consumers."""
    return [resource.to_dict() for resource in get_resources(tenant)]
