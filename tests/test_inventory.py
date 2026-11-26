"""Tests for tenant-scoped inventory aggregation and demo fallback."""

import json

import pytest

import app.inventory as inventory
from app.providers import ProviderError, Resource


class FakeProvider:
    def __init__(self, spec, resources=None, error=None):
        self.name = spec.get('name', 'fake')
        self._resources = resources or []
        self._error = error
        self.tenants = []

    def list_resources(self, tenant):
        self.tenants.append(tenant)
        if self._error is not None:
            raise self._error
        return self._resources


def _resource(resource_id, name, source, tenant='demo'):
    return Resource(
        id=resource_id, name=name, provider='AWS', type='Virtual machine',
        region='us-east-1', state='running', tenant=tenant,
        tags={}, extra={}, source=source,
    )


@pytest.fixture(autouse=True)
def clean_inventory(monkeypatch):
    inventory._cache.clear()
    inventory.LAST_ERRORS.clear()
    monkeypatch.delenv('PEACLOUD_INVENTORY_SOURCES', raising=False)
    yield
    inventory._cache.clear()
    inventory.LAST_ERRORS.clear()


def test_invalid_env_json_is_a_warning_not_a_crash(monkeypatch):
    monkeypatch.setenv('PEACLOUD_INVENTORY_SOURCES', '{definitely not json')
    assert inventory.sources() == []
    assert inventory.resource_dicts('demo') == [
        {
            'id': 'vm-01', 'name': 'payments-api', 'provider': 'AWS',
            'type': 'Virtual machine', 'region': 'ap-south-1', 'state': 'running',
            'tenant': 'demo', 'tags': {}, 'extra': {}, 'source': 'demo',
        },
        {
            'id': 'vm-02', 'name': 'hr-platform', 'provider': 'Azure',
            'type': 'Virtual machine', 'region': 'centralindia', 'state': 'stopped',
            'tenant': 'demo', 'tags': {}, 'extra': {}, 'source': 'demo',
        },
        {
            'id': 'db-01', 'name': 'customer-db', 'provider': 'GCP',
            'type': 'Database', 'region': 'asia-south1', 'state': 'available',
            'tenant': 'demo', 'tags': {}, 'extra': {}, 'source': 'demo',
        },
        {
            'id': 'obj-01', 'name': 'pea-artifacts', 'provider': 'AWS',
            'type': 'Object storage', 'region': 'ap-south-1',
            'state': 'available', 'tenant': 'demo', 'tags': {}, 'extra': {},
            'source': 'demo',
        },
    ]


def test_env_array_shape_and_demo_resources(monkeypatch):
    monkeypatch.setenv('PEACLOUD_INVENTORY_SOURCES', '"not-an-array"')
    assert inventory.sources() == []
    demo = inventory.demo_resources()
    assert [resource.id for resource in demo] == [
        'vm-01', 'vm-02', 'db-01', 'obj-01',
    ]
    assert all(resource.tenant == 'demo' and resource.source == 'demo' for resource in demo)


def test_tenant_filtering_and_dedup_keeps_last(monkeypatch):
    specs = [
        {'name': 'a', 'type': 'aws', 'tenant': 'demo', 'config': {}},
        {'name': 'b', 'type': 'aws', 'tenant': 'other', 'config': {}},
        {'name': 'c', 'type': 'gcp', 'tenant': '*', 'config': {}},
    ]
    monkeypatch.setenv('PEACLOUD_INVENTORY_SOURCES', json.dumps(specs))
    providers = {
        'a': FakeProvider(specs[0], [
            _resource('shared', 'from-a', 'a'), _resource('only-a', 'only-a', 'a'),
        ]),
        'b': FakeProvider(specs[1], [_resource('from-b', 'from-b', 'b')]),
        'c': FakeProvider(specs[2], [_resource('shared', 'from-c', 'c')]),
    }
    monkeypatch.setattr(inventory, 'build_provider', lambda spec: providers[spec['name']])

    resources = inventory.refresh('demo')
    by_id = {resource.id: resource for resource in resources}

    assert set(by_id) == {'shared', 'only-a'}
    assert by_id['shared'].name == 'from-c'  # last provider wins
    assert by_id['shared'].source == 'c'
    assert providers['a'].tenants == ['demo']
    assert providers['c'].tenants == ['demo']
    assert providers['b'].tenants == []
    assert inventory.LAST_ERRORS['demo'] == []
    assert inventory.get_resources('demo') == resources


def test_provider_errors_are_isolated_and_recorded(monkeypatch):
    specs = [
        {'name': 'bad', 'type': 'aws', 'tenant': 'demo', 'config': {}},
        {'name': 'good', 'type': 'gcp', 'tenant': 'demo', 'config': {}},
        {'name': 'crashes', 'type': 'azure', 'tenant': 'demo', 'config': {}},
    ]
    monkeypatch.setenv('PEACLOUD_INVENTORY_SOURCES', json.dumps(specs))
    providers = {
        'bad': FakeProvider(specs[0], error=ProviderError('credentials rejected')),
        'good': FakeProvider(specs[1], [_resource('i-1', 'healthy', 'good')]),
        'crashes': FakeProvider(specs[2], error=RuntimeError('unexpected')),
    }
    monkeypatch.setattr(inventory, 'build_provider', lambda spec: providers[spec['name']])

    resources = inventory.refresh('demo')

    assert [resource.id for resource in resources] == ['i-1']
    assert inventory.LAST_ERRORS['demo'] == [
        {'source': 'bad', 'error': 'credentials rejected'},
        {'source': 'crashes', 'error': 'RuntimeError: unexpected'},
    ]


def test_cache_is_reused_until_invalidated(monkeypatch):
    monkeypatch.setenv('PEACLOUD_INVENTORY_SOURCES', json.dumps([
        {'name': 'aws-1', 'type': 'aws', 'tenant': 'demo', 'config': {}},
    ]))
    provider = FakeProvider({}, [_resource('i-1', 'vm', 'aws-1')])
    monkeypatch.setattr(inventory, 'build_provider', lambda spec: provider)

    assert inventory.get_resources('demo') == inventory.get_resources('demo')
    assert provider.tenants == ['demo']
    inventory.invalidate('demo')
    inventory.get_resources('demo')
    assert provider.tenants == ['demo', 'demo']


def test_sources_never_expose_secrets_or_extra_config(monkeypatch):
    monkeypatch.setenv('PEACLOUD_INVENTORY_SOURCES', json.dumps([
        {
            'name': 'aws-prod', 'type': 'aws', 'tenant': 'demo',
            'password': 'hunter2',
            'config': {
                'regions': ['ap-south-1'],
                'project': 'pea-project',
                'subscription_id': 'sub-123',
                'zones': ['asia-south1-a'],
                'access_key': 'AKIASECRET',
                'secret_key': 'TOPSECRET',
                'token': 'BEARERSECRET',
            },
        },
    ]))

    reported = inventory.sources()
    assert reported == [{
        'name': 'aws-prod', 'type': 'aws', 'tenant': 'demo',
        'regions': ['ap-south-1'], 'zones': ['asia-south1-a'],
        'project': 'pea-project', 'subscription_id': 'sub-123',
    }]
    rendered = json.dumps(reported)
    for secret in ('hunter2', 'AKIASECRET', 'TOPSECRET', 'BEARERSECRET'):
        assert secret not in rendered
