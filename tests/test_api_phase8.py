"""API/CLI integration tests for Phase 8 drift checks and policy bundles."""

import httpx
import pytest
from fastapi.testclient import TestClient

import app.drift_rules as drift_rules
import app.inventory as inventory
import app.policy_bundles as policy_bundles
import app.snapshots as snapshots
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase8-api-test'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


def bundle_spec(name='custom-owner', field='tags.owner', operator='exists'):
    rule = {
        'name': 'owner-required',
        'description': 'Every resource needs an owner tag',
        'severity': 'medium',
        'field': field,
        'operator': operator,
    }
    if operator != 'exists':
        rule['value'] = 'production'
    return {
        'name': name,
        'version': '1.0.0',
        'description': 'Custom owner policy',
        'author': 'phase8-tests',
        'checksum': 'a' * 64,
        'rules': [rule],
    }


@pytest.fixture(autouse=True)
def reset_phase8(monkeypatch):
    drift_rules.reset()
    policy_bundles.reset()
    monkeypatch.delenv('PEACLOUD_DRIFT_RULES', raising=False)
    monkeypatch.setattr(
        inventory, 'resource_dicts',
        lambda tenant: [{
            'id': 'vm-1', 'name': 'vm-1', 'provider': 'AWS',
            'type': 'Virtual machine', 'region': 'ap-south-1',
            'state': 'running', 'tenant': tenant, 'tags': {'owner': 'payments'},
            'extra': {}, 'source': 'test',
        }],
    )
    yield
    drift_rules.reset()
    policy_bundles.reset()


def test_drift_rules_and_check(monkeypatch):
    rules = c.get('/api/drift-rules', headers=headers()).json()
    assert any(rule['name'] == 'state-changed' for rule in rules)

    diff = {
        'tenant': TENANT, 'added': [], 'removed': [],
        'changed': [{
            'id': 'vm-1', 'name': 'vm-1',
            'changes': [{'field': 'state', 'before': 'running', 'after': 'stopped'}],
        }],
        'summary': {'added': 0, 'removed': 0, 'changed': 1, 'total_changes': 1},
        'read_only': True,
    }
    monkeypatch.setattr(snapshots, 'diff_latest', lambda tenant: diff)
    result = c.post('/api/drift/check', headers=headers()).json()
    assert result['read_only'] is True
    assert result['tenant'] == TENANT
    assert result['summary']['findings'] >= 1
    assert any(finding['rule'] == 'state-changed' for finding in result['findings'])


def test_policy_bundle_lifecycle_and_evaluation():
    denied = c.post('/api/policy-bundles', headers=headers('viewer'), json=bundle_spec())
    assert denied.status_code == 403

    created = c.post('/api/policy-bundles', headers=headers(), json=bundle_spec())
    assert created.status_code == 200
    assert created.json()['name'] == 'custom-owner'

    listed = c.get('/api/policy-bundles', headers=headers()).json()
    assert any(bundle['name'] == 'custom-owner' for bundle in listed)
    assert c.get('/api/policy-bundles/custom-owner', headers=headers()).status_code == 200

    evaluated = c.post('/api/policy-bundles/custom-owner/evaluate', headers=headers()).json()
    assert evaluated['read_only'] is True
    assert evaluated['summary']['findings'] == 1
    assert c.get('/api/policy-bundles/custom-owner/export', headers=headers()).json()['format'] == 'peacloud-policy-bundle-v1'

    other = c.post('/api/policy-bundles/custom-owner/evaluate', headers=headers(tenant='other'))
    assert other.status_code == 200
    assert other.json()['tenant'] == 'other'
    assert c.delete('/api/policy-bundles/custom-owner', headers=headers()).status_code == 200
    assert c.get('/api/policy-bundles/custom-owner', headers=headers()).status_code == 404

    denied_delete = c.delete('/api/policy-bundles/baseline-v1', headers=headers('viewer'))
    assert denied_delete.status_code == 403


def test_sdk_phase8_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/drift-rules'):
            return httpx.Response(200, json=[{'name': 'state-changed'}])
        if path.endswith('/drift/check'):
            return httpx.Response(200, json={'summary': {'findings': 1}})
        if path.endswith('/policy-bundles/b1/evaluate'):
            return httpx.Response(200, json={'findings': []})
        if path.endswith('/policy-bundles/b1/export'):
            return httpx.Response(200, json={'format': 'peacloud-policy-bundle-v1'})
        if path.endswith('/policy-bundles/b1'):
            if request.method == 'DELETE':
                return httpx.Response(200, json={'deleted': 'b1'})
            return httpx.Response(200, json={'name': 'b1'})
        if path.endswith('/policy-bundles'):
            if request.method == 'POST':
                return httpx.Response(200, json={'name': 'b1'})
            return httpx.Response(200, json=[{'name': 'b1'}])
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.drift_rules()[0]['name'] == 'state-changed'
        assert client.run_drift_check()['summary']['findings'] == 1
        assert client.register_policy_bundle(bundle_spec())['name'] == 'b1'
        assert client.policy_bundles()[0]['name'] == 'b1'
        assert client.policy_bundle('b1')['name'] == 'b1'
        assert client.evaluate_policy_bundle('b1')['findings'] == []
        assert client.export_policy_bundle('b1')['format'] == 'peacloud-policy-bundle-v1'
        assert client.delete_policy_bundle('b1')['deleted'] == 'b1'
    assert ('POST', '/api/drift/check') in seen
    assert ('DELETE', '/api/policy-bundles/b1') in seen


def test_cli_phase8_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/drift-rules'):
            return httpx.Response(200, json=[{'name': 'state-changed', 'severity': 'high'}])
        if path.endswith('/policy-bundles'):
            return httpx.Response(200, json=[{'name': 'b1', 'version': '1.0.0'}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'drift-rules']) == 0
    assert 'state-changed' in capsys.readouterr().out

    assert cli_main(['--json', 'policy-bundles']) == 0
    assert 'b1' in capsys.readouterr().out
