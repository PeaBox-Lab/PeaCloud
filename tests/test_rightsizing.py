"""Tests for deterministic, offline rightsizing recommendations."""

import json

import pytest

from app.rightsizing import (
    RATE_CARD,
    Recommendation,
    clear,
    evaluate,
    recommendation_store,
    summarize,
)

TENANT = 'acme'


@pytest.fixture(autouse=True)
def isolated_store():
    """Keep the module-level store clean around every test."""

    clear()
    yield
    clear()


def make_resource(**overrides):
    """Build a normalized resource with sensible defaults."""

    resource = {
        'id': 'vm-1',
        'name': 'vm-1',
        'provider': 'aws',
        'type': 'Virtual machine',
        'region': 'ap-south-1',
        'state': 'running',
        'tenant': TENANT,
        'tags': {'owner': 'team-a'},
        'extra': {},
        'source': 'test',
    }
    resource.update(overrides)
    return resource


def rules_for(resource, tenant=TENANT):
    return {item.rule for item in evaluate([resource], tenant)}


def only(resource):
    recommendations = evaluate([resource], TENANT)
    assert len(recommendations) == 1
    return recommendations[0]


# ---------------------------------------------------------------------------
# Basics
# ---------------------------------------------------------------------------

def test_rate_card_covers_normalized_types():
    assert RATE_CARD['virtual machine'] == 100.0
    assert RATE_CARD['vm'] == 100.0
    assert RATE_CARD['database'] == 80.0
    assert RATE_CARD['db'] == 80.0
    assert RATE_CARD['object storage'] == 10.0
    assert RATE_CARD['storage'] == 10.0
    assert RATE_CARD['pod'] == 12.0
    assert RATE_CARD['namespace'] == 0.0
    assert RATE_CARD['default'] == 5.0


def test_recommendation_to_dict_is_json_friendly_and_copied():
    recommendation = Recommendation(
        id='acme:idle_vm:vm-1', tenant='acme', resource_id='vm-1',
        resource_name='web', provider='aws', rule='idle_vm', severity='high',
        current_monthly_usd=100.0, projected_monthly_usd=0.0,
        savings_usd=100.0, message='stop this VM',
        proposed_action={'action': 'stop', 'requires_approval': True},
        evidence={'tags': {'owner': 'alice'}}, created_at=123.5,
    )
    data = recommendation.to_dict()
    assert set(data) == {
        'id', 'tenant', 'resource_id', 'resource_name', 'provider', 'rule',
        'severity', 'current_monthly_usd', 'projected_monthly_usd',
        'savings_usd', 'message', 'proposed_action', 'evidence', 'created_at',
    }
    assert data['created_at'] == 123.5
    json.dumps(data)

    data['evidence']['tags']['owner'] = 'bob'
    data['proposed_action']['action'] = 'changed'
    assert recommendation.evidence['tags']['owner'] == 'alice'
    assert recommendation.proposed_action['action'] == 'stop'


# ---------------------------------------------------------------------------
# Rule 1: idle_vm
# ---------------------------------------------------------------------------

def test_idle_vm_from_numeric_cpu_string():
    resource = make_resource(extra={'metrics': {'cpu_avg_pct': '4.5', 'requests_24h': 10}})
    recommendation = only(resource)
    assert recommendation.id == 'acme:idle_vm:vm-1'
    assert recommendation.rule == 'idle_vm'
    assert recommendation.severity == 'high'
    assert recommendation.current_monthly_usd == 100.0
    assert recommendation.projected_monthly_usd == 0.0
    assert recommendation.savings_usd == 100.0
    assert recommendation.proposed_action == {'action': 'stop', 'requires_approval': True}
    assert recommendation.resource_name == 'vm-1'
    assert recommendation.provider == 'aws'
    assert recommendation.evidence['cpu_avg_pct'] == 4.5
    assert recommendation.evidence['state'] == 'running'
    assert recommendation.message


def test_idle_vm_from_zero_requests_string():
    resource = make_resource(extra={'metrics': {'cpu_avg_pct': '42', 'requests_24h': '0'}})
    recommendation = only(resource)
    assert recommendation.rule == 'idle_vm'
    assert recommendation.evidence['reason'] == 'requests_24h == 0'


@pytest.mark.parametrize('overrides', [
    {'state': 'stopped', 'extra': {'metrics': {'cpu_avg_pct': 1}}},
    {'extra': {'metrics': {'cpu_avg_pct': '5'}}},
    {'extra': {'metrics': {'cpu_avg_pct': 'oops', 'requests_24h': '3'}}},
    {'extra': {}},
    {'type': 'Database', 'extra': {'metrics': {'cpu_avg_pct': 1}}},
])
def test_idle_vm_negative(overrides):
    assert 'idle_vm' not in rules_for(make_resource(**overrides))


# ---------------------------------------------------------------------------
# Rule 2: oversized_vm
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('cpu', [5, '12.5', 20])
def test_oversized_vm_inclusive_range(cpu):
    resource = make_resource(
        extra={'metrics': {'cpu_avg_pct': cpu, 'requests_24h': 100}}
    )
    recommendation = only(resource)
    assert recommendation.rule == 'oversized_vm'
    assert recommendation.severity == 'medium'
    assert recommendation.current_monthly_usd == 100.0
    assert recommendation.projected_monthly_usd == 50.0
    assert recommendation.savings_usd == 50.0
    assert recommendation.proposed_action['action'] == 'downsize'


@pytest.mark.parametrize('cpu', ['4.9', '20.1', 'bad'])
def test_oversized_vm_negative(cpu):
    resource = make_resource(extra={'metrics': {'cpu_avg_pct': cpu}})
    assert 'oversized_vm' not in rules_for(resource)


def test_oversized_vm_requires_vm_type():
    resource = make_resource(
        type='Pod', extra={'metrics': {'cpu_avg_pct': 12, 'requests_24h': 100}}
    )
    assert 'oversized_vm' not in rules_for(resource)


# ---------------------------------------------------------------------------
# Rule 3: unattached_disk
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('resource', [
    make_resource(id='disk-1', name='disk-1', type='Disk', state='available'),
    make_resource(
        id='obj-1', name='obj-1', type='Object storage', state='available',
        extra={'attached': False},
    ),
])
def test_unattached_disk_positive(resource):
    recommendations = evaluate([resource], TENANT)
    recommendation = next(item for item in recommendations if item.rule == 'unattached_disk')
    assert recommendation.severity == 'medium'
    assert recommendation.current_monthly_usd == 10.0
    assert recommendation.projected_monthly_usd == 0.0
    assert recommendation.savings_usd == 10.0
    assert recommendation.proposed_action['action'] == 'review_or_delete'


@pytest.mark.parametrize('resource', [
    make_resource(id='disk-1', type='Disk', state='in-use'),
    make_resource(
        id='obj-1', type='Object storage', state='available',
        extra={'attached': True},
    ),
    make_resource(id='vm-2', type='Virtual machine', state='available'),
])
def test_unattached_disk_negative(resource):
    assert 'unattached_disk' not in rules_for(resource)


# ---------------------------------------------------------------------------
# Rule 4: idle_pod
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('metrics', [
    {'requests_24h': 0, 'cpu_avg_pct': 20},
    {'cpu_avg_pct': '2.5', 'requests_24h': 50},
])
def test_idle_pod_positive(metrics):
    resource = make_resource(id='pod-1', name='pod-1', type='Pod', extra={'metrics': metrics})
    recommendation = only(resource)
    assert recommendation.rule == 'idle_pod'
    assert recommendation.severity == 'low'
    assert recommendation.current_monthly_usd == 12.0
    assert recommendation.projected_monthly_usd == 2.4
    assert recommendation.savings_usd == 9.6
    assert recommendation.proposed_action['action'] == 'scale_to_zero'


@pytest.mark.parametrize('metrics', [
    {'cpu_avg_pct': 3, 'requests_24h': 5},
    {'cpu_avg_pct': 10, 'requests_24h': 2},
    {'cpu_avg_pct': 'bad', 'requests_24h': 'bad'},
])
def test_idle_pod_negative(metrics):
    resource = make_resource(id='pod-1', type='Pod', extra={'metrics': metrics})
    assert 'idle_pod' not in rules_for(resource)


def test_idle_pod_requires_pod_type():
    resource = make_resource(extra={'metrics': {'cpu_avg_pct': 1}})
    assert 'idle_pod' not in rules_for(resource)


# ---------------------------------------------------------------------------
# Rule 5: stale_object_storage
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('days', ['120', 91])
def test_stale_object_storage_positive(days):
    resource = make_resource(
        id='obj-1', name='obj-1', type='Object storage',
        extra={'last_used_days': days},
    )
    recommendation = only(resource)
    assert recommendation.rule == 'stale_object_storage'
    assert recommendation.severity == 'low'
    assert recommendation.current_monthly_usd == 10.0
    assert recommendation.projected_monthly_usd == 6.0
    assert recommendation.savings_usd == 4.0
    assert recommendation.proposed_action['action'] == 'lifecycle_policy'
    assert recommendation.evidence['last_used_days'] == float(days)


@pytest.mark.parametrize('resource', [
    make_resource(id='obj-1', type='Object storage', extra={'last_used_days': 90}),
    make_resource(id='obj-1', type='Object storage', extra={'last_used_days': 'bad'}),
    make_resource(id='obj-1', type='Object storage', extra={}),
    make_resource(id='db-1', type='Database', extra={'last_used_days': 120}),
])
def test_stale_object_storage_negative(resource):
    assert 'stale_object_storage' not in rules_for(resource)


# ---------------------------------------------------------------------------
# Scan behaviour
# ---------------------------------------------------------------------------

def test_tenant_filtering_and_store_scope():
    resources = [
        make_resource(id='vm-acme', extra={'metrics': {'cpu_avg_pct': 1}}),
        make_resource(id='vm-other', tenant='other', extra={'metrics': {'cpu_avg_pct': 1}}),
    ]
    recommendations = evaluate(resources, TENANT)
    assert {item.resource_id for item in recommendations} == {'vm-acme'}
    assert all(item.tenant == TENANT for item in recommendations)
    assert stored_ids(TENANT) == {'acme:idle_vm:vm-acme'}
    assert recommendation_store.for_tenant('other') == []


def stored_ids(tenant):
    return {item['id'] for item in recommendation_store.for_tenant(tenant)}


def test_deterministic_ids_and_snapshot_replacement():
    resource = make_resource(extra={'metrics': {'cpu_avg_pct': 1}})
    first = evaluate([resource], TENANT)
    second = evaluate([resource], TENANT)
    assert [item.id for item in first] == [item.id for item in second]
    assert first[0].id == 'acme:idle_vm:vm-1'
    assert len(recommendation_store.for_tenant(TENANT)) == 1

    evaluate([make_resource(id='vm-2', extra={'metrics': {'cpu_avg_pct': 2}})], TENANT)
    assert stored_ids(TENANT) == {'acme:idle_vm:vm-2'}


def test_sorted_by_savings_then_rule_then_resource_id():
    resources = [
        make_resource(id='vm-a', name='vm-a', extra={
            'metrics': {'cpu_avg_pct': 10, 'requests_24h': 0}}),
        make_resource(id='vm-b', name='vm-b', extra={
            'metrics': {'cpu_avg_pct': 12, 'requests_24h': 100}}),
        make_resource(id='vm-c', name='vm-c', extra={
            'metrics': {'cpu_avg_pct': 2, 'requests_24h': 100}}),
        make_resource(id='pod-a', name='pod-a', type='Pod', extra={
            'metrics': {'cpu_avg_pct': 2, 'requests_24h': 10}}),
        make_resource(id='obj-a', name='obj-a', type='Object storage',
                      extra={'last_used_days': 120}),
    ]
    assert [
        (item.rule, item.resource_id) for item in evaluate(resources, TENANT)
    ] == [
        ('idle_vm', 'vm-a'),
        ('idle_vm', 'vm-c'),
        ('oversized_vm', 'vm-a'),
        ('oversized_vm', 'vm-b'),
        ('idle_pod', 'pod-a'),
        ('stale_object_storage', 'obj-a'),
    ]


def test_non_dict_resources_are_ignored():
    recommendations = evaluate(['not-a-resource', make_resource()], TENANT)
    assert recommendations == []


def test_no_recommendations_for_unrated_or_unknown_types():
    resources = [
        make_resource(id='widget-1', type='Unknown widget', extra={
            'metrics': {'cpu_avg_pct': 1, 'requests_24h': 0}}),
        make_resource(id='ns-1', type='Namespace', state='available', extra={
            'attached': False, 'last_used_days': 200,
            'metrics': {'cpu_avg_pct': 1, 'requests_24h': 0}}),
        make_resource(id='mystery', type='', extra={'metrics': {'cpu_avg_pct': 1}}),
    ]
    assert evaluate(resources, TENANT) == []
    assert recommendation_store.for_tenant(TENANT) == []


def test_evaluation_never_mutates_resources():
    resources = [
        make_resource(extra={'metrics': {'cpu_avg_pct': 1}}),
        make_resource(id='obj-1', type='Object storage',
                      extra={'last_used_days': 120}),
    ]
    before = json.dumps(resources, sort_keys=True)
    evaluate(resources, TENANT)
    assert json.dumps(resources, sort_keys=True) == before


# ---------------------------------------------------------------------------
# summarize
# ---------------------------------------------------------------------------

def test_summarize_aggregates_by_rule_and_severity():
    resources = [
        make_resource(id='vm-1', extra={'metrics': {'cpu_avg_pct': 1}}),
        make_resource(id='vm-2', extra={'metrics': {'cpu_avg_pct': 12}}),
        make_resource(id='obj-1', type='Object storage',
                      extra={'last_used_days': 120}),
    ]
    summary = summarize(evaluate(resources, TENANT))
    assert summary == {
        'total_savings_usd': 154.0,
        'count': 3,
        'by_rule': {'idle_vm': 1, 'oversized_vm': 1, 'stale_object_storage': 1},
        'by_severity': {'high': 1, 'medium': 1, 'low': 1},
    }


def test_summarize_empty():
    assert summarize([]) == {
        'total_savings_usd': 0.0,
        'count': 0,
        'by_rule': {},
        'by_severity': {},
    }


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def make_recommendation(tenant, index, **overrides):
    recommendation = Recommendation(
        id=f'{tenant}:cap:r{index}',
        tenant=tenant,
        resource_id=f'r{index}',
        resource_name=f'r{index}',
        provider='aws',
        rule='cap',
        severity='low',
        current_monthly_usd=10.0,
        projected_monthly_usd=0.0,
        savings_usd=10.0,
        message='capacity test',
        proposed_action={},
        evidence={},
        created_at=float(index),
    )
    for key, value in overrides.items():
        setattr(recommendation, key, value)
    return recommendation


def test_store_caps_per_tenant_and_drops_oldest():
    recommendation_store.add_many(
        TENANT, (make_recommendation(TENANT, index) for index in range(5002))
    )
    stored = recommendation_store.for_tenant(TENANT)
    assert len(stored) == 5000
    assert stored[0]['id'] == 'acme:cap:r2'
    assert stored[-1]['id'] == 'acme:cap:r5001'


def test_store_upserts_by_id():
    first = make_recommendation(TENANT, 1)
    second = make_recommendation(TENANT, 2)
    recommendation_store.add_many(TENANT, [first, second])
    refreshed = make_recommendation(TENANT, 1, savings_usd=99.0)
    recommendation_store.add_many(TENANT, [refreshed])

    stored = recommendation_store.for_tenant(TENANT)
    assert len(stored) == 2  # no duplicate for the refreshed id
    assert [item['id'] for item in stored] == ['acme:cap:r2', 'acme:cap:r1']
    assert stored[-1]['savings_usd'] == 99.0


def test_store_clear_scoped_or_all():
    recommendation_store.add_many(TENANT, [make_recommendation(TENANT, 1)])
    recommendation_store.add_many('other', [make_recommendation('other', 2)])

    clear(TENANT)
    assert recommendation_store.for_tenant(TENANT) == []
    assert len(recommendation_store.for_tenant('other')) == 1

    clear()
    assert recommendation_store.for_tenant('other') == []


def test_store_rejects_non_recommendations():
    with pytest.raises(TypeError):
        recommendation_store.add_many(TENANT, [{'id': 'not-a-recommendation'}])
