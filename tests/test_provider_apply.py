"""Unit tests for the Phase 13 guarded provider apply layer."""

import pytest

import app.provider_apply as provider_apply
from app.apply import Step


@pytest.fixture(autouse=True)
def isolated_provider_apply(monkeypatch):
    provider_apply.reset()
    for key in (
        'PEACLOUD_ALLOW_APPLY', 'PEACLOUD_ALLOW_PROVIDER_APPLY',
        'PEACLOUD_PROVIDER_APPLY_SOURCES',
    ):
        monkeypatch.delenv(key, raising=False)
    yield
    provider_apply.reset()


def gates(monkeypatch, sources='["aws"]'):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    monkeypatch.setenv('PEACLOUD_ALLOW_PROVIDER_APPLY', 'true')
    monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', sources)


def step(kind='tag_resource', payload=None, rollback_payload=None):
    return Step(
        id='s1', kind=kind, target='i-1',
        payload=payload if payload is not None else {'owner': 'api'},
        rollback_payload=rollback_payload or {},
    )


def fake_driver(calls, fail=False):
    def driver(action, target, payload):
        calls.append((action, target, payload))
        if fail:
            raise RuntimeError('boom secret=abc')
        return {'applied': True, 'details': {'zone': 'us-east-1a'}}
    return driver


def test_redaction_strips_credential_shaped_keys():
    value = {
        'idempotency_key': 'idem-1',
        'credentials': 'ambient-only',
        'access_key': 'AKIA',
        'nested': {'password': 'p', 'owner': 'team'},
        'items': [{'token': 't', 'name': 'vm-1'}],
    }
    result = provider_apply.redact(value)
    assert result['idempotency_key'] == 'idem-1'
    assert result['credentials'] == 'ambient-only'
    assert result['access_key'] == '[redacted]'
    assert result['nested']['password'] == '[redacted]'
    assert result['nested']['owner'] == 'team'
    assert result['items'][0]['token'] == '[redacted]'
    assert value['access_key'] == 'AKIA'


def test_capability_matrix_is_detached():
    matrix = provider_apply.capability_matrix()
    assert matrix['default_adapter'] == 'dry-run'
    matrix['capabilities']['aws']['start']['supported'] = False
    assert provider_apply.capability_matrix()['capabilities']['aws']['start']['supported'] is True


def test_allowed_sources_variants(monkeypatch):
    assert provider_apply.allowed_sources() == []
    monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', 'not-json')
    assert provider_apply.allowed_sources() == []
    assert provider_apply.load_errors()
    monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', '{"provider":"aws"}')
    assert provider_apply.allowed_sources() == []
    monkeypatch.setenv(
        'PEACLOUD_PROVIDER_APPLY_SOURCES',
        '["aws","azure",{"provider":"gcp","tenant":"x"},"aws"]',
    )
    assert provider_apply.allowed_sources() == ['aws', 'azure', 'gcp']


def test_gate_status_requires_all_flags(monkeypatch):
    monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', '["*"]')
    assert provider_apply.gate_status()['enabled'] is False
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    assert provider_apply.gate_status()['enabled'] is False
    monkeypatch.setenv('PEACLOUD_ALLOW_PROVIDER_APPLY', 'true')
    status = provider_apply.gate_status()
    assert status['enabled'] is True
    assert status['ha_safe'] is False
    assert status['credentials'] == 'ambient-only'


@pytest.mark.parametrize('env,kwargs,fragment', [
    (True, {'provider': 'unknown', 'action': 'start'}, 'unknown provider'),
    (True, {'provider': 'aws', 'action': 'delete'}, 'unsupported apply action'),
    (False, {'provider': 'aws', 'action': 'start'}, 'ALLOW_APPLY'),
])
def test_require_gate_rejections(monkeypatch, env, kwargs, fragment):
    if env:
        gates(monkeypatch)
    else:
        monkeypatch.setenv('PEACLOUD_ALLOW_PROVIDER_APPLY', 'true')
        monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', '["aws"]')
    with pytest.raises(provider_apply.ProviderApplyError) as exc:
        provider_apply._require_gate(
            kwargs['provider'], kwargs['action'], 't1', {'idempotency_key': 'k'}
        )
    assert fragment in str(exc.value)


def test_require_gate_missing_idempotency(monkeypatch):
    gates(monkeypatch)
    with pytest.raises(provider_apply.ProviderApplyError, match='idempotency_key'):
        provider_apply._require_gate('aws', 'start', 't1', {})


def test_adapter_preview_is_read_only(monkeypatch):
    gates(monkeypatch)
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))
    adapter = provider_apply.ProviderApplyAdapter('aws')
    result = adapter.preview(step(), 't1', {'idempotency_key': 'k'})
    assert result['simulated'] is True
    assert result['applied'] is False
    assert result['credentials'] == 'ambient-only'
    assert calls == []


def test_adapter_apply_and_idempotency_replay(monkeypatch):
    gates(monkeypatch)
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))
    adapter = provider_apply.ProviderApplyAdapter('aws')
    context = {'idempotency_key': 'k'}
    first = adapter.apply(step(), 't1', context)
    second = adapter.apply(step(), 't1', context)
    assert first['replay'] is False
    assert second['replay'] is True
    assert len(calls) == 1
    assert provider_apply.records()[0]['details'] == {'zone': 'us-east-1a'}


def test_idempotency_is_tenant_scoped(monkeypatch):
    gates(monkeypatch)
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))
    adapter = provider_apply.ProviderApplyAdapter('aws')
    adapter.apply(step(), 't1', {'idempotency_key': 'k'})
    adapter.apply(step(), 't2', {'idempotency_key': 'k'})
    assert len(calls) == 2


def test_adapter_apply_redacts_details(monkeypatch):
    gates(monkeypatch)

    def driver(action, target, payload):
        return {'details': {'secret_key': 'leak', 'zone': 'z'}}

    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', driver)
    adapter = provider_apply.ProviderApplyAdapter('aws')
    result = adapter.apply(step(), 't1', {'idempotency_key': 'k'})
    assert result['details']['secret_key'] == '[redacted]'
    assert result['details']['zone'] == 'z'


def test_adapter_apply_sanitizes_sdk_errors(monkeypatch):
    gates(monkeypatch)
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver([], fail=True))
    adapter = provider_apply.ProviderApplyAdapter('aws')
    with pytest.raises(provider_apply.ProviderApplyError) as exc:
        adapter.apply(step(), 't1', {'idempotency_key': 'k'})
    assert exc.value.status == 502
    assert 'secret=REDACTED' in str(exc.value)


def test_rollback_inverse_action(monkeypatch):
    gates(monkeypatch)
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))
    adapter = provider_apply.ProviderApplyAdapter('aws')
    result = adapter.rollback(
        step('start', payload={'region': 'us-east-1'}), 't1',
        {'idempotency_key': 'k'},
    )
    assert result['rolled_back'] is True
    assert calls[0][0] == 'stop'


def test_rollback_tag_requires_prior_tags(monkeypatch):
    gates(monkeypatch)
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))
    adapter = provider_apply.ProviderApplyAdapter('aws')
    denied = adapter.rollback(step(), 't1', {'idempotency_key': 'k'})
    assert denied['rolled_back'] is False
    assert calls == []

    restored = adapter.rollback(
        step(rollback_payload={'tags': {'owner': 'old'}}), 't1',
        {'idempotency_key': 'k'},
    )
    assert restored['rolled_back'] is True
    assert calls[0][0] == 'tag_resource'
    assert calls[0][2] == {'tags': {'owner': 'old'}}


def test_register_adapters_into_custom_registry(monkeypatch):
    gates(monkeypatch)
    registry = provider_apply.apply_module.AdapterRegistry()
    result = provider_apply.register_adapters(registry)
    assert {item['name'] for item in result} == {
        'provider-aws', 'provider-azure', 'provider-gcp', 'provider-kubernetes',
    }
    assert all(item['mutating'] for item in result)
    result_names = {item['name'] for item in result}
    provider_apply.register_adapters(registry)
    names = [item['name'] for item in registry.list_adapters()]
    assert len([name for name in names if name.startswith('provider-aws')]) == 1
    assert sum(name in result_names for name in names) == 4


def test_credential_plan_isolated_source_errors(monkeypatch):
    gates(monkeypatch)
    monkeypatch.setattr(
        provider_apply.inventory, 'sources',
        lambda: [
            {'name': 'good', 'type': 'aws', 'tenant': 't1', 'config': {}},
            {'name': 'bad', 'type': 'nope', 'tenant': 't1', 'config': {}},
        ],
    )
    monkeypatch.setattr(
        provider_apply.discovery, 'plan', lambda tenant: {
            'sources': [{'spec': {
                'name': 'discovered', 'type': 'gcp', 'tenant': 't1',
                'config': {'project': 'p'},
            }}]
        },
    )
    body = provider_apply.credential_plan('t1')
    assert body['read_only'] is True
    assert body['source_count'] == 3
    good = next(item for item in body['sources'] if item['name'] == 'good')
    bad = next(item for item in body['sources'] if item['name'] == 'bad')
    assert good['adapter_available'] is True
    assert good['apply_allowed'] is True
    assert good['actions'] == ['start', 'stop', 'tag_resource']
    assert bad['adapter_available'] is False
    assert bad['reason']
    assert 'credentials' not in [k for k, v in good.items() if v == '[redacted]']


def test_reset_clears_records_and_idempotency(monkeypatch):
    gates(monkeypatch)
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver([]))
    adapter = provider_apply.ProviderApplyAdapter('aws')
    adapter.apply(step(), 't1', {'idempotency_key': 'k'})
    assert len(provider_apply.records()) == 1
    assert provider_apply.clear_records()['cleared'] is True
    assert provider_apply.records() == []
    assert adapter.apply(step(), 't1', {'idempotency_key': 'k'})['replay'] is False
