"""Tests for FOCUS billing normalization, allocation and anomaly detection."""

import json

import pytest

import app.cost as cost
from app.cost import CostError, CostRecord, normalize_focus_row


@pytest.fixture(autouse=True)
def clean_costs(monkeypatch):
    cost.clear()
    monkeypatch.delenv(cost.COST_FILE_ENV, raising=False)
    yield
    cost.clear()


def _row(**overrides):
    row = {
        'date': '2026-01-01',
        'tenant': 'alpha',
        'provider': 'AWS',
        'service': 'Compute',
        'resource_id': 'vm-1',
        'resource_name': 'api',
        'team': 'payments',
        'environment': 'prod',
        'tags': {'owner': 'alice'},
        'currency': 'USD',
        'billed_cost': 100.0,
        'effective_cost': 90.0,
        'usage_quantity': 2.0,
        'usage_unit': 'hour',
        'category': 'compute',
        'source': 'focus',
    }
    row.update(overrides)
    return row


def _record(**overrides):
    return normalize_focus_row(_row(**overrides))


def test_normalize_focus_aliases_and_to_dict():
    record = normalize_focus_row({
        'BillingDate': '2026-02-03',
        'Tenant': 'alpha',
        'Provider': 'AWS',
        'ServiceName': 'Virtual machine',
        'ResourceId': 'vm-1',
        'ResourceName': 'api',
        'Team': 'payments',
        'Environment': 'prod',
        'Tags': {'owner': 'alice'},
        'Currency': 'USD',
        'BilledCost': '12.5',
        'EffectiveCost': 10.0,
        'UsageQuantity': '3',
        'UsageUnit': 'hour',
        'Category': 'compute',
        'Source': 'focus-export',
    })

    assert isinstance(record, CostRecord)
    assert record.date == '2026-02-03'
    assert record.tenant == 'alpha'
    assert record.provider == 'AWS'
    assert record.service == 'Virtual machine'
    assert record.resource_id == 'vm-1'
    assert record.resource_name == 'api'
    assert record.team == 'payments'
    assert record.environment == 'prod'
    assert record.tags == {'owner': 'alice'}
    assert record.currency == 'USD'
    assert record.billed_cost == 12.5
    assert record.effective_cost == 10.0
    assert record.usage_quantity == 3.0
    assert record.usage_unit == 'hour'
    assert record.category == 'compute'
    assert record.source == 'focus-export'

    data = record.to_dict()
    data['tags']['owner'] = 'bob'
    assert record.tags == {'owner': 'alice'}
    assert data['effective_cost'] == 10.0


def test_normalize_lowercase_aliases_and_defaults():
    record = normalize_focus_row({
        'UsageDate': '2026-03-01',
        'Service': 'Storage',
        'Cost': '1,250.50',
        'ResourceName': 'bucket',
    })

    assert record.date == '2026-03-01'
    assert record.service == 'Storage'
    assert record.billed_cost == 1250.5
    assert record.effective_cost == 1250.5  # defaults to billed
    assert record.tenant == 'unknown'
    assert record.resource_id == 'bucket'  # defaults to name
    assert record.currency == 'USD'
    assert record.usage_quantity == 0.0
    assert record.usage_unit == 'unit'
    assert record.category == 'compute'
    assert record.source == 'focus'

    nameless = normalize_focus_row({})
    assert nameless.resource_id == 'unknown'
    assert nameless.date == ''

    explicit = normalize_focus_row({
        'billed_cost': '2.5', 'effective_cost': '1.25', 'usage_quantity': '4',
    })
    assert (explicit.billed_cost, explicit.effective_cost, explicit.usage_quantity) == (
        2.5, 1.25, 4.0,
    )


@pytest.mark.parametrize('tags', [
    {'team': 'payments', 'owner': 'alice'},
    '{"team":"payments","owner":"alice"}',
    'team=payments, owner=alice',
])
def test_normalize_tags_from_mapping_json_and_csv(tags):
    assert normalize_focus_row({'Tags': tags}).tags == {
        'team': 'payments', 'owner': 'alice',
    }


@pytest.mark.parametrize('field,bad_value', [
    ('billed_cost', 'not-a-number'),
    ('effective_cost', 'nope'),
    ('usage_quantity', 'many'),
])
def test_invalid_numeric_values_raise_cost_error(field, bad_value):
    row = {field: bad_value}
    if field != 'billed_cost':
        row['BilledCost'] = '1.0'
    with pytest.raises(CostError) as exc:
        normalize_focus_row(row)
    assert field in str(exc.value)


def test_tenant_isolation_and_clear():
    cost.record_costs([
        _record(tenant='alpha', resource_id='a1'),
        _record(tenant='beta', resource_id='b1'),
        _row(tenant='alpha', resource_id='a2'),
    ])
    assert [r.resource_id for r in cost.costs_for('alpha')] == ['a1', 'a2']
    assert [r.resource_id for r in cost.costs_for('beta')] == ['b1']
    assert cost.costs_for('missing') == []

    cost.clear('alpha')
    assert cost.costs_for('alpha') == []
    assert [r.resource_id for r in cost.costs_for('beta')] == ['b1']

    cost.clear()
    assert cost.costs_for('beta') == []


def test_load_json_array_stores_by_tenant(tmp_path):
    path = tmp_path / 'billing.json'
    path.write_text(json.dumps([
        _row(tenant='alpha', resource_id='a1', effective_cost=10.0),
        _row(tenant='beta', resource_id='b1', effective_cost=20.0),
    ]), encoding='utf-8')

    loaded = cost.load_costs(str(path))

    assert len(loaded) == 2
    assert all(isinstance(record, CostRecord) for record in loaded)
    assert [r.effective_cost for r in cost.costs_for('alpha')] == [10.0]
    assert [r.effective_cost for r in cost.costs_for('beta')] == [20.0]


def test_load_jsonl_file(tmp_path):
    path = tmp_path / 'billing.jsonl'
    path.write_text('\n'.join([
        json.dumps(_row(tenant='alpha', resource_id='a1')),
        '',
        json.dumps(_row(tenant='alpha', resource_id='a2')),
    ]), encoding='utf-8')

    loaded = cost.load_costs(str(path))

    assert [r.resource_id for r in loaded] == ['a1', 'a2']
    assert [r.resource_id for r in cost.costs_for('alpha')] == ['a1', 'a2']


def test_load_missing_invalid_and_env_default(tmp_path, monkeypatch):
    with pytest.raises(CostError):
        cost.load_costs(str(tmp_path / 'absent.json'))

    bad = tmp_path / 'bad.json'
    bad.write_text('{definitely not json', encoding='utf-8')
    with pytest.raises(CostError):
        cost.load_costs(str(bad))

    good = tmp_path / 'good.json'
    good.write_text(json.dumps([_row(tenant='alpha')]), encoding='utf-8')
    monkeypatch.setenv(cost.COST_FILE_ENV, str(good))
    assert [r.resource_id for r in cost.load_costs()] == ['vm-1']

    monkeypatch.delenv(cost.COST_FILE_ENV)
    with pytest.raises(CostError):
        cost.load_costs()


def test_demo_costs_are_deterministic_and_shape_is_stable():
    resources = [
        {'id': 'vm-1', 'name': 'api', 'provider': 'AWS', 'type': 'Virtual machine',
         'tags': {'team': 'payments', 'environment': 'prod'}},
        {'id': 'db-1', 'name': 'customer-db', 'provider': 'GCP', 'type': 'Database',
         'tags': {'owner': 'bob', 'env': 'stage'}},
        {'id': 'pod-1', 'name': 'worker', 'provider': 'k8s', 'type': 'pod', 'tags': {}},
        {'id': 'misc-1', 'name': 'misc', 'type': 'mystery', 'tags': {}},
    ]

    records = cost.demo_costs('demo', resources)

    assert records == cost.demo_costs('demo', resources)
    assert len(records) == 28
    assert [r.date for r in records[:7]] == [
        '2026-01-01', '2026-01-02', '2026-01-03', '2026-01-04',
        '2026-01-05', '2026-01-06', '2026-01-07',
    ]
    assert all(r.tenant == 'demo' and r.source == 'demo' for r in records)
    assert all(r.billed_cost == r.effective_cost for r in records)
    assert all(r.usage_quantity == 1.0 and r.usage_unit == 'day' for r in records)
    assert records[0].team == 'payments' and records[0].environment == 'prod'
    assert records[7].tags == {'owner': 'bob', 'env': 'stage'}
    assert records[7].environment == 'stage'
    assert records[7].team == 'unknown'
    assert records[14].category == 'compute' and records[14].service == 'pod'
    assert records[21].resource_name == 'misc'

    vm_daily = [r.effective_cost for r in records[:7]]
    assert len(set(vm_daily)) > 1  # variation across dates
    assert all(100.0 / 30 * 0.9 <= value <= 100.0 / 30 * 1.1 for value in vm_daily)
    db_daily = [r.effective_cost for r in records[7:14]]
    assert all(80.0 / 30 * 0.9 <= value <= 80.0 / 30 * 1.1 for value in db_daily)
    pod_daily = [r.effective_cost for r in records[14:21]]
    assert all(12.0 / 30 * 0.9 <= value <= 12.0 / 30 * 1.1 for value in pod_daily)
    other_daily = [r.effective_cost for r in records[21:]]
    assert all(5.0 / 30 * 0.9 <= value <= 5.0 / 30 * 1.1 for value in other_daily)

    assert cost.costs_for('demo') == []  # demo rows are not stored automatically


def test_summary_totals_breakdown_top_resources_and_unit_costs():
    cost.record_costs([
        _record(date='2026-01-01', resource_id='vm-1', billed_cost=100.0,
                effective_cost=80.0, usage_quantity=2.0),
        _record(date='2026-01-02', resource_id='vm-1', billed_cost=50.0,
                effective_cost=40.0, usage_quantity=1.0),
        _record(tenant='beta', resource_id='b1', effective_cost=999.0),
    ])

    summary = cost.summarize('alpha')

    assert summary['currency'] == 'USD'
    assert summary['period_days'] == 2
    assert summary['total_billed'] == 150.0
    assert summary['total_effective'] == 120.0
    assert summary['daily_average'] == 60.0
    assert summary['run_rate_monthly'] == 1800.0
    assert summary['breakdown'] == {
        'provider': {'AWS': 120.0},
        'service': {'Compute': 120.0},
        'resource_id': {'vm-1': 120.0},
        'team': {'payments': 120.0},
        'environment': {'prod': 120.0},
    }
    assert summary['top_resources'][0]['resource_id'] == 'vm-1'
    assert summary['top_resources'][0]['effective_cost'] == 120.0
    assert summary['unit_costs'] == [{
        'usage_unit': 'hour',
        'effective_cost': 120.0,
        'usage_quantity': 3.0,
        'cost_per_unit': 40.0,
    }]

    one_dim = cost.summarize('alpha', group_by='team')
    assert one_dim['breakdown'] == {'team': {'payments': 120.0}}


def test_summary_empty_tenant():
    summary = cost.summarize('nobody')

    assert summary['currency'] == 'USD'
    assert summary['period_days'] == 0
    assert summary['total_billed'] == 0.0
    assert summary['total_effective'] == 0.0
    assert summary['daily_average'] == 0.0
    assert summary['run_rate_monthly'] == 0.0
    assert all(values == {} for values in summary['breakdown'].values())
    assert summary['top_resources'] == []
    assert summary['unit_costs'] == []


def test_summary_from_demo_records_and_stored_demo():
    cost.record_costs(cost.demo_costs('demo', [
        {'id': 'vm-1', 'name': 'api', 'provider': 'AWS', 'type': 'Virtual machine',
         'tags': {'team': 'payments', 'environment': 'prod'}},
    ]))

    summary = cost.summarize('demo')

    assert summary['period_days'] == 7
    assert summary['breakdown']['team'] == {'payments': summary['total_effective']}
    assert summary['top_resources'][0]['resource_id'] == 'vm-1'
    assert summary['unit_costs'][0]['usage_unit'] == 'day'
    assert summary['run_rate_monthly'] == round(summary['total_effective'] / 7 * 30, 2)


def test_detect_anomalies_positive_negative_and_severity():
    cost.record_costs([
        _record(resource_id='vm-1', date='2026-01-01', effective_cost=100.0),
        _record(resource_id='vm-1', date='2026-01-02', effective_cost=100.0),
        _record(resource_id='vm-1', date='2026-01-03', effective_cost=150.0),
        _record(resource_id='vm-1', date='2026-01-04', effective_cost=50.0),
        _record(resource_id='db-1', date='2026-01-01', effective_cost=10.0),
        _record(resource_id='db-1', date='2026-01-02', effective_cost=30.0),
        _record(resource_id='stable', date='2026-01-01', effective_cost=100.0),
        _record(resource_id='stable', date='2026-01-02', effective_cost=110.0),
    ])

    anomalies = cost.detect_anomalies('alpha')

    assert [(a['date'], a['resource_id']) for a in anomalies] == [
        ('2026-01-02', 'db-1'),
        ('2026-01-03', 'vm-1'),
        ('2026-01-04', 'vm-1'),
    ]
    assert anomalies[0]['actual'] == 30.0
    assert anomalies[0]['expected'] == 10.0
    assert anomalies[0]['delta_pct'] == 200.0
    assert anomalies[0]['severity'] == 'high'
    assert anomalies[0]['tenant'] == 'alpha'
    assert anomalies[0]['id'] == 'anomaly-db-1-2026-01-02'
    assert 'db-1' in anomalies[0]['message']

    assert anomalies[1]['delta_pct'] == 50.0  # 150 vs mean(100, 100)
    assert anomalies[1]['severity'] == 'medium'
    assert anomalies[2]['delta_pct'] < 0  # drop below the earlier mean
    assert anomalies[2]['severity'] == 'medium'

    strict = cost.detect_anomalies('alpha', threshold_pct=60.0)
    assert [a['resource_id'] for a in strict] == ['db-1']
    assert cost.detect_anomalies('empty') == []


def test_detect_anomalies_guards_zero_expected():
    cost.record_costs([
        _record(resource_id='free', date='2026-01-01', effective_cost=0.0),
        _record(resource_id='free', date='2026-01-02', effective_cost=5.0),
    ])

    anomalies = cost.detect_anomalies('alpha')

    assert len(anomalies) == 1
    assert anomalies[0]['expected'] == 0.0
    assert anomalies[0]['delta_pct'] > 0
    assert anomalies[0]['severity'] == 'high'


def test_allocation_by_tenant_team_environment_owner_and_resource():
    cost.record_costs([
        _record(resource_id='vm-1', team='payments', environment='prod',
                tags={'owner': 'alice'}, effective_cost=60.0),
        _record(resource_id='vm-2', team='payments', environment='dev',
                tags={'owner': 'bob'}, effective_cost=40.0),
        _record(resource_id='db-1', team='data', environment='prod',
                tags={}, effective_cost=100.0),
    ])

    assert cost.allocation('alpha') == {
        'tenant': {'alpha': 200.0},
        'team': {'payments': 100.0, 'data': 100.0},
        'environment': {'prod': 160.0, 'dev': 40.0},
        'tag:owner': {'alice': 60.0, 'bob': 40.0, 'unknown': 100.0},
        'resource_id': {'vm-1': 60.0, 'vm-2': 40.0, 'db-1': 100.0},
    }
    assert cost.allocation('nobody') == {
        'tenant': {}, 'team': {}, 'environment': {}, 'tag:owner': {}, 'resource_id': {},
    }
