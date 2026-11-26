"""Tests for the strict, tenant-scoped SQL query interface."""

import pytest

from app.query import EXAMPLE_QUERIES, QueryError, run_query


@pytest.fixture
def resources():
    return [
        {
            'id': 'vm-1', 'name': 'web', 'provider': 'AWS', 'type': 'Virtual machine',
            'region': 'ap-south-1', 'state': 'running', 'tenant': 'demo',
            'tags': {'owner': 'team-a', 'env': 'prod'},
            'extra': {'metrics': {'cpu_avg_pct': 12, 'requests_24h': 100}},
            'source': 'aws',
        },
        {
            'id': 'vm-2', 'name': 'db', 'provider': 'AWS', 'type': 'Virtual machine',
            'region': 'ap-south-1', 'state': 'stopped', 'tenant': 'demo',
            'tags': {},
            'extra': {'metrics': {'cpu_avg_pct': 2}},
            'source': 'aws',
        },
        {
            'id': 'obj-1', 'name': 'logs', 'provider': 'GCP', 'type': 'Object storage',
            'region': 'asia-south1', 'state': 'running', 'tenant': 'other',
            'tags': {'owner': 'team-b'},
            'extra': {'metrics': {'cpu_avg_pct': 1}},
            'source': 'gcp',
        },
    ]


def test_select_projection_and_columns(resources):
    result = run_query('SELECT id, name FROM resources ORDER BY id', resources, 'demo')
    assert result['columns'] == ['id', 'name']
    assert result['rows'] == [{'id': 'vm-1', 'name': 'web'}, {'id': 'vm-2', 'name': 'db'}]
    assert result['row_count'] == 2
    assert result['truncated'] is False


def test_tenant_filter_is_applied_before_query(resources):
    result = run_query('SELECT id, tenant FROM resources ORDER BY id', resources, 'demo')
    assert [row['id'] for row in result['rows']] == ['vm-1', 'vm-2']
    assert all(row['tenant'] == 'demo' for row in result['rows'])

    # A query cannot ask for another tenant's rows because they were never inserted.
    assert run_query("SELECT id FROM resources WHERE tenant = 'other'", resources, 'demo')['rows'] == []
    assert run_query('SELECT id FROM resources', resources, 'other')['rows'] == [
        {'id': 'obj-1'},
    ]


def test_order_by(resources):
    result = run_query('SELECT name FROM resources ORDER BY name DESC', resources, 'demo')
    assert [row['name'] for row in result['rows']] == ['web', 'db']


def test_group_by_aggregate(resources):
    result = run_query(
        'SELECT provider, COUNT(*) AS total FROM resources GROUP BY provider ORDER BY provider',
        resources, 'demo',
    )
    assert result['columns'] == ['provider', 'total']
    assert result['rows'] == [{'provider': 'AWS', 'total': 2}]


def test_tag_function(resources):
    result = run_query("SELECT tag(id, 'owner') AS owner FROM resources WHERE id = 'vm-1'", resources, 'demo')
    assert result['rows'] == [{'owner': 'team-a'}]
    missing = run_query("SELECT id FROM resources WHERE tag(id,'owner') IS NULL ORDER BY id", resources, 'demo')
    assert missing['rows'] == [{'id': 'vm-2'}]


def test_extra_function_with_dot_path(resources):
    result = run_query(
        "SELECT extra(id, 'metrics.cpu_avg_pct') AS cpu FROM resources WHERE id = 'vm-2'",
        resources, 'demo',
    )
    assert result['rows'] == [{'cpu': 2}]
    absent = run_query(
        "SELECT extra(id, 'metrics.missing') AS value FROM resources WHERE id = 'vm-1'",
        resources, 'demo',
    )
    assert absent['rows'] == [{'value': None}]


def test_applied_limit_and_truncated(resources):
    result = run_query('SELECT id FROM resources ORDER BY id', resources, 'demo', limit=1)
    assert result['rows'] == [{'id': 'vm-1'}]
    assert result['row_count'] == 1
    assert result['truncated'] is True


def test_existing_limit_is_not_overridden(resources):
    small = run_query('SELECT id FROM resources ORDER BY id LIMIT 1', resources, 'demo', limit=200)
    assert small['rows'] == [{'id': 'vm-1'}]
    assert small['truncated'] is True

    large = run_query('SELECT id FROM resources ORDER BY id LIMIT 10', resources, 'demo', limit=1)
    assert len(large['rows']) == 2
    assert large['truncated'] is False


def test_limit_is_clamped_to_1_through_1000():
    many = [
        {'id': f'vm-{index:04d}', 'name': f'vm-{index:04d}', 'provider': 'AWS',
         'type': 'Virtual machine', 'region': 'r', 'state': 'running',
         'tenant': 'demo', 'tags': {}, 'extra': {}, 'source': 'aws'}
        for index in range(1005)
    ]
    assert run_query('SELECT id FROM resources ORDER BY id', many, 'demo', limit=0)['row_count'] == 1
    assert run_query('SELECT id FROM resources ORDER BY id', many, 'demo', limit=-5)['row_count'] == 1
    capped = run_query('SELECT id FROM resources ORDER BY id', many, 'demo', limit=5000)
    assert capped['row_count'] == 1000
    assert capped['truncated'] is True


@pytest.mark.parametrize('keyword', [
    'INSERT', 'UPDATE', 'DELETE', 'DROP', 'ALTER', 'CREATE', 'ATTACH',
    'PRAGMA', 'VACUUM', 'REPLACE', 'TRIGGER',
])
def test_forbidden_keywords_rejected(resources, keyword):
    sql = f"SELECT 1 WHERE 'x' = '{keyword}'"
    with pytest.raises(QueryError, match='forbidden keyword'):
        run_query(sql, resources, 'demo')


@pytest.mark.parametrize('sql', [
    'SELECT 1; SELECT 2',
    'SELECT 1 -- comment',
    'SELECT /* comment */ 1',
    'DELETE FROM resources',
    'VALUES (1)',
    '',
])
def test_invalid_statement_shape_rejected(resources, sql):
    with pytest.raises(QueryError):
        run_query(sql, resources, 'demo')


def test_with_select_allowed(resources):
    result = run_query(
        "WITH running AS (SELECT id, name FROM resources WHERE state = 'running') "
        'SELECT id FROM running ORDER BY id',
        resources, 'demo',
    )
    assert result['rows'] == [{'id': 'vm-1'}]


def test_empty_resources(resources):
    result = run_query('SELECT id, name FROM resources', [], 'demo')
    assert result == {'columns': ['id', 'name'], 'rows': [], 'row_count': 0, 'truncated': False}


def test_syntax_error_reports_message_without_tenant_data(resources):
    with pytest.raises(QueryError) as excinfo:
        run_query('SELECT FROM', resources, 'secret-tenant-xyz')
    message = str(excinfo.value)
    assert 'syntax error' in message
    assert 'secret-tenant-xyz' not in message


@pytest.mark.parametrize('example', EXAMPLE_QUERIES, ids=lambda item: item['name'])
def test_examples_execute(resources, example):
    assert example['name'] and example['sql'] and example['description']
    result = run_query(example['sql'], resources, 'demo')
    assert set(result) == {'columns', 'rows', 'row_count', 'truncated'}
    assert result['row_count'] == len(result['rows'])
