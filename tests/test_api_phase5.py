"""API/CLI integration tests for Phase 5 governed AI/ecosystem capabilities."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main
import app.marketplace as marketplace
import app.mcp as mcp
import app.runbooks as runbooks
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase5-api-test'


def headers(role='operator'):
    return {'X-Role': role, 'X-Tenant': TENANT}


@pytest.fixture(autouse=True)
def reset_phase5(monkeypatch):
    mcp.reset()
    runbooks.reset()
    marketplace.clear()
    monkeypatch.delenv('PEACLOUD_APPROVAL_SECRET', raising=False)
    yield
    mcp.reset()
    runbooks.reset()
    marketplace.clear()


def test_mcp_tools_and_read_only_call():
    tools = c.get('/api/mcp/tools', headers=headers()).json()
    names = {tool['name'] for tool in tools}
    assert {'inventory_list', 'query_inventory', 'cost_summary', 'create_workflow'} <= names
    assert all('handler' not in tool for tool in tools)

    result = c.post(
        '/api/mcp/call',
        headers=headers(),
        json={'tool': 'inventory_list', 'arguments': {}},
    )
    assert result.status_code == 200
    data = result.json()
    assert data['tool'] == 'inventory_list'
    assert data['read_only'] is True
    assert isinstance(data['result'], dict)

    denied = c.post(
        '/api/mcp/call',
        headers=headers('viewer'),
        json={'tool': 'create_workflow', 'arguments': {}},
    )
    assert denied.status_code == 403


def test_mcp_create_workflow_requires_approval_token():
    arguments = {
        'name': 'agent-plan',
        'steps': [{
            'id': 'validate', 'kind': 'diagnostic', 'payload': {'reason': 'agent-plan'}
        }],
        'context': {'source': 'mcp'},
    }
    blocked = c.post(
        '/api/mcp/call',
        headers=headers(),
        json={'tool': 'create_workflow', 'arguments': arguments},
    )
    assert blocked.status_code == 428
    assert blocked.json()['detail']['requirements']['tool'] == 'create_workflow'

    token = c.post(
        '/api/mcp/approvals',
        headers=headers(),
        json={'tool': 'create_workflow', 'arguments': arguments},
    ).json()['token']
    allowed = c.post(
        '/api/mcp/call',
        headers=headers(),
        json={
            'tool': 'create_workflow',
            'arguments': arguments,
            'approval_token': token,
        },
    )
    assert allowed.status_code == 200
    workflow = allowed.json()['result']
    assert workflow['name'] == 'agent-plan'
    assert workflow['tenant'] == TENANT


def test_ask_endpoint_is_deterministic_and_rejects_sql():
    answer = c.post(
        '/api/ask',
        headers=headers(),
        json={'question': 'how many resources do we have?'},
    )
    assert answer.status_code == 200
    data = answer.json()
    assert data['intent'] == 'inventory_count'
    assert data['tenant'] == TENANT
    assert data['read_only'] is True
    assert data['sources']

    unsafe = c.post(
        '/api/ask',
        headers=headers(),
        json={'question': 'SELECT * FROM resources; DROP TABLE resources'},
    ).json()
    assert unsafe['data']['safe'] is False
    assert unsafe['intent'] == 'unknown'


def test_runbooks_and_proposal_are_unexecuted():
    catalog = c.get('/api/runbooks', headers=headers()).json()
    assert {'idle-resource', 'untagged-resource', 'cost-anomaly', 'rightsizing'} <= {
        item['name'] for item in catalog
    }

    proposal = c.post(
        '/api/runbooks/propose',
        headers=headers(),
        json={'evidence': {'rule': 'idle', 'resource_id': 'vm-1'}},
    )
    assert proposal.status_code == 200
    data = proposal.json()
    assert data['approval_required'] is True
    assert data['executed'] is False
    assert data['tenant'] == TENANT
    assert any(step.get('approval_required') for step in data['workflow']['steps'])
    assert any(step.get('rollback_kind') for step in data['workflow']['steps'])


def test_marketplace_modes_and_sbom():
    plugins = c.get('/api/marketplace', headers=headers()).json()
    assert 'demo-header-plugin' in {item['name'] for item in plugins}

    plan = c.post(
        '/api/marketplace/install-plan',
        headers=headers(),
        json={'name': 'demo-header-plugin'},
    ).json()
    assert plan['executed'] is False
    assert plan['tenant'] == TENANT
    assert plan['approval_required'] is True

    modes = c.get('/api/deployment-modes', headers=headers()).json()
    by_name = {item['name']: item for item in modes}
    assert by_name['local']['deployment_ready'] is True
    assert by_name['hosted']['deployment_ready'] is False

    rendered = c.get('/api/deployment-modes/byoc', headers=headers()).json()
    assert rendered['tenant'] == TENANT
    assert rendered['gaps']

    bom = c.get('/api/sbom', headers=headers()).json()
    assert bom['bomFormat'] == 'CycloneDX'
    assert bom['metadata']['component']['name'] == 'peacloud'
    assert isinstance(bom['components'], list)


def test_sdk_phase5_methods():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        path = request.url.path
        if path.endswith('/mcp/tools'):
            return httpx.Response(200, json=[{'name': 'inventory_list'}])
        if path.endswith('/runbooks'):
            return httpx.Response(200, json=[{'name': 'idle-resource'}])
        if path.endswith('/marketplace'):
            return httpx.Response(200, json=[{'name': 'demo-header-plugin'}])
        if path.endswith('/deployment-modes'):
            return httpx.Response(200, json=[{'name': 'local'}])
        if path.endswith('/sbom'):
            return httpx.Response(200, json={'components': []})
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.mcp_tools()[0]['name'] == 'inventory_list'
        assert client.runbooks()[0]['name'] == 'idle-resource'
        assert client.marketplace()[0]['name'] == 'demo-header-plugin'
        assert client.deployment_modes()[0]['name'] == 'local'
        assert client.sbom() == {'components': []}
    assert '/api/mcp/tools' in seen
    assert '/api/sbom' in seen


def test_cli_phase5_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/ask'):
            body = json.loads(request.content)
            return httpx.Response(200, json={'answer': f'echo:{body["question"]}'})
        if path.endswith('/mcp/tools'):
            return httpx.Response(200, json=[{'name': 'inventory_list'}])
        if path.endswith('/marketplace'):
            return httpx.Response(200, json=[{'name': 'demo-header-plugin'}])
        if path.endswith('/deployment-modes'):
            return httpx.Response(200, json=[{'name': 'local'}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'ask', 'what', 'did', 'we', 'spend']) == 0
    assert 'echo:what did we spend' in capsys.readouterr().out

    assert cli_main(['--json', 'mcp-tools']) == 0
    assert 'inventory_list' in capsys.readouterr().out

    assert cli_main(['--json', 'marketplace']) == 0
    assert 'demo-header-plugin' in capsys.readouterr().out

    assert cli_main(['--json', 'modes']) == 0
    assert 'local' in capsys.readouterr().out
