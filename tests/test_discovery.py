"""Tests for the explicit, read-only discovery registry and plan builder."""

import json

import pytest

import app.discovery as discovery
from app import providers
from app.discovery import DiscoveryError, Source
from app.providers import ProviderError
from app.providers import aws, azure, gcp, kubernetes

NOTE = 'Plan only: no provider is queried and no inventory is refreshed.'


@pytest.fixture(autouse=True)
def isolated_discovery(monkeypatch):
    """Keep the process-wide registry isolated for every test."""
    monkeypatch.delenv(discovery.DISCOVERY_ENV, raising=False)
    discovery.reset()
    yield
    monkeypatch.delenv(discovery.DISCOVERY_ENV, raising=False)
    discovery.reset()


def _env(monkeypatch, entries):
    monkeypatch.setenv(discovery.DISCOVERY_ENV, json.dumps(entries))


def _entry(name, tenant, kind='aws', scope=None, **extra):
    data = {
        'name': name,
        'kind': kind,
        'tenant': tenant,
        'scope': {'account': '123'} if scope is None else scope,
    }
    data.update(extra)
    return data


def _add(tenant='demo', name='src', kind='aws', scope=None, description=''):
    if scope is None and kind == 'aws':
        scope = {'account': '123'}
    return discovery.create_source(tenant, name, kind, scope, description)


# --------------------------------------------------------------------------- registry


def test_public_constants_and_scope_keys():
    assert discovery.DISCOVERY_ENV == 'PEACLOUD_DISCOVERY_SOURCES'
    assert discovery.KINDS == ('aws', 'azure', 'gcp', 'kubernetes')
    assert discovery.SCOPE_KEYS == {
        'aws': ('account', 'role_arn', 'regions'),
        'azure': ('subscription', 'resource_groups'),
        'gcp': ('project', 'zones'),
        'kubernetes': ('context', 'cluster_name', 'in_cluster'),
    }


def test_missing_env_means_no_sources_and_no_errors():
    assert discovery.list_sources('demo') == []
    assert discovery.load_errors() == []
    assert discovery.plan('demo')['source_count'] == 0


def test_valid_env_entries_are_loaded_lazily(monkeypatch):
    _env(monkeypatch, [
        _entry('aws-prod', 'demo', 'aws', {'account': '123', 'regions': ['us-east-1']}),
        _entry('shared', '*', 'gcp', {'project': 'platform'}),
    ])
    source = discovery.get_source('aws-prod', 'demo')
    assert isinstance(source, Source)
    assert source.kind == 'aws'
    assert source.scope['regions'] == ['us-east-1']
    assert [item['name'] for item in discovery.list_sources('demo')] == ['aws-prod', 'shared']
    assert discovery.load_errors() == []


def test_malformed_env_json_is_a_load_error_not_an_import_error(monkeypatch):
    monkeypatch.setenv(discovery.DISCOVERY_ENV, '{not json')
    assert discovery.list_sources('demo') == []
    assert any('JSON' in message for message in discovery.load_errors())


def test_non_list_env_is_a_load_error(monkeypatch):
    monkeypatch.setenv(discovery.DISCOVERY_ENV, '"not-an-array"')
    assert discovery.list_sources('demo') == []
    assert any('array' in message for message in discovery.load_errors())


def test_env_entry_without_tenant_is_skipped(monkeypatch):
    _env(monkeypatch, [
        {'name': 'orphan', 'kind': 'aws', 'scope': {'account': '1'}},
        _entry('ok', 'demo'),
    ])
    assert [item['name'] for item in discovery.list_sources('demo')] == ['ok']
    assert any('tenant' in message for message in discovery.load_errors())


def test_invalid_env_entries_are_skipped_and_recorded(monkeypatch):
    _env(monkeypatch, [
        'not-a-mapping',
        _entry('bad-kind', 'demo', kind='oracle'),
        _entry('bad-scope', 'demo', scope={'account': '1', 'secret': 'x'}),
        _entry('ok', 'demo'),
    ])
    assert [item['name'] for item in discovery.list_sources('demo')] == ['ok']
    errors = discovery.load_errors()
    assert len(errors) == 3
    assert any('mapping' in message for message in errors)
    assert any('kind' in message for message in errors)
    assert any('scope key' in message for message in errors)


def test_env_is_parsed_once_until_reset(monkeypatch):
    _env(monkeypatch, [_entry('first', 'demo')])
    assert [item['name'] for item in discovery.list_sources('demo')] == ['first']
    _env(monkeypatch, [_entry('second', 'demo')])
    assert [item['name'] for item in discovery.list_sources('demo')] == ['first']
    discovery.reset()
    assert [item['name'] for item in discovery.list_sources('demo')] == ['second']


def test_reset_clears_sources_and_errors(monkeypatch):
    monkeypatch.setenv(discovery.DISCOVERY_ENV, '{broken')
    _add(name='local')
    assert discovery.list_sources('demo') and discovery.load_errors()
    monkeypatch.delenv(discovery.DISCOVERY_ENV)
    discovery.reset()
    assert discovery.list_sources('demo') == []
    assert discovery.load_errors() == []
    assert discovery.get_source('local', 'demo') is None


def test_load_errors_returns_a_detached_copy(monkeypatch):
    monkeypatch.setenv(discovery.DISCOVERY_ENV, '{broken')
    errors = discovery.load_errors()
    errors.append('injected')
    assert 'injected' not in discovery.load_errors()
    assert discovery.load_errors() == discovery.load_errors()


def test_tenant_scoping_wildcard_visibility_and_sorting():
    _add('demo', 'zebra', 'aws', {'account': '1'})
    _add('demo', 'alpha', 'gcp', {'project': 'p'})
    _add('other', 'private', 'azure', {'subscription': 's'})
    _add('*', 'shared', 'kubernetes', {'context': 'ctx'})

    assert [item['name'] for item in discovery.list_sources('demo')] == ['alpha', 'shared', 'zebra']
    assert [item['name'] for item in discovery.list_sources('other')] == ['private', 'shared']
    assert discovery.list_sources('third') == [discovery.get_source('shared', '*').to_dict()]
    assert discovery.plan('demo')['source_count'] == 3


def test_get_source_prefers_tenant_specific_source_over_wildcard():
    _add('*', 'shared', 'gcp', {'project': 'platform'})
    _add('demo', 'shared', 'aws', {'account': '1'})

    assert discovery.get_source('shared', 'demo').kind == 'aws'
    assert discovery.get_source('shared', 'other').tenant == '*'
    assert discovery.get_source('missing', 'demo') is None


def test_create_source_returns_valid_detached_dict_with_defaults():
    data = _add(name='prod', scope={'account': '1', 'regions': ['us-east-1']}, description='prod')
    assert data['name'] == 'prod'
    assert data['kind'] == 'aws'
    assert data['tenant'] == 'demo'
    assert data['valid'] is True
    assert data['description'] == 'prod'
    assert isinstance(data['created_at'], float)

    data['scope']['regions'].append('eu-west-1')
    data['name'] = 'mutated'
    assert discovery.get_source('prod', 'demo').scope['regions'] == ['us-east-1']
    assert discovery.get_source('mutated', 'demo') is None

    plain = _add(name='plain')
    assert plain['description'] == ''
    assert plain['scope'] == {'account': '123'}


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize('name', ['', '   ', 'bad name', 'bad/name', 'x' * 65])
def test_create_source_rejects_invalid_names(name):
    with pytest.raises(DiscoveryError) as caught:
        discovery.create_source('demo', name, 'aws', {'account': '1'})
    assert caught.value.status == 400
    assert discovery.list_sources('demo') == []


def test_create_source_accepts_dots_dashes_and_underscores():
    data = _add(name='aws.prod_eu-1')
    assert data['name'] == 'aws.prod_eu-1'


def test_create_source_rejects_unknown_kind():
    with pytest.raises(DiscoveryError, match='kind') as caught:
        discovery.create_source('demo', 'x', 'oracle', {'account': '1'})
    assert caught.value.status == 400


@pytest.mark.parametrize('kind,scope', [
    ('aws', {'regions': ['us-east-1']}),
    ('azure', {'resource_groups': ['rg']}),
    ('gcp', {'zones': ['asia-south1-a']}),
    ('kubernetes', {'in_cluster': True}),
])
def test_required_scope_keys_are_enforced(kind, scope):
    with pytest.raises(DiscoveryError) as caught:
        discovery.create_source('demo', 'x', kind, scope)
    assert caught.value.status == 400
    assert discovery.list_sources('demo') == []


def test_kubernetes_requires_context_or_cluster_name():
    for index, scope in enumerate(({'context': 'ctx'}, {'cluster_name': 'cluster'})):
        stored = _add(name=f'k{index}', kind='kubernetes', scope=scope)
        assert stored['scope'] == scope


def test_unknown_scope_keys_are_rejected():
    with pytest.raises(DiscoveryError, match='unknown') as caught:
        discovery.create_source('demo', 'x', 'aws', {'account': '1', 'token': 'secret'})
    assert caught.value.status == 400
    with pytest.raises(DiscoveryError, match='scope key'):
        discovery.create_source('demo', 'y', 'azure', {'subscription': 's', 'project': 'p'})
    assert discovery.get_source('x', 'demo') is None
    assert discovery.get_source('y', 'demo') is None


@pytest.mark.parametrize('scope', [
    'not-a-mapping',
    {'account': 42},
    {'account': ['1', 2]},
])
def test_scope_values_must_be_strings_or_lists_of_strings(scope):
    with pytest.raises(DiscoveryError) as caught:
        discovery.create_source('demo', 'x', 'aws', scope)
    assert caught.value.status == 400


@pytest.mark.parametrize('value', ['true', 1])
def test_in_cluster_must_be_a_bool(value):
    with pytest.raises(DiscoveryError, match='in_cluster'):
        discovery.create_source('demo', 'x', 'kubernetes', {'context': 'ctx', 'in_cluster': value})


def test_duplicate_name_within_tenant_raises_409():
    _add(name='duplicate')
    with pytest.raises(DiscoveryError) as caught:
        _add(name='duplicate')
    assert caught.value.status == 409
    assert len(discovery.list_sources('demo')) == 1
    _add('other', 'duplicate')
    assert len(discovery.list_sources('other')) == 1


def test_delete_unknown_returns_false_and_local_delete_succeeds():
    assert discovery.delete_source('missing', 'demo') is False
    _add(name='local')
    assert discovery.delete_source('local', 'demo') is True
    assert discovery.get_source('local', 'demo') is None
    assert discovery.delete_source('local', 'demo') is False


def test_delete_wildcard_source_requires_admin():
    _add('*', 'shared', 'gcp', {'project': 'platform'})
    with pytest.raises(DiscoveryError) as caught:
        discovery.delete_source('shared', 'demo')
    assert caught.value.status == 403
    assert discovery.get_source('shared', 'other') is not None

    assert discovery.delete_source('shared', 'demo', admin=True) is True
    assert discovery.get_source('shared', 'other') is None


# --------------------------------------------------------------------------- plan


def test_plan_spec_mapping_for_aws_azure_and_gcp():
    _add(name='aws-1', scope={'account': '123', 'role_arn': 'arn:role', 'regions': ['us-east-1']})
    _add(name='azure-1', kind='azure', scope={'subscription': 'sub-1', 'resource_groups': ['rg']})
    _add(name='gcp-1', kind='gcp', scope={'project': 'project-1', 'zones': ['z1']})

    rows = {row['name']: row for row in discovery.plan('demo')['sources']}
    assert rows['aws-1']['spec'] == {
        'name': 'aws-1', 'type': 'aws', 'tenant': 'demo',
        'config': {'account': '123', 'role_arn': 'arn:role', 'regions': ['us-east-1']},
    }
    assert rows['azure-1']['spec'] == {
        'name': 'azure-1', 'type': 'azure', 'tenant': 'demo',
        'config': {'subscription_id': 'sub-1', 'resource_groups': ['rg']},
    }
    assert rows['gcp-1']['spec'] == {
        'name': 'gcp-1', 'type': 'gcp', 'tenant': 'demo',
        'config': {'project': 'project-1', 'zones': ['z1']},
    }
    assert 'subscription' not in rows['azure-1']['spec']['config']
    assert all(row['kind'] == row['spec']['type'] for row in rows.values())


def test_plan_spec_mapping_for_kubernetes():
    _add(name='ctx', kind='kubernetes', scope={'context': 'dev-context', 'in_cluster': False})
    _add(name='cluster', kind='kubernetes', scope={
        'cluster_name': 'explicit', 'context': 'ignored', 'in_cluster': True,
    })

    rows = {row['name']: row for row in discovery.plan('demo')['sources']}
    assert rows['ctx']['spec']['config'] == {'cluster_name': 'dev-context', 'in_cluster': False}
    assert rows['cluster']['spec']['config'] == {'cluster_name': 'explicit', 'in_cluster': True}
    assert 'context' not in rows['ctx']['spec']['config']


def test_plan_supported_unsupported_counts_and_read_only_flags(monkeypatch):
    _add(name='ok')
    _add(name='bad', kind='gcp', scope={'project': 'p'})
    real = discovery.plan('demo')
    assert [row['supported'] for row in real['sources']] == [True, True]
    assert all(row['reason'] == '' for row in real['sources'])

    def _builder(spec):
        if spec['name'] == 'bad':
            raise ProviderError('adapter unavailable')
        return object()

    monkeypatch.setattr(discovery, 'build_provider', _builder)
    result = discovery.plan('demo')
    rows = {row['name']: row for row in result['sources']}
    assert rows['ok']['supported'] is True and rows['ok']['reason'] == ''
    assert rows['bad']['supported'] is False
    assert rows['bad']['reason'] == 'adapter unavailable'
    assert result['tenant'] == 'demo'
    assert result['source_count'] == 2
    assert result['supported'] == 1
    assert result['unsupported'] == 1
    assert result['read_only'] is True
    assert result['note'] == NOTE


def test_plan_unsupported_catches_broad_exceptions(monkeypatch):
    def _builder(spec):
        raise RuntimeError('unexpected failure')

    monkeypatch.setattr(discovery, 'build_provider', _builder)
    _add()
    row = discovery.plan('demo')['sources'][0]
    assert row['supported'] is False
    assert row['reason'] == 'unexpected failure'


def test_plan_honours_provider_registry_patch(monkeypatch):
    calls = []

    def _builder(spec):
        calls.append(spec)
        return object()

    monkeypatch.setattr(providers, 'build_provider', _builder)
    _add()
    row = discovery.plan('demo')['sources'][0]
    assert row['supported'] is True
    assert calls == [row['spec']]


def test_plan_never_calls_list_resources(monkeypatch):
    def _explode(*args, **kwargs):
        raise AssertionError('list_resources must not be called')

    for module, class_name in (
        (aws, '_AwsProvider'), (azure, '_AzureProvider'),
        (gcp, '_GcpProvider'), (kubernetes, '_KubernetesProvider'),
    ):
        monkeypatch.setattr(getattr(module, class_name), 'list_resources', _explode)

    _add(name='a')
    _add(name='b', kind='azure', scope={'subscription': 's'})
    _add(name='c', kind='gcp', scope={'project': 'p'})
    _add(name='d', kind='kubernetes', scope={'context': 'ctx'})

    result = discovery.plan('demo')
    assert result['supported'] == 4
    assert result['unsupported'] == 0


def test_plan_empty_result_and_detached_rows():
    empty = discovery.plan('demo')
    assert empty == {
        'tenant': 'demo', 'source_count': 0, 'sources': [],
        'supported': 0, 'unsupported': 0,
        'read_only': True, 'note': NOTE,
    }

    _add(scope={'account': '1', 'regions': ['us-east-1']})
    row = discovery.plan('demo')['sources'][0]
    assert row['tenant'] == 'demo'
    row['scope']['regions'].append('other')
    row['spec']['config']['regions'].append('other')
    assert discovery.get_source('src', 'demo').scope['regions'] == ['us-east-1']
    assert discovery.plan('demo')['sources'][0]['spec']['config']['regions'] == ['us-east-1']
