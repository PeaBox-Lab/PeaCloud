"""API/CLI integration tests for Phase 3 cost-aware operations."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.budgets as budgets
import app.cost as cost
import app.main as main
import app.rightsizing as rightsizing
from app.jobs import queue
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase3-api-test'
OTHER_TENANT = 'phase3-other'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


@pytest.fixture(autouse=True)
def reset_cost_state(monkeypatch):
    cost.clear()
    budgets.budget_store.clear()
    budgets.cost_ledger.clear()
    rightsizing.clear()
    main._cost_ready.clear()
    main._budgets_ready = False
    queue.jobs.clear()
    queue.ready.clear()
    monkeypatch.delenv('PEACLOUD_COST_FILE', raising=False)
    monkeypatch.delenv('PEACLOUD_BUDGETS', raising=False)
    monkeypatch.delenv('PEACLOUD_COST_APPROVAL_THRESHOLD', raising=False)
    yield
    cost.clear()
    budgets.budget_store.clear()
    budgets.cost_ledger.clear()
    rightsizing.clear()
    main._cost_ready.clear()
    main._budgets_ready = False
    queue.jobs.clear()
    queue.ready.clear()


def _focus_row(date, amount, resource='vm-01', tenant=TENANT):
    return {
        'BillingDate': date,
        'Tenant': tenant,
        'Provider': 'AWS',
        'ServiceName': 'Compute',
        'ResourceId': resource,
        'ResourceName': resource,
        'BilledCost': amount,
        'EffectiveCost': amount,
        'UsageQuantity': 1,
        'UsageUnit': 'hour',
        'Tags': 'team=platform,owner=alice',
    }


def test_cost_summary_uses_demo_inventory_and_is_tenant_scoped():
    response = c.get('/api/costs/summary', headers=headers())
    assert response.status_code == 200
    data = response.json()
    assert data['currency'] == 'USD'
    assert data['period_days'] == 7
    assert data['total_effective'] > 0
    assert data['run_rate_monthly'] > 0
    assert data['breakdown']['provider']

    assert cost.costs_for(TENANT)
    assert not cost.costs_for(OTHER_TENANT)


def test_anomalies_allocation_and_ledger_endpoints():
    cost.record_costs([
        cost.normalize_focus_row(_focus_row('2026-02-01', 10)),
        cost.normalize_focus_row(_focus_row('2026-02-02', 25)),
    ])

    anomalies = c.get('/api/costs/anomalies', headers=headers()).json()
    assert anomalies
    assert anomalies[0]['resource_id'] == 'vm-01'
    assert anomalies[0]['delta_pct'] >= 100

    allocation = c.get('/api/costs/allocation', headers=headers()).json()
    assert allocation['tenant'][TENANT] == 35
    assert allocation['tag:owner']['alice'] == 35

    budgets.cost_ledger.record(TENANT, 'job-1', 'hash', 0.01, 0.02)
    ledger = c.get('/api/costs/ledger', headers=headers()).json()
    assert ledger[0]['job_id'] == 'job-1'
    assert ledger[0]['actual_usd'] == 0.02


def test_budget_status_uses_env_config(monkeypatch):
    monkeypatch.setenv('PEACLOUD_BUDGETS', json.dumps([
        {'name': 'tiny', 'tenant': TENANT, 'amount_usd': 1},
        {'name': 'other-tenant', 'tenant': OTHER_TENANT, 'amount_usd': 1},
    ]))
    statuses = c.get('/api/budgets', headers=headers()).json()
    assert len(statuses) == 1
    assert statuses[0]['name'] == 'tiny'
    assert statuses[0]['status'] == 'breached'
    assert statuses[0]['spent'] > statuses[0]['limit']


def test_estimate_endpoint_combines_resources_plan_and_job():
    plan = {'resources': [{'type': 'Virtual machine', 'count': 2, 'monthly_usd': 40}]}
    response = c.post(
        '/api/costs/estimate',
        headers=headers(),
        json={
            'resources': [{'id': 'vm-01', 'name': 'app', 'type': 'Virtual machine'}],
            'plan': plan,
            'kind': 'json_validate',
            'metadata': {'text': '{}'},
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data['resources']['monthly_usd'] == 100
    assert data['plan']['monthly_usd'] == 80
    assert data['job']['kind'] == 'json_validate'
    assert data['approval']['requires_approval'] is False


def test_enqueue_includes_cost_preview_and_approval():
    response = c.post('/api/jobs/diagnostic', headers=headers())
    assert response.status_code == 200
    data = response.json()
    assert data['cost_preview']['kind'] == 'diagnostic'
    assert data['cost_preview']['estimated_usd'] >= 0
    assert data['cost_approval']['approved'] is True


def test_enqueue_requires_approval_for_expensive_job(monkeypatch):
    monkeypatch.setenv('PEACLOUD_COST_APPROVAL_THRESHOLD', '0.0001')
    response = c.post('/api/jobs/diagnostic', headers=headers())
    assert response.status_code == 428
    assert response.json()['detail']['requires_approval'] is True


def test_rightsizing_refresh_and_list(monkeypatch):
    resource = {
        'id': 'vm-idle', 'name': 'idle', 'provider': 'AWS', 'type': 'Virtual machine',
        'region': 'ap-south-1', 'state': 'running', 'tenant': TENANT, 'tags': {},
        'extra': {'metrics': {'cpu_avg_pct': 2}}, 'source': 'test',
    }
    monkeypatch.setattr(main, 'resource_dicts', lambda tenant: [resource])

    refreshed = c.post('/api/rightsizing/refresh', headers=headers())
    assert refreshed.status_code == 200
    assert refreshed.json()['count'] == 1
    assert refreshed.json()['summary']['total_savings_usd'] == 100

    listed = c.get('/api/rightsizing', headers=headers()).json()
    assert listed[0]['rule'] == 'idle_vm'
    assert listed[0]['proposed_action']['requires_approval'] is True


def test_worker_records_actual_job_cost():
    job = c.post(
        '/api/jobs/hash?metadata=%7B%22text%22%3A%22hello%22%7D',
        headers=headers(),
    ).json()
    result = c.post('/api/worker/run-one', headers=headers('admin'))
    assert result.status_code == 200
    entries = budgets.cost_ledger.for_tenant(TENANT)
    assert any(entry['job_id'] == job['id'] for entry in entries)


def test_sdk_cost_methods(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path.endswith('/costs/summary'):
            return httpx.Response(200, json={'total_effective': 1})
        if request.url.path.endswith('/costs/anomalies'):
            return httpx.Response(200, json=[])
        if request.url.path.endswith('/costs/allocation'):
            return httpx.Response(200, json={})
        if request.url.path.endswith('/budgets'):
            return httpx.Response(200, json=[])
        if request.url.path.endswith('/rightsizing'):
            return httpx.Response(200, json=[])
        if request.url.path.endswith('/costs/ledger'):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.cost_summary() == {'total_effective': 1}
        assert client.cost_anomalies() == []
        assert client.cost_allocation() == {}
        assert client.budgets() == []
        assert client.rightsizing() == []
        assert client.cost_ledger() == []
    assert ('GET', '/api/costs/summary') in seen


def test_cli_cost_commands(monkeypatch, capsys):
    def handler(request):
        if request.url.path.endswith('/costs/summary'):
            return httpx.Response(200, json={'currency': 'USD', 'total_effective': 12.5})
        if request.url.path.endswith('/budgets'):
            return httpx.Response(200, json=[{'name': 'platform', 'status': 'ok'}])
        return httpx.Response(200, json=[])

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['cost']) == 0
    out = capsys.readouterr().out
    assert 'total_effective' in out and '12.5' in out

    assert cli_main(['budgets']) == 0
    assert 'platform' in capsys.readouterr().out


def test_cli_estimate_sends_json_body(monkeypatch, capsys):
    seen = {}

    def handler(request):
        seen['body'] = json.loads(request.content)
        return httpx.Response(200, json={'approval': {'requires_approval': False}})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'estimate', '--kind', 'hash']) == 0
    assert seen['body'] == {'kind': 'hash'}
    assert 'requires_approval' in capsys.readouterr().out
