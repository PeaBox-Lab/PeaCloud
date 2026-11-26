"""API/CLI integration tests for Phase 6 guarded apply and audit chain."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.apply as apply_module
import app.audit_chain as audit_chain
import app.mcp as mcp
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase6-api-test'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


def plan_payload(name='guard-test', kind='tag_resource'):
    return {
        'name': name,
        'steps': [{
            'id': 's1', 'kind': kind, 'target': 'vm-1',
            'payload': {'owner': 'api'},
        }],
        'context': {'source': 'api-test'},
    }


@pytest.fixture(autouse=True)
def reset_phase6(monkeypatch):
    apply_module.reset()
    audit_chain.reset()
    mcp.reset()
    monkeypatch.delenv('PEACLOUD_ALLOW_APPLY', raising=False)
    monkeypatch.delenv('PEACLOUD_AUDIT_CHAIN_FILE', raising=False)
    yield
    apply_module.reset()
    audit_chain.reset()
    mcp.reset()


def approve_plan(plan_id, role='operator'):
    token = c.post(
        '/api/apply/approvals', headers=headers(role),
        json={'plan_id': plan_id},
    ).json()['token']
    return c.post(
        f'/api/apply/plans/{plan_id}/approve', headers=headers(role),
        json={'approval_token': token, 'confirm': True},
    )


def test_apply_plan_create_list_get_and_tenant_isolation():
    created = c.post('/api/apply/plans', headers=headers(), json=plan_payload())
    assert created.status_code == 200
    plan = created.json()
    assert plan['status'] == 'planned'
    assert plan['tenant'] == TENANT
    assert plan['steps'][0]['risk'] == 'low'

    assert any(p['id'] == plan['id'] for p in c.get(
        '/api/apply/plans', headers=headers()
    ).json())
    assert c.get(
        f"/api/apply/plans/{plan['id']}", headers=headers(tenant='other-tenant')
    ).status_code == 404


def test_apply_approval_gate_and_dry_run_execution():
    plan = c.post('/api/apply/plans', headers=headers(), json=plan_payload()).json()
    plan_id = plan['id']

    blocked = c.post(
        f'/api/apply/plans/{plan_id}/approve', headers=headers(),
        json={'approval_token': 'bad', 'confirm': True},
    )
    assert blocked.status_code == 428
    assert blocked.json()['detail']['requirements']['tool'] == 'apply_plan'

    approved = approve_plan(plan_id)
    assert approved.status_code == 200
    assert approved.json()['status'] == 'approved'

    executed = c.post(
        f'/api/apply/plans/{plan_id}/execute', headers=headers(),
        json={'adapter': 'dry-run'},
    )
    assert executed.status_code == 200
    result = executed.json()
    assert result['status'] == 'simulated'
    assert result['applied'] is False
    assert result['mutating'] is False
    assert result['rollbacks'] == []
    assert c.get(f'/api/apply/plans/{plan_id}', headers=headers()).json()['status'] == 'simulated'


def test_apply_risk_gate_and_mutating_adapter_gating(monkeypatch):
    plan = c.post(
        '/api/apply/plans', headers=headers('admin'),
        json=plan_payload('resize-test', 'resize'),
    ).json()
    plan_id = plan['id']
    assert plan['steps'][0]['risk'] == 'high'

    denied = c.post(
        '/api/apply/approvals', headers=headers(), json={'plan_id': plan_id}
    )
    assert denied.status_code == 200  # issuing a token is harmless
    low_privilege = c.post(
        f'/api/apply/plans/{plan_id}/approve', headers=headers(),
        json={'approval_token': denied.json()['token'], 'confirm': True},
    )
    assert low_privilege.status_code == 403

    assert approve_plan(plan_id, role='admin').status_code == 200

    blocked = c.post(
        f'/api/apply/plans/{plan_id}/execute', headers=headers(),
        json={'adapter': 'local-log'},
    )
    assert blocked.status_code == 400
    assert 'PEACLOUD_ALLOW_APPLY' in blocked.json()['detail']

    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    allowed = c.post(
        f'/api/apply/plans/{plan_id}/execute', headers=headers(),
        json={'adapter': 'local-log'},
    )
    assert allowed.status_code == 200
    assert allowed.json()['applied'] is True
    assert allowed.json()['status'] == 'applied'


def test_provider_stub_never_mutates(monkeypatch):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    plan = c.post('/api/apply/plans', headers=headers(), json=plan_payload()).json()
    approve_plan(plan['id'])
    result = c.post(
        f"/api/apply/plans/{plan['id']}/execute", headers=headers(),
        json={'adapter': 'provider-stub'},
    ).json()
    assert result['status'] == 'failed'
    assert 'not configured' in result['error']


def test_adapters_and_audit_chain_endpoints():
    adapters = c.get('/api/apply/adapters', headers=headers()).json()
    names = {adapter['name'] for adapter in adapters}
    assert {'dry-run', 'local-log', 'provider-stub'} <= names
    assert all('apply' not in adapter for adapter in adapters)

    plan = c.post('/api/apply/plans', headers=headers(), json=plan_payload()).json()
    approve_plan(plan['id'])
    c.post(
        f"/api/apply/plans/{plan['id']}/execute", headers=headers(),
        json={'adapter': 'dry-run'},
    )

    admin_headers = headers('admin')
    chain = c.get('/api/audit/chain', headers=admin_headers).json()
    assert chain['version'] == 1
    assert chain['entries']
    assert all(entry['tenant'] == TENANT for entry in chain['entries'])

    verified = c.post('/api/audit/chain/verify', headers=admin_headers, json={}).json()
    assert verified['valid'] is True
    assert verified['count'] == len(chain['entries'])

    exported = c.get('/api/audit/chain/export', headers=admin_headers).json()
    assert exported['algorithm'] == 'sha256'
    assert exported['verification']['valid'] is True

    assert c.get('/api/audit/chain', headers=headers('viewer')).status_code == 403


def test_sdk_phase6_methods():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        path = request.url.path
        if path.endswith('/apply/plans'):
            if request.method == 'POST':
                return httpx.Response(200, json={'id': 'p1', 'status': 'planned'})
            return httpx.Response(200, json=[{'id': 'p1'}])
        if path.endswith('/apply/adapters'):
            return httpx.Response(200, json=[{'name': 'dry-run', 'mutating': False}])
        if path.endswith('/audit/chain'):
            return httpx.Response(200, json={'version': 1, 'entries': []})
        if path.endswith('/audit/chain/verify'):
            return httpx.Response(200, json={'valid': True, 'count': 0})
        if path.endswith('/audit/chain/export'):
            return httpx.Response(200, json={'algorithm': 'sha256'})
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.create_apply_plan('p', [])['id'] == 'p1'
        assert client.apply_plans()[0]['id'] == 'p1'
        assert client.apply_adapters()[0]['name'] == 'dry-run'
        assert client.audit_chain()['version'] == 1
        assert client.verify_audit_chain()['valid'] is True
        assert client.export_audit_chain()['algorithm'] == 'sha256'
    assert '/api/apply/plans' in seen
    assert '/api/audit/chain/verify' in seen


def test_cli_phase6_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/apply/adapters'):
            return httpx.Response(200, json=[{'name': 'dry-run', 'mutating': False}])
        if path.endswith('/apply/plans'):
            if request.method == 'POST':
                return httpx.Response(200, json={'id': 'p1', 'status': 'planned'})
            return httpx.Response(200, json=[{'id': 'p1'}])
        if path.endswith('/audit/chain/verify'):
            return httpx.Response(200, json={'valid': True, 'count': 0})
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'apply-adapters']) == 0
    assert 'dry-run' in capsys.readouterr().out

    assert cli_main([
        '--json', 'apply-plan', 'p',
        '--steps', '[{"id":"s1","kind":"tag_resource","target":"vm-1","payload":{}}]',
    ]) == 0
    assert 'p1' in capsys.readouterr().out

    assert cli_main(['--json', 'audit-chain-verify']) == 0
    assert '"valid": true' in capsys.readouterr().out
