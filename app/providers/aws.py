"""Read-only AWS inventory adapter (EC2, RDS and S3).

``boto3`` is imported lazily so the adapter module can always be imported.
Tests can replace ``_client_factory`` with a fake without installing the SDK.
"""

from __future__ import annotations

from app.providers import ProviderError, Resource, normalize_state, register_provider_factory

PROVIDER = 'AWS'
DEFAULT_REGION = 'us-east-1'


def _client_factory(service: str, region: str):
    """Default boto3 client factory; overridden in tests."""
    import boto3  # optional dependency

    return boto3.client(service, region_name=region)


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


def _tag_map(tags) -> dict:
    result = {}
    for tag in tags or []:
        if isinstance(tag, dict):
            key, value = tag.get('Key'), tag.get('Value')
        else:
            key, value = getattr(tag, 'Key', None), getattr(tag, 'Value', None)
        if key is not None:
            result[str(key)] = '' if value is None else str(value)
    return result


def _sdk_call(service: str, region: str, method: str, **kwargs):
    try:
        client = _client_factory(service, region)
        return getattr(client, method)(**kwargs)
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError(
            f'AWS {service} error in {region}: {type(exc).__name__}: {exc}'
        ) from exc


class _AwsProvider:
    def __init__(self, spec: dict):
        self.name = spec.get('name') or 'aws'
        config = spec.get('config') or {}
        self.config = config if isinstance(config, dict) else {}

    def list_resources(self, tenant: str) -> list[Resource]:
        regions = self.config.get('regions') or [DEFAULT_REGION]
        if isinstance(regions, str):
            regions = [regions]
        bucket_region = self.config.get('bucket_region') or DEFAULT_REGION
        resources: list[Resource] = []

        for region in regions:
            ec2 = _sdk_call('ec2', region, 'describe_instances')
            for reservation in _as_list(_get(ec2, 'Reservations')):
                for instance in _as_list(_get(reservation, 'Instances')):
                    tags = _tag_map(_get(instance, 'Tags'))
                    instance_id = str(_get(instance, 'InstanceId', ''))
                    state = normalize_state(_get(_get(instance, 'State', {}) or {}, 'Name'))
                    resources.append(Resource(
                        id=instance_id,
                        name=tags.get('Name', instance_id),
                        provider=PROVIDER,
                        type='Virtual machine',
                        region=str(region),
                        state=state,
                        tenant=tenant,
                        tags=tags,
                        extra={'instance_type': _get(instance, 'InstanceType', '') or ''},
                        source=self.name,
                    ))

            rds = _sdk_call('rds', region, 'describe_db_instances')
            for database in _as_list(_get(rds, 'DBInstances')):
                identifier = str(_get(database, 'DBInstanceIdentifier', ''))
                tags = _tag_map(_get(database, 'TagList'))
                resources.append(Resource(
                    id=identifier,
                    name=identifier,
                    provider=PROVIDER,
                    type='Database',
                    region=str(region),
                    state=normalize_state(_get(database, 'DBInstanceStatus')),
                    tenant=tenant,
                    tags=tags,
                    extra={
                        'engine': _get(database, 'Engine', '') or '',
                        'db_instance_class': _get(database, 'DBInstanceClass', '') or '',
                    },
                    source=self.name,
                ))

        # S3 buckets are global; list them once with the configured bucket region.
        buckets = _sdk_call('s3', bucket_region, 'list_buckets')
        for bucket in _as_list(_get(buckets, 'Buckets')):
            name = str(_get(bucket, 'Name', ''))
            resources.append(Resource(
                id=name,
                name=name,
                provider=PROVIDER,
                type='Object storage',
                region=str(bucket_region),
                state='available',
                tenant=tenant,
                tags={},
                extra={},
                source=self.name,
            ))
        return resources


def _build(spec: dict) -> _AwsProvider:
    return _AwsProvider(spec)


def register() -> None:
    register_provider_factory('aws', _build)
