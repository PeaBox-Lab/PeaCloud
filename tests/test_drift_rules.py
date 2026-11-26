"""Tests for deterministic, read-only rule evaluation over drift diffs."""

import json
from types import SimpleNamespace

import pytest

import app.policy as policy
import app.snapshots as snapshots
from app import drift_rules
from app.drift_rules import DriftRule, DriftRuleError, drift_rule_registry

TENANT = 'acme'

BUILTIN_EXPECTED = {
    'unexpected-resource-added': ('high', {'kind': 'resource_added'}),
    'resource-removed': ('high', {'kind': 'resource_removed'}),
    'state-changed': ('high', {'kind': 'state_changed'}),
    'owner-removed': ('medium', {'kind': 'tag_removed', 'tag': 'owner'}),
    'region-changed': ('medium', {'kind': 'field_changed', 'field': 'region'}),
}

FINDING_KEYS = {
    'id', 'tenant', 'rule', 'severity', 'resource_id', 'resource_name',
    'message', 'evidence', 'proposed_action', 'read_only',
}


@pytest.fixture(autouse=True)
def isolated_drift_rules(monkeypatch):
    """Keep the rule registry and rule env isolated around every test."""

    monkeypatch.delenv(drift_rules.DRIFT_RULES_ENV, raising=False)
    drift_rules.reset()
    yield
    drift_rules.reset()
    monkeypatch.delenv(drift_rules.DRIFT_RULES_ENV, raising=False)


def resource(resource_id, **overrides):
    data = {
        'id': resource_id,
        'name': f'name-{resource_id}',
        'provider': 'aws',
        'type': 'vm',
        'region': 'us-east-1',
        'state': 'running',
        'tags': {'owner': 'alice', 'env': 'dev'},
        'extra': {'vcpus': 2},
        'source': 'test',
    }
    data.update(overrides)
    return data


def change(field, before, after):
    return {'field': field, 'before': before, 'after': after}


def changed_entry(resource_id, changes, **overrides):
    data = {
        'id': resource_id,
        'name': f'name-{resource_id}',
        'provider': 'aws',
        'changes': changes,
        'severity': 'high',
    }
    data.update(overrides)
    return data


def make_diff(added=None, removed=None, changed_entries=None):
    added = added or []
    removed = removed or []
    changed_entries = changed_entries or []
    return {
        'tenant': TENANT,
        'from': None,
        'to': None,
        'added': added,
        'removed': removed,
        'changed': changed_entries,
        'summary': {
            'added': len(added),
            'removed': len(removed),
            'changed': len(changed_entries),
            'total_changes': sum(
                len(item['changes'])
                for item in changed_entries
                if isinstance(item, dict) and isinstance(item.get('changes'), list)
            ),
        },
        'read_only': True,
    }


def sample_diff():
    return make_diff(
        added=[resource('new')],
        removed=[resource('gone')],
        changed_entries=[changed_entry('vm-1', [
            change('state', 'running', 'stopped'),
            change('region', 'us-east-1', 'eu-west-1'),
            change('tags', {'owner': 'alice', 'env': 'dev'}, {'env': 'dev'}),
        ])],
    )


def findings_by_rule(findings):
    return {item['rule']: item for item in findings}


def test_builtin_catalog_shape_and_detached_to_dict():
    catalog = drift_rule_registry.list_rules()
    assert [item['name'] for item in catalog] == sorted(BUILTIN_EXPECTED)

    for entry in catalog:
        name = entry['name']
        severity, condition = BUILTIN_EXPECTED[name]
        assert set(entry) == {'name', 'description', 'severity', 'condition', 'enabled'}
        assert entry['severity'] == severity
        assert entry['condition'] == condition
        assert entry['enabled'] is True
        assert isinstance(entry['description'], str) and entry['description']

    json.dumps(catalog)

    payload = drift_rule_registry.get('unexpected-resource-added').to_dict()
    payload['condition']['kind'] = 'tampered'
    assert drift_rule_registry.get('unexpected-resource-added').condition == {
        'kind': 'resource_added'
    }


def test_get_and_enabled_only_catalog():
    assert drift_rule_registry.get('not-a-rule') is None

    drift_rule_registry.register({
        'name': 'disabled-check',
        'description': 'off by default',
        'severity': 'info',
        'condition': {'kind': 'resource_added'},
        'enabled': False,
    })
    names = [item['name'] for item in drift_rule_registry.list_rules(enabled_only=True)]
    assert 'disabled-check' not in names
    assert set(BUILTIN_EXPECTED) <= set(names)

    fetched = drift_rule_registry.get('disabled-check')
    assert isinstance(fetched, DriftRule) and fetched.enabled is False
    fetched.enabled = True
    assert drift_rule_registry.get('disabled-check').enabled is False


def test_register_dict_and_replace():
    spec = {
        'name': 'custom',
        'description': 'custom check',
        'severity': 'low',
        'condition': {'kind': 'field_changed', 'field': 'name'},
        'enabled': False,
    }
    registered = drift_rule_registry.register(spec)
    assert isinstance(registered, DriftRule)
    assert registered.to_dict() == spec

    with pytest.raises(DriftRuleError):
        drift_rule_registry.register(spec)

    drift_rule_registry.register(dict(spec, description='replacement', enabled=True),
                                 replace=True)
    assert drift_rule_registry.get('custom').description == 'replacement'
    assert drift_rule_registry.get('custom').enabled is True

    instance = DriftRule('instance', 'from instance', 'info', {'kind': 'resource_removed'})
    drift_rule_registry.register(instance)
    assert drift_rule_registry.get('instance').to_dict() == instance.to_dict()


@pytest.mark.parametrize('spec', [
    {'name': '', 'description': 'x', 'severity': 'low', 'condition': {'kind': 'resource_added'}},
    {'name': '  ', 'description': 'x', 'severity': 'low', 'condition': {'kind': 'resource_added'}},
    {'name': 'x', 'description': '', 'severity': 'low', 'condition': {'kind': 'resource_added'}},
    {'name': 'x', 'description': '   ', 'severity': 'low', 'condition': {'kind': 'resource_added'}},
    {'name': 'x', 'description': 'x', 'severity': 'urgent', 'condition': {'kind': 'resource_added'}},
    {'name': 'x', 'description': 'x', 'severity': 'HIGH', 'condition': {'kind': 'resource_added'}},
    {'name': 'x', 'description': 'x', 'severity': 'low'},
    {'name': 'x', 'description': 'x', 'severity': 'low', 'condition': []},
    {'name': 'x', 'description': 'x', 'severity': 'low', 'condition': {}},
    {'name': 'x', 'description': 'x', 'severity': 'low',
     'condition': {'kind': 'unknown_kind'}},
    {'name': 'x', 'description': 'x', 'severity': 'low',
     'condition': {'kind': 'field_changed'}},
    {'name': 'x', 'description': 'x', 'severity': 'low',
     'condition': {'kind': 'field_changed', 'field': ''}},
    {'name': 'x', 'description': 'x', 'severity': 'low',
     'condition': {'kind': 'tag_removed'}},
    {'name': 'x', 'description': 'x', 'severity': 'low',
     'condition': {'kind': 'resource_added', 'provider': 42}},
    {'name': 'x', 'description': 'x', 'severity': 'low',
     'condition': {'kind': 'state_changed', 'from': 1}},
    {'name': 'x', 'description': 'x', 'severity': 'low',
     'condition': {'kind': 'state_changed'}, 'enabled': 'yes'},
])
def test_register_validation(spec):
    with pytest.raises(DriftRuleError):
        drift_rule_registry.register(spec)


def test_register_rejects_unsupported_rule_type():
    with pytest.raises(DriftRuleError):
        drift_rule_registry.register('not-a-spec')


def test_builtin_rules_evaluate_each_condition_kind():
    findings = drift_rules.evaluate_diff(sample_diff(), TENANT)
    by_rule = findings_by_rule(findings)

    assert set(by_rule) == set(BUILTIN_EXPECTED)
    assert {item['severity'] for item in findings} == {'high', 'medium'}
    assert by_rule['unexpected-resource-added']['resource_id'] == 'new'
    assert by_rule['resource-removed']['resource_id'] == 'gone'
    assert by_rule['state-changed']['resource_id'] == 'vm-1'
    assert by_rule['owner-removed']['resource_id'] == 'vm-1'
    assert by_rule['region-changed']['resource_id'] == 'vm-1'

    for finding in findings:
        assert set(finding) == FINDING_KEYS
        assert finding['tenant'] == TENANT
        assert finding['id'] == f'{TENANT}:{finding["rule"]}:{finding["resource_id"]}'
        assert finding['resource_name'] == finding['resource_id'] or finding['resource_name']
        assert finding['message']
        assert finding['evidence']
        assert finding['proposed_action'] is None
        assert finding['read_only'] is True

    assert by_rule['unexpected-resource-added']['evidence']['provider'] == 'aws'
    assert by_rule['unexpected-resource-added']['evidence']['tags'] == {
        'owner': 'alice', 'env': 'dev',
    }
    assert by_rule['state-changed']['evidence']['field'] == 'state'
    assert by_rule['state-changed']['evidence']['before'] == 'running'
    assert by_rule['state-changed']['evidence']['after'] == 'stopped'
    assert by_rule['owner-removed']['evidence']['tag'] == 'owner'
    assert 'owner' not in by_rule['owner-removed']['evidence']['after']
    json.dumps(findings)


def test_findings_are_sorted_deterministically():
    first = drift_rules.evaluate_diff(sample_diff(), TENANT)
    second = drift_rules.evaluate_diff(sample_diff(), TENANT)
    assert first == second
    assert [item['severity'] for item in first] == [
        'high', 'high', 'high', 'medium', 'medium',
    ]
    assert [item['rule'] for item in first] == [
        'resource-removed', 'state-changed', 'unexpected-resource-added',
        'owner-removed', 'region-changed',
    ]


def test_resource_added_provider_filter():
    drift_rule_registry.register({
        'name': 'gcp-added',
        'description': 'new GCP resource',
        'severity': 'info',
        'condition': {'kind': 'resource_added', 'provider': 'GCP'},
    })
    for rule_name in BUILTIN_EXPECTED:
        drift_rule_registry.register(
            dict(drift_rule_registry.get(rule_name).to_dict(), enabled=False),
            replace=True,
        )

    diff = make_diff(added=[
        resource('gcp-1', provider='gcp'),
        resource('aws-1', provider='AWS'),
        resource('no-provider', provider=None),
    ])

    ids = [item['resource_id'] for item in drift_rules.evaluate_diff(diff, TENANT)]
    assert ids == ['gcp-1']


def test_state_changed_from_to_filters():
    drift_rule_registry.register({
        'name': 'started',
        'description': 'started transition',
        'severity': 'low',
        'condition': {'kind': 'state_changed', 'from': 'stopped', 'to': 'running'},
    })
    for rule_name in BUILTIN_EXPECTED:
        drift_rule_registry.register(
            dict(drift_rule_registry.get(rule_name).to_dict(), enabled=False),
            replace=True,
        )

    diff = make_diff(changed_entries=[
        changed_entry('a', [change('state', 'stopped', 'running')]),
        changed_entry('b', [change('state', 'running', 'stopped')]),
        changed_entry('c', [change('state', 'stopped', 'stopped')]),
    ])

    findings = drift_rules.evaluate_diff(diff, TENANT)
    assert [item['resource_id'] for item in findings] == ['a']


def test_field_changed_filters_and_required_field():
    drift_rule_registry.register({
        'name': 'region-promotion',
        'description': 'region moved from r1 to r2',
        'severity': 'medium',
        'condition': {
            'kind': 'field_changed', 'field': 'region', 'from': 'r1', 'to': 'r2',
        },
    })
    for rule_name in BUILTIN_EXPECTED:
        drift_rule_registry.register(
            dict(drift_rule_registry.get(rule_name).to_dict(), enabled=False),
            replace=True,
        )

    diff = make_diff(changed_entries=[
        changed_entry('a', [change('region', 'r1', 'r2')]),
        changed_entry('b', [change('region', 'r1', 'r3')]),
        changed_entry('c', [change('state', 'r1', 'r2')]),
    ])

    findings = drift_rules.evaluate_diff(diff, TENANT)
    assert [item['resource_id'] for item in findings] == ['a']
    assert findings[0]['evidence']['field'] == 'region'


def test_tag_removed_only_when_key_disappears():
    drift_rule_registry.register({
        'name': 'env-removed',
        'description': 'environment tag was removed',
        'severity': 'low',
        'condition': {'kind': 'tag_removed', 'tag': 'env'},
    })
    for rule_name in BUILTIN_EXPECTED:
        drift_rule_registry.register(
            dict(drift_rule_registry.get(rule_name).to_dict(), enabled=False),
            replace=True,
        )

    diff = make_diff(changed_entries=[
        changed_entry('removed', [change('tags', {'env': 'dev'}, {})]),
        changed_entry('value-changed', [change('tags', {'env': 'dev'}, {'env': 'prod'})]),
        changed_entry('never-present', [change('tags', {'owner': 'a'}, {'owner': 'b'})]),
        changed_entry('bad-tags', [change('tags', ['env'], {})]),
    ])

    findings = drift_rules.evaluate_diff(diff, TENANT)
    assert [item['resource_id'] for item in findings] == ['removed']
    assert findings[0]['evidence']['tag'] == 'env'


def test_defensive_parsing_of_objects_and_malformed_entries():
    drift_rule_registry.register({
        'name': 'objects',
        'description': 'object entries still evaluate',
        'severity': 'info',
        'condition': {'kind': 'state_changed'},
    })
    drift_rule_registry.register({
        'name': 'objects-added',
        'description': 'object resources are evaluated too',
        'severity': 'info',
        'condition': {'kind': 'resource_added'},
    })
    for rule_name in BUILTIN_EXPECTED:
        drift_rule_registry.register(
            dict(drift_rule_registry.get(rule_name).to_dict(), enabled=False),
            replace=True,
        )

    diff = make_diff(
        added=[None, 'bad', {}, SimpleNamespace(id='obj-added', name='Object',
                                                provider='gcp', tags={'owner': 'alice'})],
        changed_entries=[
            None,
            {},
            SimpleNamespace(id='obj-changed', changes=[
                'bad',
                SimpleNamespace(),
                SimpleNamespace(field='state', before='stopped', after='running'),
            ]),
            SimpleNamespace(id='obj-state', name='Object state', provider='aws', changes=[
                {'field': 'state', 'before': 'running', 'after': 'stopped'},
                SimpleNamespace(field='region', before='r1', after='r2'),
            ]),
        ],
    )

    findings = drift_rules.evaluate_diff(diff, TENANT)
    by_id = {item['id']: item for item in findings}
    assert set(by_id) == {
        f'{TENANT}:objects-added:obj-added',
        f'{TENANT}:objects:obj-state',
        f'{TENANT}:objects:obj-changed',
    }
    assert by_id[f'{TENANT}:objects-added:obj-added']['resource_name'] == 'Object'
    state_finding = by_id[f'{TENANT}:objects:obj-state']
    assert state_finding['evidence']['field'] == 'state'
    assert state_finding['evidence']['provider'] == 'aws'


def test_tenant_scoping_of_finding_ids():
    diff = sample_diff()
    before = json.dumps(diff, sort_keys=True)

    acme = drift_rules.evaluate_diff(diff, 'acme')
    other = drift_rules.evaluate_diff(diff, 'other-tenant')

    assert acme and other
    assert all(item['tenant'] == 'acme' for item in acme)
    assert all(item['id'].startswith('acme:') for item in acme)
    assert all(item['tenant'] == 'other-tenant' for item in other)
    assert all(item['id'].startswith('other-tenant:') for item in other)
    assert {item['id'].split(':', 1)[1] for item in acme} == {
        item['id'].split(':', 1)[1] for item in other
    }
    assert json.dumps(diff, sort_keys=True) == before


def test_empty_and_malformed_diff_produce_no_findings():
    empty = make_diff()
    assert drift_rules.evaluate_diff(empty, TENANT) == []
    assert drift_rules.evaluate_diff(None, TENANT) == []
    assert drift_rules.evaluate_diff('not-a-diff', TENANT) == []
    assert drift_rules.evaluate_diff({}, TENANT) == []


def test_disabled_rules_are_skipped():
    drift_rule_registry.register(
        dict(drift_rule_registry.get('unexpected-resource-added').to_dict(),
             enabled=False),
        replace=True,
    )
    findings = drift_rules.evaluate_diff(make_diff(added=[resource('new')]), TENANT)
    assert findings == []


def test_run_drift_check_is_read_only_and_summarizes_findings(monkeypatch):
    diff = sample_diff()
    before = json.dumps(diff, sort_keys=True)
    calls = []

    def fake_diff_latest(tenant):
        calls.append(tenant)
        return diff

    def forbidden(*args, **kwargs):
        raise AssertionError('run_drift_check must not write findings')

    monkeypatch.setattr(snapshots, 'diff_latest', fake_diff_latest)
    monkeypatch.setattr(policy.finding_store, 'add_many', forbidden)
    monkeypatch.setattr(policy.finding_store, 'clear', forbidden)

    result = drift_rules.run_drift_check(TENANT)

    assert calls == [TENANT]
    assert set(result) == {'tenant', 'diff', 'findings', 'summary', 'read_only'}
    assert result['tenant'] == TENANT
    assert result['diff'] is diff
    assert result['read_only'] is True
    assert result['findings'] == drift_rules.evaluate_diff(diff, TENANT)
    assert result['summary'] == {
        'findings': 5, 'by_severity': {'high': 3, 'medium': 2},
    }
    assert json.dumps(diff, sort_keys=True) == before


def test_env_rules_load_on_reset(monkeypatch):
    spec = {
        'name': 'env-added',
        'description': 'custom rule from the environment',
        'severity': 'info',
        'condition': {'kind': 'resource_added', 'provider': 'gcp'},
    }
    monkeypatch.setenv(drift_rules.DRIFT_RULES_ENV, json.dumps([spec]))
    drift_rules.reset()

    assert drift_rule_registry.get('env-added').severity == 'info'
    findings = drift_rules.evaluate_diff(
        make_diff(added=[resource('gcp-1', provider='gcp')]), TENANT
    )
    env_finding = next(item for item in findings if item['rule'] == 'env-added')
    assert env_finding['id'] == f'{TENANT}:env-added:gcp-1'

    monkeypatch.setenv(drift_rules.DRIFT_RULES_ENV, '{not json')
    drift_rules.reset()
    assert drift_rule_registry.get('env-added') is None
    assert set(drift_rule_registry.get(rule).name for rule in BUILTIN_EXPECTED) == set(
        BUILTIN_EXPECTED
    )


def test_env_rule_can_override_builtin_and_invalid_specs_are_skipped(monkeypatch):
    specs = [
        {
            'name': 'unexpected-resource-added',
            'description': 'downgraded by configuration',
            'severity': 'info',
            'condition': {'kind': 'resource_added'},
        },
        {'name': '', 'description': 'invalid', 'severity': 'low',
         'condition': {'kind': 'resource_added'}},
        None,
    ]
    monkeypatch.setenv(drift_rules.DRIFT_RULES_ENV, json.dumps(specs))
    drift_rules.reset()

    assert drift_rule_registry.get('unexpected-resource-added').severity == 'info'
    assert len(drift_rule_registry.list_rules()) == len(BUILTIN_EXPECTED)


def test_reset_restores_builtins_without_touching_findings(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('reset must not touch the finding store')

    monkeypatch.setattr(policy.finding_store, 'add_many', forbidden)
    monkeypatch.setattr(policy.finding_store, 'clear', forbidden)

    drift_rule_registry.register({
        'name': 'temporary',
        'description': 'goes away on reset',
        'severity': 'low',
        'condition': {'kind': 'resource_added'},
    })
    drift_rule_registry.register(
        dict(drift_rule_registry.get('state-changed').to_dict(), enabled=False),
        replace=True,
    )
    assert drift_rule_registry.get('temporary') is not None
    assert drift_rule_registry.get('state-changed').enabled is False

    drift_rules.reset()

    assert drift_rule_registry.get('temporary') is None
    assert drift_rule_registry.get('state-changed').enabled is True
    assert [item['name'] for item in drift_rule_registry.list_rules()] == sorted(
        BUILTIN_EXPECTED
    )
