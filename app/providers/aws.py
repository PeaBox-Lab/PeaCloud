"""Read-only AWS inventory adapter (EC2, RDS and S3).

``boto3`` is imported lazily so the adapter module can always be imported.
Tests can replace ``_client_factory`` with a fake without installing the SDK.

Guarded-write hook: ``apply_action`` is UNGATED write transport only. It makes
no policy decisions and never writes autonomously or in the background.
Callers MUST enforce environment enablement, source allowlists, capability
rules and approval tokens (in the parent apply module) before calling it.
"""

from __future__ import annotations

import re

from app.providers import ProviderError, Resource, normalize_state, register_provider_factory

PROVIDER = 'AWS'
DEFAULT_REGION = 'us-east-1'
SUPPORTED_ACTIONS: tuple[str, ...] = ('tag_resource', 'start', 'stop')
REVERSIBLE_ACTIONS: tuple[str, ...] = ('start', 'stop', 'tag_resource')

_SENSITIVE_WORDS = ('token', 'secret', 'password', 'key', 'credential')
_REDACTED = '***'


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


def apply_action(action: str, target: str, payload: dict | None = None) -> dict:
    """Perform one explicit EC2 write; policy/gate checks belong to callers.

    This is transport only: it does not read credential keys, consult env
    flags, check approvals, schedule writes or decide what may be applied.
    """
    if not isinstance(action, str) or not action.strip():
        raise ProviderError('AWS apply action must be a non-empty string')
    if action not in SUPPORTED_ACTIONS:
        raise ProviderError(f'AWS apply action {_safe_text(action)} is not supported')
    if not isinstance(target, str) or not target.strip():
        raise ProviderError('AWS apply target must be a non-empty string')
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ProviderError('AWS apply payload must be a dict')

    region = payload.get('region') or DEFAULT_REGION
    if not isinstance(region, str) or not region.strip():
        raise ProviderError('AWS apply payload region must be a non-empty string')

    details = {'region': _safe_text(region, payload)}
    if action == 'tag_resource':
        tags = payload.get('tags')
        if not isinstance(tags, dict) or not tags:
            raise ProviderError('AWS tag_resource requires a non-empty tags dict')
        sdk_tags = [{'Key': str(key), 'Value': str(value)} for key, value in tags.items()]
        method = 'create_tags'
        kwargs = {'Resources': [target], 'Tags': sdk_tags}
        details['tag_count'] = len(sdk_tags)
    elif action == 'start':
        method = 'start_instances'
        kwargs = {'InstanceIds': [target]}
    else:  # action == 'stop'
        method = 'stop_instances'
        kwargs = {'InstanceIds': [target]}

    try:
        _sdk_call('ec2', region, method, **kwargs)
    except ProviderError as exc:
        raise ProviderError(_safe_text(exc, payload)) from exc

    return {
        'applied': True,
        'provider': PROVIDER,
        'action': action,
        'target': _safe_text(target, payload),
        'details': details,
    }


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
