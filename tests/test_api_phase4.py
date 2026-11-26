"""API/CLI integration tests for Phase 4 self-service capabilities."""

import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.catalog as catalog
import app.main as main
import app.workflows as workflows
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase4-api-test'


def headers(role='operator'):
    return {'X-Role': role, 'X-Tenant': TENANT}


@pytest.fixture(autouse=True)
def reset_phase4(monkeypatch):
    workflows.reset()
    catalog.quota_store.clear()
    main._quotas_ready = False
    monkeypatch.delenv('PEACLOUD_QUOTAS', raising=False)
    monkeypatch.delenv('PEACLOUD_WEBHOOK_SECRET', raising=False)
    yield
    workflows.reset()
    catalog.quota_store.clear()
    main._quotas_ready = False


def test_catalog_templates_and_request():
    templates = c.get('/api/catalog/templates', headers=headers()).json()
    assert {'preview-env', 'sandbox', 'cost-review'} <= {item['name'] for item in templates}

    response = c.post(
        '/api/catalog/request',
        headers=headers(),
        json={
            'template_name': 'preview-env',
            'inputs': {'service': 'checkout', 'branch': 'feature/x'},
            'create_workflow': True,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data['allowed'] is True
    assert data['template']['inputs']['service'] == 'checkout'
    assert any(step['id'] == 'create-preview' for step in data['workflow']['steps'])
    assert data['workflow_id'].startswith('wf-')
    assert workflows.workflow_store.get(data['workflow_id'], TENANT) is not None


def test_catalog_quota_denial_is_reported(monkeypatch):
    monkeypatch.setenv('PEACLOUD_QUOTAS', json.dumps([
        {'tenant': TENANT, 'max_environments': 0, 'max_monthly_usd': 1},
    ]))
    response = c.post(
        '/api/catalog/request',
        headers=headers(),
        json={'template_name': 'preview-env', 'inputs': {'service': 'api'}},
    )
    assert response.status_code == 200
    data = response.json()
    assert data['allowed'] is False
    assert 'exceeds' in data['reason']
    assert data['workflow']['steps']


def _workflow_steps():
    return [
        {'id': 'validate', 'kind': 'diagnostic', 'payload': {'reason': 'validate'}},
        {
            'id': 'deploy', 'kind': 'diagnostic', 'approval_required': True,
            'payload': {'reason': 'deploy'},
            'rollback_kind': 'diagnostic', 'rollback_payload': {'reason': 'rollback'},
        },
        {
            'id': 'smoke', 'kind': 'diagnostic', 'depends_on': ['deploy'],
            'payload': {'reason': 'smoke'},
        },
    ]


def test_workflow_approval_gate_and_resume():
    created = c.post(
        '/api/workflows',
        headers=headers(),
        json={'name': 'preview', 'steps': _workflow_steps(), 'context': {'service': 'api'}},
    )
    assert created.status_code == 200
    wid = created.json()['id']

    other = c.get(f'/api/workflows/{wid}', headers={'X-Role': 'operator', 'X-Tenant': 'other'})
    assert other.status_code == 404

    first = c.post(
        f'/api/workflows/{wid}/execute', headers=headers(), json={'dry_run': True}
    ).json()
    assert first['status'] == 'awaiting_approval'
    assert 'validate' in first['results']

    approved = c.post(
        f'/api/workflows/{wid}/approve',
        headers=headers(),
        json={'step_id': 'deploy', 'approver': 'alice'},
    )
    assert approved.status_code == 200
    assert 'deploy' in approved.json()['approvals']

    final = c.post(
        f'/api/workflows/{wid}/execute', headers=headers(), json={'dry_run': True}
    ).json()
    assert final['status'] == 'previewed'
    assert {'validate', 'deploy', 'smoke'} <= set(final['results'])

    status = c.get(f'/api/workflows/{wid}/status', headers=headers()).json()
    assert status['steps_total'] == 3
    assert status['steps_completed'] == 3
    assert status['approvals'] == ['deploy']


def test_workflow_rejects_invalid_dag():
    response = c.post(
        '/api/workflows',
        headers=headers(),
        json={'name': 'bad', 'steps': [{'id': 'a', 'kind': 'diagnostic', 'depends_on': ['missing']}]},
    )
    assert response.status_code == 400


def test_integration_generation_endpoints():
    catalog_response = c.get('/api/integrations', headers=headers()).json()
    assert {'github_actions', 'gitlab_ci', 'terraform', 'kubernetes'} <= {
        item['name'] for item in catalog_response
    }

    generated = c.post(
        '/api/integrations/generate',
        headers=headers(),
        json={'kind': 'github_actions', 'spec': {'name': 'Preview'}},
    )
    assert generated.status_code == 200
    assert 'peacloud-plan' in generated.json()['result']

    command = c.post(
        '/api/integrations/generate',
        headers=headers(),
        json={'kind': 'terraform', 'spec': {'action': 'plan'}},
    ).json()
    assert command['result'].startswith('terraform ')

    invalid = c.post(
        '/api/integrations/generate',
        headers=headers(),
        json={'kind': 'terraform', 'spec': {'action': 'apply'}},
    )
    assert invalid.status_code == 400


def test_signed_webhook_is_accepted_and_verified(monkeypatch):
    monkeypatch.setenv('PEACLOUD_WEBHOOK_SECRET', 'test-secret')
    payload = {'event': 'push', 'repository': {'full_name': 'org/repo'}, 'ref': 'refs/heads/main'}
    body = json.dumps(payload).encode()
    signature = 'sha256=' + hmac.new(b'test-secret', body, hashlib.sha256).hexdigest()

    accepted = c.post(
        '/api/webhooks/github?tenant=phase4-webhook',
        content=body,
        headers={'Content-Type': 'application/json', 'X-Hub-Signature-256': signature},
    )
    assert accepted.status_code == 200
    assert accepted.json()['event']['repository'] == 'org/repo'

    rejected = c.post(
        '/api/webhooks/github?tenant=phase4-webhook',
        content=body,
        headers={'Content-Type': 'application/json', 'X-Hub-Signature-256': 'sha256=' + '0' * 64},
    )
    assert rejected.status_code == 401


def test_audit_export_csv():
    c.post('/api/jobs/diagnostic', headers=headers())
    response = c.get('/api/audit/export?format=csv', headers=headers('auditor'))
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/csv')
    assert 'timestamp,user,action' in response.text
    assert 'job_enqueue' in response.text
    assert c.get('/api/audit/export?format=xml', headers=headers('auditor')).status_code == 400


def test_sdk_phase4_methods():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path.endswith('/catalog/templates'):
            return httpx.Response(200, json=[{'name': 'preview-env'}])
        if request.url.path.endswith('/workflows'):
            return httpx.Response(200, json=[])
        if request.url.path.endswith('/integrations'):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.catalog_templates() == [{'name': 'preview-env'}]
        assert client.workflows() == []
        assert client.integrations() == []
    assert '/api/catalog/templates' in seen


def test_cli_phase4_commands(monkeypatch, capsys):
    def handler(request):
        if request.url.path.endswith('/catalog/templates'):
            return httpx.Response(200, json=[{'name': 'preview-env', 'description': 'Preview'}])
        if request.url.path.endswith('/integrations'):
            return httpx.Response(200, json=[{'name': 'github_actions', 'capability': 'Generate CI'}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['templates']) == 0
    assert 'preview-env' in capsys.readouterr().out

    assert cli_main(['integrations']) == 0
    assert 'github_actions' in capsys.readouterr().out


def test_cli_request_env_and_generate_integration(monkeypatch, capsys):
    seen = []

    def handler(request):
        body = json.loads(request.content) if request.content else {}
        seen.append((request.url.path, body))
        if request.url.path.endswith('/catalog/request'):
            return httpx.Response(200, json={
                'allowed': True,
                'reason': '',
                'quota': {},
                'template': {},
                'workflow': {'name': 'preview', 'steps': [], 'context': {}},
            })
        if request.url.path.endswith('/integrations/generate'):
            return httpx.Response(200, json={'kind': body['kind'], 'result': 'generated'})
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main([
        '--json', 'request-env', '--template', 'preview-env',
        '--input', 'service=api', '--input', 'branch=main',
        '--active', '2', '--create',
    ]) == 0
    request_body = next(body for path, body in seen if path.endswith('/catalog/request'))
    assert request_body == {
        'template_name': 'preview-env',
        'inputs': {'service': 'api', 'branch': 'main'},
        'active_environments': 2,
        'create_workflow': True,
    }

    assert cli_main([
        '--json', 'generate-integration', 'terraform', '--spec', '{"action":"show"}'
    ]) == 0
    generated = next(body for path, body in seen if path.endswith('/integrations/generate'))
    assert generated == {'kind': 'terraform', 'spec': {'action': 'show'}}
    assert 'generated' in capsys.readouterr().out
