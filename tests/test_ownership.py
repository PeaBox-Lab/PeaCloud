"""Tests for tag-derived ownership, cost correlation and read-only views."""

import copy

import pytest

from app import cost, inventory, ownership


def _resource(resource_id, provider='AWS', rtype='Virtual machine', region='ap-south-1',
              state='running', source='demo', tags=None):
    return {
        'id': resource_id,
        'name': resource_id,
        'provider': provider,
        'type': rtype,
        'region': region,
        'state': state,
        'tenant': 'should-be-ignored',
        'tags': tags or {},
        'extra': {},
        'source': source,
    }


@pytest.fixture(autouse=True)
def clean_state():
    ownership.reset()
    cost.clear()
    yield
    ownership.reset()
    cost.clear()


# ---------------------------------------------------------------------------
# Owner extraction
# ---------------------------------------------------------------------------

def test_owner_tag_lookup_is_case_insensitive_with_precedence():
    assert ownership._owner_of({'tags': {'OWNER': ' alice '}}) == 'alice'
    assert ownership._owner_of({'tags': {'Team': ' blue ', 'OWNER': '  '}}) == 'blue'
    assert ownership._owner_of({'tags': {'COST-CENTER': ' cc-7 ', 'ENVIRONMENT': 'prod'}}) == 'cc-7'
    assert ownership._owner_of({'tags': {'environment': ' prod '}}) == 'prod'

    # Tuple order wins regardless of tag insertion order.
    tags = {'environment': 'prod', 'cost_center': 'cc', 'team': 'blue', 'owner': 'alice'}
    assert ownership._owner_of({'tags': tags}) == 'alice'


def test_missing_or_blank_owner_is_unassigned():
    assert ownership._owner_of({}) == 'unassigned'
    assert ownership._owner_of({'tags': None}) == 'unassigned'
    assert ownership._owner_of({'tags': {'owner': '   '}}) == 'unassigned'
    assert ownership._owner_of({'tags': {'Owner': '  ', 'team': '', 'cost_center': '  '}}) == 'unassigned'


# ---------------------------------------------------------------------------
# Ownership maps
# ---------------------------------------------------------------------------

def test_ownership_map_groups_resources_and_builds_summary(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        _resource('r1', tags={'Owner': 'alice', 'Environment': 'prod'}),
        _resource('r2', tags={'owner': 'alice', 'environment': 'dev'}),
        _resource('r3', provider='Azure', region='centralindia', state='stopped',
                  tags={'TEAM': 'bob'}),
        _resource('r4', provider='GCP', rtype='Database', state='available'),
    ])

    result = ownership.ownership_map('tenant-a')

    assert list(result['owners']) == ['alice', 'bob', 'unassigned']
    assert result['owners']['alice'] == {
        'resources': [
            {'id': 'r1', 'name': 'r1', 'provider': 'AWS', 'type': 'Virtual machine',
             'region': 'ap-south-1', 'state': 'running'},
            {'id': 'r2', 'name': 'r2', 'provider': 'AWS', 'type': 'Virtual machine',
             'region': 'ap-south-1', 'state': 'running'},
        ],
        'count': 2,
        'providers': ['AWS'],
        'environments': ['dev', 'prod'],
    }
    assert result['owners']['bob']['providers'] == ['Azure']
    assert result['owners']['unassigned']['count'] == 1
    assert result['summary'] == {
        'total_resources': 4, 'assigned': 3, 'unassigned': 1, 'owner_count': 3,
    }
    assert result['tenant'] == 'tenant-a'
    assert result['read_only'] is True


def test_unassigned_resources_with_blank_owner_tags(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        _resource('r1', tags={'Owner': '  ', 'Team': ''}),
        _resource('r2'),
    ])

    result = ownership.ownership_map('tenant-a')

    assert result['owners']['unassigned']['count'] == 2
    assert result['summary'] == {
        'total_resources': 2, 'assigned': 0, 'unassigned': 2, 'owner_count': 1,
    }


def test_empty_inventory_returns_zero_summary(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [])

    assert ownership.ownership_map('tenant-a') == {
        'tenant': 'tenant-a',
        'owners': {},
        'summary': {
            'total_resources': 0, 'assigned': 0, 'unassigned': 0, 'owner_count': 0,
        },
        'read_only': True,
    }


def test_ownership_and_views_are_tenant_scoped(monkeypatch):
    by_tenant = {
        'a': [_resource('a1', tags={'owner': 'alice'})],
        'b': [_resource('b1', provider='Azure', tags={'owner': 'bob'})],
    }
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: by_tenant.get(tenant, []))

    assert list(ownership.ownership_map('a')['owners']) == ['alice']
    assert list(ownership.ownership_map('b')['owners']) == ['bob']

    ownership.save_view('a', 'v', {'provider': 'AWS'})
    ownership.save_view('b', 'v', {'provider': 'Azure'})

    assert ownership.list_views('a')[0]['filters'] == {'provider': 'AWS'}
    assert ownership.list_views('b')[0]['filters'] == {'provider': 'Azure'}
    assert ownership.run_view('a', 'v')['count'] == 1
    assert ownership.run_view('b', 'v')['count'] == 1


def test_explicit_resources_argument_is_used_without_touching_inventory(monkeypatch):
    def unexpected(tenant):
        raise AssertionError('inventory.resource_dicts should not be called')

    monkeypatch.setattr(inventory, 'resource_dicts', unexpected)
    result = ownership.ownership_map('tenant-a', [_resource('r1', tags={'owner': 'solo'})])

    assert result['summary']['total_resources'] == 1
    assert list(result['owners']) == ['solo']


# ---------------------------------------------------------------------------
# Cost correlation
# ---------------------------------------------------------------------------

def test_cost_by_owner_maps_rows_with_actual_and_estimated_fallback(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        _resource('r1', tags={'owner': 'alice'}),
        _resource('r2', tags={'owner': 'alice'}),
        _resource('r3', tags={'owner': 'bob'}),
        _resource('r4'),
    ])
    rows = [
        {'tenant': 'tenant-a', 'resource_id': 'r1', 'actual': 10.0},
        {'resource_id': 'r1', 'actual_usd': '5.50'},
        {'resource_id': 'r2', 'actual': 0, 'estimated': 4.0},
        {'resource_id': 'r3', 'estimated_usd': 2.25},
        {'resource_id': 'r4', 'actual': 1.0},
        {'resource_id': 'ghost', 'actual': 3.0},
        {'resource_id': 'ghost-2', 'actual_usd': 0, 'estimated': 0},
    ]
    calls = []

    def fake_costs_for(tenant):
        calls.append(tenant)
        return rows

    def no_demo(*args, **kwargs):
        raise AssertionError('demo_costs must never be used')

    monkeypatch.setattr(cost, 'costs_for', fake_costs_for)
    monkeypatch.setattr(cost, 'demo_costs', no_demo)

    result = ownership.cost_by_owner('tenant-a')

    assert calls == ['tenant-a']
    assert result == {
        'tenant': 'tenant-a',
        'owners': {
            'alice': {'monthly_usd': 19.5, 'resources': 2},
            'bob': {'monthly_usd': 2.25, 'resources': 1},
            'unassigned': {'monthly_usd': 1.0, 'resources': 1},
        },
        'unallocated_usd': 3.0,
        'read_only': True,
    }


def test_cost_by_owner_accepts_cost_records(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        _resource('r1', tags={'owner': 'alice'}),
    ])
    monkeypatch.setattr(cost, 'costs_for', lambda tenant: [
        cost.CostRecord(resource_id='r1', effective_cost=7.5),
    ])

    result = ownership.cost_by_owner('tenant-a')

    assert result['owners'] == {'alice': {'monthly_usd': 7.5, 'resources': 1}}


def test_empty_cost_store_has_no_side_effects(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        _resource('r1', tags={'owner': 'alice'}),
    ])
    monkeypatch.setattr(cost, 'costs_for', lambda tenant: [])
    assert cost._store == {}

    result = ownership.cost_by_owner('tenant-a')

    assert result == {
        'tenant': 'tenant-a', 'owners': {}, 'unallocated_usd': 0.0, 'read_only': True,
    }
    assert cost._store == {}


# ---------------------------------------------------------------------------
# Saved views
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('tenant,name,filters', [
    ('', 'v', {'provider': 'AWS'}),
    ('tenant-a', '', {'provider': 'AWS'}),
    ('tenant-a', None, {'provider': 'AWS'}),
    ('tenant-a', 'v', None),
    ('tenant-a', 'v', ['provider']),
])
def test_save_view_rejects_invalid_basics(tenant, name, filters):
    with pytest.raises(ownership.OwnershipError):
        ownership.save_view(tenant, name, filters)


@pytest.mark.parametrize('filters', [
    {'unknown': 'AWS'},
    {'provider': 'AWS', 'Owner': 'alice'},
    {'provider': ''},
    {'provider': 42},
    {'owner': None},
])
def test_save_view_rejects_unknown_keys_and_non_string_values(filters):
    with pytest.raises(ownership.OwnershipError):
        ownership.save_view('tenant-a', 'v', filters)


def test_save_list_get_run_and_delete_view(monkeypatch):
    resources = [
        _resource('r1', tags={'owner': 'alice'}),
        _resource('r2', provider='Azure', region='centralindia', state='stopped',
                  tags={'owner': 'bob'}),
        _resource('r3', tags={'owner': 'alice'}),
    ]
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: resources)
    snapshot = copy.deepcopy(resources)

    saved = ownership.save_view('tenant-a', 'aws', {'provider': 'AWS'}, 'AWS fleet')
    assert saved['tenant'] == 'tenant-a'
    assert saved['name'] == 'aws'
    assert saved['description'] == 'AWS fleet'
    assert saved['filters'] == {'provider': 'AWS'}
    assert isinstance(saved['created_at'], float)
    assert ownership.list_views('tenant-a') == [saved]

    view = ownership.get_view('tenant-a', 'aws')
    assert isinstance(view, ownership.View)
    assert view.filters == {'provider': 'AWS'}

    # Returned copies cannot mutate the store.
    saved['filters']['provider'] = 'GCP'
    assert ownership.get_view('tenant-a', 'aws').filters == {'provider': 'AWS'}

    result = ownership.run_view('tenant-a', 'aws')
    assert result['view'] == ownership.list_views('tenant-a')[0]
    assert [item['id'] for item in result['resources']] == ['r1', 'r3']
    assert result['count'] == 2
    assert result['read_only'] is True
    assert result['tenant'] == 'tenant-a'
    assert resources == snapshot  # running a view never mutates inventory

    assert ownership.delete_view('tenant-a', 'aws') is True
    assert ownership.get_view('tenant-a', 'aws') is None
    assert ownership.list_views('tenant-a') == []
    assert ownership.delete_view('tenant-a', 'aws') is False


def test_run_view_filters_are_case_insensitive_and_exact(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        _resource('r1', tags={'owner': 'alice'}),
        _resource('r2', provider='AWS', region='AP-SOUTH-1', tags={'owner': 'alice'}),
        _resource('r3', provider='Azure'),
    ])

    ownership.save_view('t', 'region', {'region': 'ap-south-1', 'provider': 'aws'})
    assert [item['id'] for item in ownership.run_view('t', 'region')['resources']] == ['r1', 'r2']

    ownership.save_view('t', 'partial', {'provider': 'AW'})
    assert ownership.run_view('t', 'partial')['count'] == 0


def test_run_view_owner_filter(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        _resource('r1', tags={'Owner': 'alice', 'Environment': 'prod'}),
        _resource('r2', tags={'team': 'bob'}),
        _resource('r3', tags={'OWNER': '  '}),
    ])

    ownership.save_view('t', 'mine', {'owner': 'ALICE'})
    result = ownership.run_view('t', 'mine')
    assert [item['id'] for item in result['resources']] == ['r1']

    ownership.save_view('t', 'none', {'owner': 'unassigned'})
    assert [item['id'] for item in ownership.run_view('t', 'none')['resources']] == ['r3']


def test_save_view_overwrites_same_name():
    first = ownership.save_view('t', 'v', {'provider': 'AWS'})
    second = ownership.save_view('t', 'v', {'region': 'centralindia'}, 'replaced')

    assert len(ownership.list_views('t')) == 1
    assert ownership.get_view('t', 'v').filters == {'region': 'centralindia'}
    assert second['description'] == 'replaced'
    assert first['filters'] == {'provider': 'AWS'}


def test_run_view_missing_view_raises():
    with pytest.raises(ownership.OwnershipError):
        ownership.run_view('t', 'does-not-exist')


def test_reset_clears_all_tenants():
    ownership.save_view('a', 'v', {'provider': 'AWS'})
    ownership.save_view('b', 'v', {'provider': 'Azure'})
    assert len(ownership.list_views('a')) == 1
    assert len(ownership.list_views('b')) == 1

    ownership.reset()

    assert ownership.list_views('a') == []
    assert ownership.list_views('b') == []
    assert ownership.get_view('a', 'v') is None
    assert ownership.view_store == {}
