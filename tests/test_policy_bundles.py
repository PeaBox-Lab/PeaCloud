"""Tests for declarative, offline policy bundles."""

import json
import re

import pytest

import app.inventory as inventory
import app.policy as policy
import app.policy_bundles as bundles_module
from app.policy_bundles import (
    ALLOWED_FIELDS,
    ALLOWED_OPERATORS,
    Bundle,
    BundleError,
    _checksum,
    clear,
    delete_bundle,
    evaluate_bundle,
    export_bundle,
    get_bundle,
    list_bundles,
    register_bundle,
    reset,
    validate_bundle,
    verify_checksum,
)


@pytest.fixture(autouse=True)
def isolated_registry():
    reset()
    yield
    reset()


def _spec(**overrides):
    spec = {
        'name': 'example-bundle',
        'version': '1.0.0',
        'description': 'A harmless declarative bundle.',
        'author': 'Test Author',
        'rules': [
            {
                'name': 'stopped',
                'description': 'Flags stopped resources.',
                'severity': 'low',
                'field': 'state',
                'operator': 'eq',
                'value': 'stopped',
            },
        ],
        'checksum': 'a' * 64,
    }
    spec.update(overrides)
    return spec


def _evaluation_spec():
    rules = [
        {
            'name': 'state-eq',
            'description': 'State matches stopped.',
            'severity': 'low',
            'field': 'state',
            'operator': 'eq',
            'value': 'STOPPED',
        },
        {
            'name': 'owner-exists',
            'description': 'Owner tag is present.',
            'severity': 'medium',
            'field': 'tags.owner',
            'operator': 'exists',
        },
        {
            'name': 'provider-in',
            'description': 'Provider is in the list.',
            'severity': 'high',
            'field': 'provider',
            'operator': 'in',
            'value': ['AWS', 'GCP'],
        },
        {
            'name': 'name-contains',
            'description': 'Name contains api.',
            'severity': 'info',
            'field': 'name',
            'operator': 'contains',
            'value': 'API',
        },
        {
            'name': 'region-not-in',
            'description': 'Region is outside the list.',
            'severity': 'medium',
            'field': 'region',
            'operator': 'not_in',
            'value': ['ap-south-1'],
        },
        {
            'name': 'state-ne',
            'description': 'State is not running.',
            'severity': 'low',
            'field': 'state',
            'operator': 'ne',
            'value': 'running',
        },
    ]
    return _spec(name='ops-bundle', rules=rules, checksum='b' * 64)


def _evaluation_resources():
    return [
        {
            'id': 'vm-01',
            'name': 'payments-api',
            'provider': 'aws',
            'type': 'virtual-machine',
            'region': 'ap-south-1',
            'state': 'stopped',
            'tenant': 'tenant-a',
            'tags': {'OWNER': 'alice'},
        },
        {
            'id': 'db-01',
            'name': 'customer-db',
            'provider': 'gcp',
            'type': 'database',
            'region': 'centralindia',
            'state': 'available',
            'tenant': 'tenant-a',
            'tags': {'owner': '   '},
        },
        {
            'id': 'vm-99',
            'name': 'other-api',
            'provider': 'aws',
            'type': 'virtual-machine',
            'region': 'centralindia',
            'state': 'stopped',
            'tenant': 'tenant-b',
            'tags': {'OWNER': 'bob'},
        },
    ]


def test_validate_bundle_returns_normalized_detached_dict():
    spec = _spec(
        version='1.2.3-rc.1',
        checksum='A' * 64,
        trust='verified',
        enabled=False,
        source='catalog',
        rules=[
            {
                'name': 'provider-in',
                'description': 'Provider allow-list.',
                'severity': 'high',
                'field': 'provider',
                'operator': 'in',
                'value': [' AWS ', 'GCP'],
            },
            {
                'name': 'owner-exists',
                'description': 'Owner tag check.',
                'severity': 'medium',
                'field': 'tags.owner',
                'operator': 'exists',
                'value': 'ignored',
            },
        ],
    )

    normalized = validate_bundle(spec)

    assert normalized == {
        'name': 'example-bundle',
        'version': '1.2.3-rc.1',
        'description': 'A harmless declarative bundle.',
        'author': 'Test Author',
        'rules': [
            {
                'name': 'provider-in',
                'description': 'Provider allow-list.',
                'severity': 'high',
                'field': 'provider',
                'operator': 'in',
                'value': ['AWS', 'GCP'],
            },
            {
                'name': 'owner-exists',
                'description': 'Owner tag check.',
                'severity': 'medium',
                'field': 'tags.owner',
                'operator': 'exists',
                'value': None,
            },
        ],
        'checksum': 'a' * 64,
        'trust': 'verified',
        'enabled': False,
        'source': 'catalog',
    }
    assert Bundle(**normalized).to_dict() == normalized

    spec['rules'][0]['value'].append('AZURE')
    spec['rules'][1]['description'] = 'changed'
    assert normalized['rules'][0]['value'] == ['AWS', 'GCP']
    assert normalized['rules'][1]['description'] == 'Owner tag check.'

    normalized['rules'][0]['value'].append('AZURE')
    assert spec['rules'][0]['value'] == [' AWS ', 'GCP', 'AZURE']


@pytest.mark.parametrize('overrides', [
    {'name': ''},
    {'name': None},
    {'version': ''},
    {'version': '1.2'},
    {'version': 'v1.2.3'},
    {'version': '1.2.3+'},
    {'checksum': 'abc'},
    {'checksum': 'g' * 64},
    {'checksum': ''},
    {'description': '  '},
    {'author': ''},
    {'rules': []},
    {'rules': 'not-a-list'},
    {'rules': [{}]},
    {'rules': [{'name': 'x'}]},
    {'rules': [{'name': 'x', 'description': 'd', 'severity': 'bogus',
                'field': 'state', 'operator': 'eq', 'value': 'stopped'}]},
    {'rules': [{'name': 'x', 'description': 'd', 'severity': 'low',
                'field': 'secret', 'operator': 'eq', 'value': 'stopped'}]},
    {'rules': [{'name': 'x', 'description': 'd', 'severity': 'low',
                'field': 'state', 'operator': 'matches', 'value': 'stopped'}]},
    {'rules': [{'name': 'x', 'description': 'd', 'severity': 'low',
                'field': 'state', 'operator': 'eq'}]},
    {'rules': [{'name': 'x', 'description': 'd', 'severity': 'low',
                'field': 'state', 'operator': 'eq', 'value': ['stopped']}]},
    {'rules': [{'name': 'x', 'description': 'd', 'severity': 'low',
                'field': 'state', 'operator': 'in', 'value': 'stopped'}]},
    {'rules': [{'name': 'x', 'description': 'd', 'severity': 'low',
                'field': 'state', 'operator': 'in', 'value': [{}]}]},
    {'rules': [
        {'name': 'duplicate', 'description': 'd', 'severity': 'low',
         'field': 'state', 'operator': 'eq', 'value': 'stopped'},
        {'name': 'duplicate', 'description': 'd2', 'severity': 'low',
         'field': 'state', 'operator': 'eq', 'value': 'running'},
    ]},
    {'enabled': 1},
    {'trust': '  '},
    {'source': ''},
])
def test_validate_bundle_rejects_invalid_specs(overrides):
    with pytest.raises(BundleError):
        validate_bundle(_spec(**overrides))


def test_validate_bundle_rejects_non_dict():
    with pytest.raises(BundleError):
        validate_bundle(['not', 'a', 'dict'])


def test_allowed_constants_come_from_the_static_vocabulary():
    assert ALLOWED_FIELDS == (
        'name', 'provider', 'type', 'region', 'state', 'source',
        'tags.owner', 'tags.team', 'tags.cost_center', 'tags.environment',
    )
    assert ALLOWED_OPERATORS == ('eq', 'ne', 'in', 'not_in', 'contains', 'exists')
    for severity in policy.SEVERITIES:
        assert validate_bundle(_spec(rules=[{
            'name': 'sev-check',
            'description': 'Severity check.',
            'severity': severity,
            'field': 'name',
            'operator': 'exists',
        }]))['rules'][0]['severity'] == severity


def test_builtin_catalog_shape_and_checksums():
    listed = list_bundles()
    names = [item['name'] for item in listed]

    assert names == ['baseline-v1', 'cost-hygiene-v1']
    assert all(item['trust'] == 'community' for item in listed)
    assert all(item['source'] == 'builtin' for item in listed)
    assert all(item['enabled'] for item in listed)
    assert all(re.fullmatch(r'[0-9a-f]{64}', item['checksum']) for item in listed)
    assert all(item['checksum'] == _checksum(item) for item in listed)

    by_name = {item['name']: item for item in listed}
    baseline = by_name['baseline-v1']
    assert [(rule['name'], rule['field'], rule['operator'], rule['severity'])
            for rule in baseline['rules']] == [
        ('owner-required', 'tags.owner', 'exists', 'medium'),
        ('stopped-instance', 'state', 'eq', 'low'),
    ]
    assert baseline['rules'][1]['value'] == 'stopped'

    hygiene = by_name['cost-hygiene-v1']
    assert [(rule['name'], rule['field'], rule['operator'], rule['severity'])
            for rule in hygiene['rules']] == [
        ('team-required', 'tags.team', 'exists', 'medium'),
        ('named-resource', 'name', 'exists', 'low'),
    ]

    assert list_bundles(trust='community') == listed
    assert list_bundles(trust='verified') == []
    assert list_bundles(enabled_only=True) == listed
    assert all(isinstance(bundles_module.bundles[name], Bundle) for name in names)


def test_register_replace_list_and_get_keep_registry_isolated():
    registered = register_bundle(_spec(
        name='extra-bundle',
        version='2.0.0',
        trust='verified',
        enabled=False,
        source='catalog',
        checksum='c' * 64,
    ))

    assert isinstance(registered, Bundle)
    assert registered.to_dict()['name'] == 'extra-bundle'
    assert registered['name'] == 'extra-bundle'
    assert registered.get('trust') == 'verified'

    with pytest.raises(BundleError):
        register_bundle(_spec(name='extra-bundle'))

    fetched = get_bundle('extra-bundle')
    assert fetched is not None
    assert fetched.to_dict() == registered.to_dict()
    fetched.rules[0]['description'] = 'mutated'
    assert get_bundle('extra-bundle').rules[0]['description'] == 'Flags stopped resources.'

    replacement = register_bundle(_spec(
        name='extra-bundle', version='3.0.0', checksum='d' * 64,
        trust='verified',
    ), replace=True)
    assert replacement.version == '3.0.0'
    assert get_bundle('extra-bundle').version == '3.0.0'

    assert [item['name'] for item in list_bundles(trust='verified')] == ['extra-bundle']
    assert [item['name'] for item in list_bundles(enabled_only=True)] == [
        'baseline-v1', 'cost-hygiene-v1', 'extra-bundle',
    ]
    assert get_bundle('missing-bundle') is None


def test_verify_checksum_is_constant_time_comparison():
    checksum = get_bundle('baseline-v1').checksum

    assert verify_checksum('baseline-v1', checksum)
    assert verify_checksum('baseline-v1', checksum.upper())
    assert verify_checksum('baseline-v1', f'  {checksum}  ')
    assert not verify_checksum('baseline-v1', '0' * 64)
    assert not verify_checksum('baseline-v1', 'not-a-checksum')
    assert not verify_checksum('baseline-v1', None)
    assert not verify_checksum('missing-bundle', checksum)


def test_evaluate_bundle_covers_all_operators_and_tenant_isolation():
    register_bundle(_evaluation_spec())

    result = evaluate_bundle('ops-bundle', 'tenant-a', resources=_evaluation_resources())

    assert result['tenant'] == 'tenant-a'
    assert result['bundle'] == 'ops-bundle'
    assert result['read_only'] is True
    assert result['summary'] == {'findings': 8}
    assert len(result['findings']) == 8

    by_id = {item['id']: item for item in result['findings']}
    assert set(by_id) == {
        'tenant-a:bundle:ops-bundle:state-eq:vm-01',
        'tenant-a:bundle:ops-bundle:owner-exists:vm-01',
        'tenant-a:bundle:ops-bundle:provider-in:vm-01',
        'tenant-a:bundle:ops-bundle:name-contains:vm-01',
        'tenant-a:bundle:ops-bundle:state-ne:vm-01',
        'tenant-a:bundle:ops-bundle:provider-in:db-01',
        'tenant-a:bundle:ops-bundle:region-not-in:db-01',
        'tenant-a:bundle:ops-bundle:state-ne:db-01',
    }

    finding = by_id['tenant-a:bundle:ops-bundle:state-eq:vm-01']
    assert finding['rule'] == 'ops-bundle/state-eq'
    assert finding['severity'] == 'low'
    assert finding['resource_id'] == 'vm-01'
    assert finding['resource_name'] == 'payments-api'
    assert finding['message'] == 'ops-bundle/state-eq: State matches stopped.'
    assert finding['proposed_action'] is None
    assert finding['read_only'] is True
    assert finding['evidence']['field'] == 'state'
    assert finding['evidence']['operator'] == 'eq'
    assert finding['evidence']['value'] == 'STOPPED'
    assert finding['evidence']['observed'] == 'stopped'

    owner_finding = by_id['tenant-a:bundle:ops-bundle:owner-exists:vm-01']
    assert owner_finding['evidence']['observed'] == 'alice'
    assert owner_finding['evidence']['tags'] == {'OWNER': 'alice'}

    assert 'tenant-b' not in json.dumps(result)


def test_evaluate_bundle_reads_inventory_when_resources_are_omitted(monkeypatch):
    register_bundle(_evaluation_spec())
    calls = []

    def fake_resource_dicts(tenant):
        calls.append(tenant)
        return _evaluation_resources()

    monkeypatch.setattr(inventory, 'resource_dicts', fake_resource_dicts)

    result = evaluate_bundle('ops-bundle', ' tenant-a ')

    assert calls == ['tenant-a']
    assert result['tenant'] == 'tenant-a'
    assert result['summary']['findings'] == 8


def test_evaluate_bundle_empty_inventory_and_rejects_bad_requests():
    register_bundle(_evaluation_spec())

    result = evaluate_bundle('ops-bundle', 'tenant-a', resources=[])

    assert result == {
        'tenant': 'tenant-a',
        'bundle': 'ops-bundle',
        'findings': [],
        'summary': {'findings': 0},
        'read_only': True,
    }
    assert evaluate_bundle('ops-bundle', 'tenant-a', resources=None).__class__ is dict

    with pytest.raises(BundleError):
        evaluate_bundle('missing-bundle', 'tenant-a', resources=[])
    with pytest.raises(BundleError):
        evaluate_bundle('ops-bundle', '', resources=[])

    disabled = _spec(name='disabled-bundle', enabled=False)
    register_bundle(disabled)
    with pytest.raises(BundleError):
        evaluate_bundle('disabled-bundle', 'tenant-a', resources=[])


def test_evaluate_bundle_isolates_bad_rules_and_resources(monkeypatch):
    register_bundle(_evaluation_spec())
    real_matches = bundles_module._matches

    def flaky_matches(observed, operator, expected):
        if operator == 'contains':
            raise RuntimeError('deliberately broken rule')
        return real_matches(observed, operator, expected)

    monkeypatch.setattr(bundles_module, '_matches', flaky_matches)

    result = evaluate_bundle('ops-bundle', 'tenant-a', resources=[
        object(),  # not a resource dict
        None,
        {
            'id': 'vm-01',
            'name': 'payments-api',
            'provider': 'aws',
            'region': 'ap-south-1',
            'state': 'stopped',
            'tenant': 'tenant-a',
            'tags': None,
        },
    ])

    assert result['summary']['findings'] == 3
    assert [item['rule'] for item in result['findings']] == [
        'ops-bundle/state-eq',
        'ops-bundle/provider-in',
        'ops-bundle/state-ne',
    ]


def test_builtin_evaluation_writes_no_findings_or_rules():
    rules_before = dict(policy.rules)
    policy.finding_store.clear('tenant-a')
    resources = [
        {
            'id': 'vm-01',
            'name': 'payments-api',
            'provider': 'aws',
            'region': 'ap-south-1',
            'state': 'stopped',
            'tenant': 'tenant-a',
            'tags': {'Owner': 'alice', 'TEAM': 'platform'},
        },
    ]

    baseline = evaluate_bundle('baseline-v1', 'tenant-a', resources=resources)
    hygiene = evaluate_bundle('cost-hygiene-v1', 'tenant-a', resources=resources)

    assert [item['rule'] for item in baseline['findings']] == [
        'baseline-v1/owner-required',
        'baseline-v1/stopped-instance',
    ]
    assert [item['rule'] for item in hygiene['findings']] == [
        'cost-hygiene-v1/team-required',
        'cost-hygiene-v1/named-resource',
    ]
    assert policy.rules == rules_before
    assert policy.finding_store.for_tenant('tenant-a') == []


def _contains_callable(value):
    if callable(value):
        return True
    if isinstance(value, dict):
        return any(_contains_callable(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_contains_callable(item) for item in value)
    return False


def test_export_bundle_is_deterministic_detached_and_json_safe():
    exported = export_bundle('baseline-v1')

    assert exported == export_bundle('baseline-v1')
    assert exported['format'] == 'peacloud-policy-bundle-v1'
    assert exported['checksum'] == _checksum(exported)
    assert not _contains_callable(exported)
    assert json.loads(json.dumps(exported)) == exported

    exported['rules'][0]['name'] = 'mutated'
    exported['rules'].append({'name': 'extra'})
    assert get_bundle('baseline-v1').rules[0]['name'] == 'owner-required'
    assert len(get_bundle('baseline-v1').rules) == 2

    with pytest.raises(BundleError):
        export_bundle('missing-bundle')


def test_delete_bundle_removes_custom_and_builtin_until_reset():
    original = list_bundles()
    register_bundle(_spec(name='temporary-bundle', checksum='e' * 64))

    assert delete_bundle('temporary-bundle') is True
    assert get_bundle('temporary-bundle') is None
    assert delete_bundle('temporary-bundle') is False
    assert delete_bundle('missing-bundle') is False

    assert delete_bundle('baseline-v1') is True
    assert get_bundle('baseline-v1') is None
    assert 'baseline-v1' not in [item['name'] for item in list_bundles()]
    assert get_bundle('cost-hygiene-v1') is not None

    reset()
    assert list_bundles() == original


def test_clear_and_reset_restore_builtins():
    original = list_bundles()
    register_bundle(_spec(name='temporary-bundle', checksum='e' * 64))
    register_bundle(_spec(name='baseline-v1', checksum='f' * 64, enabled=False), replace=True)

    assert get_bundle('temporary-bundle') is not None
    assert get_bundle('baseline-v1').enabled is False

    clear()
    assert get_bundle('temporary-bundle') is None
    assert list_bundles() == original

    register_bundle(_spec(name='temporary-bundle', checksum='e' * 64))
    reset()
    assert get_bundle('temporary-bundle') is None
    assert list_bundles() == original
