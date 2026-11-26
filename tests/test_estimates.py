"""Tests for offline resource, plan and job cost estimates."""

import pytest

from app.estimates import (
    JOB_BASE_USD,
    RATE_CARD,
    compare_estimate,
    estimate_job,
    estimate_plan,
    estimate_resources,
)


def test_rate_card_values():
    assert RATE_CARD == {
        'virtual machine': 100.0,
        'vm': 100.0,
        'database': 80.0,
        'db': 80.0,
        'object storage': 10.0,
        'storage': 10.0,
        'pod': 12.0,
        'namespace': 0.0,
    }


def test_estimate_resources_known_types_and_case():
    result = estimate_resources([
        {'id': 'vm-1', 'type': 'Virtual Machine'},
        {'id': 'db-1', 'type': 'database'},
        {'id': 'obj-1', 'type': 'Object Storage'},
        {'id': 'pod-1', 'type': 'pod'},
        {'id': 'ns-1', 'type': 'namespace'},
    ])

    assert result['currency'] == 'USD'
    assert result['basis'] == 'static-rate-card-v3'
    assert result['monthly_usd'] == 202.0
    assert [item['monthly_usd'] for item in result['items']] == [100.0, 80.0, 10.0, 12.0, 0.0]
    assert all(item['note'] == 'static rate card' for item in result['items'])
    assert result['items'][0]['id'] == 'vm-1'


def test_estimate_resources_unknown_type_and_count():
    result = estimate_resources([
        {'type': 'mystery', 'count': 2},
        {'type': 'vm', 'count': 3},
        {'type': 'pod', 'count': 0},
    ])

    assert [item['monthly_usd'] for item in result['items']] == [10.0, 300.0, 0.0]
    assert result['monthly_usd'] == 310.0
    assert result['items'][0]['note'] == 'unrated type; conservative default'
    assert result['items'][1]['rate_usd'] == 100.0


def test_estimate_resources_empty_and_bad_entries():
    assert estimate_resources([]) == {
        'currency': 'USD',
        'monthly_usd': 0.0,
        'basis': 'static-rate-card-v3',
        'items': [],
    }
    result = estimate_resources([None, {'name': 'no-type', 'count': '2'}])
    assert result['monthly_usd'] == 15.0  # unrated 5 + 2 * 5
    assert result['items'][1]['type'] == 'no-type'


def test_estimate_plan_infracost_monthly_cost_and_components():
    plan = {
        'projects': [
            {
                'name': 'prod',
                'breakdown': {
                    'resources': [
                        {'name': 'vm-1', 'type': 'vm', 'monthlyCost': '100.50'},
                        {
                            'name': 'db-1',
                            'type': 'db',
                            'costComponents': [
                                {'name': 'instance', 'monthlyCost': '60.25'},
                                {'name': 'storage', 'monthlyCost': 19.75},
                            ],
                        },
                    ],
                },
            },
            {'name': 'staging', 'breakdown': {'resources': []}},
        ],
    }

    result = estimate_plan(plan)

    assert result['currency'] == 'USD'
    assert result['basis'] == 'infracost-breakdown-v1'
    assert result['monthly_usd'] == 180.5
    assert result['projects'] == [
        {'name': 'prod', 'monthly_usd': 180.5, 'resources': 2},
        {'name': 'staging', 'monthly_usd': 0.0, 'resources': 0},
    ]
    assert result['items'][0]['note'] == 'monthlyCost from Infracost breakdown'
    assert result['items'][1]['note'] == 'sum of Infracost costComponents'


def test_estimate_plan_infracost_missing_costs_are_zero_with_note():
    plan = {
        'projects': [{
            'name': 'partial',
            'breakdown': {
                'resources': [
                    {'name': 'unpriced', 'type': 'vm'},
                    {'name': 'empty-components', 'costComponents': [{'name': 'x'}]},
                ],
            },
            'costComponents': [{'name': 'project-level', 'monthlyCost': '5.25'}],
        }],
    }

    result = estimate_plan(plan)

    assert result['monthly_usd'] == 5.25
    assert result['projects'][0]['monthly_usd'] == 5.25
    assert result['projects'][0]['resources'] == 3
    notes = [item['note'] for item in result['items']]
    assert notes[0] == 'missing monthly cost; counted as 0'
    assert notes[1] == 'costComponents present but monthly cost missing; counted as 0'


def test_estimate_plan_simple_resource_shape():
    plan = {
        'resources': [
            {'type': 'vm', 'count': 2, 'monthly_usd': 100},
            {'type': 'db', 'count': 1, 'monthly_usd': 80.5},
            {'type': 'unrated', 'count': 2},
        ],
    }

    result = estimate_plan(plan)

    assert result['basis'] == 'peacloud-resource-list-v1'
    assert result['monthly_usd'] == 280.5
    assert result['projects'] == [
        {'name': 'default', 'monthly_usd': 280.5, 'resources': 3},
    ]
    assert result['items'][0]['monthly_usd'] == 200.0
    assert result['items'][2]['monthly_usd'] == 0.0
    assert 'missing' in result['items'][2]['note']


def test_estimate_plan_missing_and_unknown_shapes_are_safe():
    empty = estimate_plan({})
    assert empty['monthly_usd'] == 0.0
    assert isinstance(empty['items'], list)
    assert empty['items'][0]['note'] == 'no recognized cost fields; counted as 0'
    assert empty['projects'] == []

    assert estimate_plan({'projects': 'not-a-list'})['monthly_usd'] == 0.0
    assert estimate_plan({'resources': [None, {'type': 'vm'}]})['monthly_usd'] == 0.0

    with pytest.raises(ValueError):
        estimate_plan('not a dict')


@pytest.mark.parametrize('kind', sorted(JOB_BASE_USD))
def test_estimate_job_known_kinds_are_bounded(kind):
    result = estimate_job(kind)
    assert result['kind'] == kind
    assert result['currency'] == 'USD'
    assert result['basis'] == 'job-heuristic-v1'
    assert 0.01 <= result['estimated_usd'] <= 0.50
    assert result['note']


def test_estimate_job_scales_with_metadata_and_caps():
    base = estimate_job('discovery')['estimated_usd']
    more = estimate_job('discovery', {'resources': 5})
    assert more['estimated_usd'] > base
    assert '5 item(s)' in more['note']
    assert estimate_job('test-fail', {'items': 1000})['estimated_usd'] == 0.50
    assert estimate_job('json_diff', {'count': -5})['estimated_usd'] >= 0.01
    assert estimate_job('hash', {'count': 'not a number'})['estimated_usd'] == 0.01


def test_estimate_job_aliases_and_unknown_kinds():
    assert estimate_job('inventory_refresh')['estimated_usd'] == estimate_job('inventory-refresh')['estimated_usd']
    unknown = estimate_job('brand-new-kind')
    assert unknown['estimated_usd'] == 0.01
    assert unknown['note'] == 'unrated; conservative default'
    assert unknown['basis'] == 'job-heuristic-v1'


def test_compare_estimate_math_and_zero_handling():
    result = compare_estimate(100, 125)
    assert result['estimated_usd'] == 100.0
    assert result['actual_usd'] == 125.0
    assert result['delta_usd'] == 25.0
    assert result['delta'] == 25.0
    assert result['percent'] == 25.0

    under = compare_estimate('50', 40)
    assert under['delta_usd'] == -10.0
    assert under['percent'] == -20.0

    exact = compare_estimate(10, 10)
    assert exact['delta_usd'] == 0.0
    assert exact['percent'] == 0.0

    zero = compare_estimate(0, 5)
    assert zero['delta_usd'] == 5.0
    assert zero['percent'] == 0.0  # no division by zero

    bad = compare_estimate('nope', None)
    assert bad['estimated_usd'] == 0.0
    assert bad['actual_usd'] == 0.0
    assert bad['percent'] == 0.0
