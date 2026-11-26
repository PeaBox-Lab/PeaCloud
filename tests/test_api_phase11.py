"""API/CLI integration tests for Phase 11 resource context and view sharing."""

import httpx
import pytest
from fastapi.testclient import TestClient

import app.discovery as discovery
import app.inventory as inventory
import app.ownership as ownership
import app.relationships as relationships
import app.view_sharing as view_sharing
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase11-api-test'


def headers(role='operator', tenant=TENANT, subject='alice'):
    return {
        'X-Role': role, 'X-Tenant': tenant, 'X-Subject': subject,
    }


RESOURCES = [
    {
        'id': 'vm-1', 'name': 'web', 'provider': 'AWS', 'type': 'VM',
        'region': 'ap-south-1', 'state': 'running', 'tenant': TENANT,
        'tags': {'depends_on': 'db-1', 'parent': 'vpc-1'}, 'extra': {},
        'source': 'test',
    },
    {
        'id': 'db-1', 'name': 'database', 'provider': 'AWS', 'type': 'DB',
        'region': 'ap-south-1', 'state': 'running', 'tenant': TENANT,
        'tags': {}, 'extra': {'owner_ref': 'web'}, 'source': 'test',
    },
    {
        'id': 'vpc-1', 'name': 'network', 'provider': 'AWS', 'type': 'VPC',
        'region': 'ap-south-1', 'state': 'available', 'tenant': TENANT,
        'tags': {}, 'extra': {}, 'source': 'test',
    },
]


@pytest.fixture(autouse=True)
def reset_phase11(monkeypatch):
    ownership.reset()
    view_sharing.reset()
    discovery.reset()
    relationships.reset()
    monkeypatch.delenv('PEACLOUD_DISCOVERY_SOURCES', raising=False)
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        dict(resource, tenant=tenant) for resource in RESOURCES
    ])
    yield
    ownership.reset()
    view_sharing.reset()
    discovery.reset()
    relationships.reset()


def test_relationship_endpoints():
    graph = c.get('/api/relationships', headers=headers('viewer')).json()
    assert graph['tenant'] == TENANT
    assert graph['heuristic'] is True
    assert graph['read_only'] is True
    assert graph['node_count'] == 3
    assert graph['edge_count'] >= 3
    assert {edge['kind'] for edge in graph['edges']} >= {'depends_on', 'parent', 'owner_ref'}
    assert len(graph['cycles']) >= 1

    neighbors = c.get(
        '/api/relationships/neighbors/vm-1', headers=headers('viewer')
    ).json()
    assert neighbors['resource'] == 'vm-1'
    assert {'db-1', 'vpc-1'} <= {
        item['id'] for item in neighbors['neighbors']
    }

    paths = c.get(
        '/api/relationships/paths',
        headers=headers('viewer'),
        params={'source': 'vm-1', 'target': 'database'},
    )
    assert paths.status_code == 200
    assert any('db-1' in path for path in paths.json())

    assert c.get(
        '/api/relationships/paths', headers=headers(),
        params={'source': 'vm-1', 'target': 'vpc-1', 'max_depth': 0},
    ).status_code == 400
    assert c.get(
        '/api/relationships/neighbors/missing', headers=headers()
    ).status_code == 404
    assert c.get('/api/relationships/cycles', headers=headers()).json() == graph['cycles']


def test_discovery_endpoints():
    denied = c.post('/api/discovery/sources', headers=headers('viewer'), json={
        'name': 'aws-main', 'kind': 'aws', 'scope': {'account': '123456789012'},
    })
    assert denied.status_code == 403

    created = c.post('/api/discovery/sources', headers=headers(), json={
        'name': 'aws-main', 'kind': 'aws', 'scope': {'account': '123456789012'},
    })
    assert created.status_code == 200
    assert created.json()['valid'] is True

    listed = c.get('/api/discovery/sources', headers=headers('viewer')).json()
    assert [source['name'] for source in listed] == ['aws-main']
    assert c.get(
        '/api/discovery/sources', headers=headers(tenant='other')
    ).json() == []

    plan = c.post('/api/discovery/plan', headers=headers('viewer')).json()
    assert plan['tenant'] == TENANT
    assert plan['source_count'] == 1
    assert plan['read_only'] is True
    assert 'no provider is queried' in plan['note']

    assert c.delete(
        '/api/discovery/sources/aws-main', headers=headers()
    ).status_code == 200
    assert c.delete(
        '/api/discovery/sources/aws-main', headers=headers()
    ).status_code == 404


def test_view_sharing_endpoints():
    saved = c.post('/api/views', headers=headers(), json={
        'name': 'web-tier', 'filters': {'provider': 'AWS'},
    })
    assert saved.status_code == 200

    claimed = c.post('/api/views/web-tier/claim', headers=headers()).json()
    assert claimed['owner'] == 'alice'
    assert claimed['can_write'] is True

    private = c.post('/api/views/web-tier/share', headers=headers(), json={
        'visibility': 'private', 'shared_with': [],
    })
    assert private.status_code == 200
    assert private.json()['visibility'] == 'private'
    assert c.get(
        '/api/views/web-tier/run', headers=headers('viewer', subject='bob')
    ).status_code == 403
    assert c.get(
        '/api/views/web-tier/run', headers=headers('viewer', subject='alice')
    ).status_code == 200

    shared = c.post('/api/views/web-tier/share', headers=headers(), json={
        'visibility': 'shared', 'shared_with': ['viewer'],
    })
    assert shared.status_code == 200
    assert c.get(
        '/api/views/web-tier/run', headers=headers('viewer', subject='bob')
    ).status_code == 200
    assert c.get(
        '/api/views/web-tier/run', headers=headers('operator', subject='bob')
    ).status_code == 403

    visible = c.get('/api/views', headers=headers('viewer', subject='bob')).json()
    assert visible[0]['name'] == 'web-tier'
    assert visible[0]['shared_with'] == ['viewer']

    access = c.get(
        '/api/views/web-tier/access', headers=headers('viewer', subject='bob')
    ).json()
    assert access['can_read'] is True
    assert access['can_write'] is False

    assert c.delete(
        '/api/views/web-tier', headers=headers('operator', subject='bob')
    ).status_code == 403
    assert c.delete(
        '/api/views/web-tier', headers=headers('admin', subject='bob')
    ).status_code == 200


def test_sdk_phase11_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/relationships'):
            return httpx.Response(200, json={'heuristic': True, 'edges': []})
        if path.endswith('/relationships/cycles'):
            return httpx.Response(200, json=[])
        if '/relationships/neighbors/' in path:
            return httpx.Response(200, json={'neighbors': []})
        if path.endswith('/relationships/paths'):
            return httpx.Response(200, json=[['a', 'b']])
        if path.endswith('/discovery/sources') and request.method == 'GET':
            return httpx.Response(200, json=[{'name': 's1'}])
        if path.endswith('/discovery/sources') and request.method == 'POST':
            return httpx.Response(200, json={'name': 's1', 'valid': True})
        if path.endswith('/discovery/plan'):
            return httpx.Response(200, json={'read_only': True})
        if path.endswith('/views/v1/access'):
            return httpx.Response(200, json={'visibility': 'shared'})
        if path.endswith('/views/v1/share'):
            return httpx.Response(200, json={'visibility': 'shared'})
        if path.endswith('/views/v1/claim'):
            return httpx.Response(200, json={'owner': 'alice'})
        if path.endswith('/discovery/sources/s1'):
            return httpx.Response(200, json={'deleted': 's1'})
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.relationship_graph()['heuristic'] is True
        assert client.relationship_neighbors('a')['neighbors'] == []
        assert client.relationship_paths('a', 'b') == [['a', 'b']]
        assert client.relationship_cycles() == []
        assert client.discovery_sources()[0]['name'] == 's1'
        assert client.create_discovery_source('s1', 'aws', account='123')['valid'] is True
        assert client.delete_discovery_source('s1')['deleted'] == 's1'
        assert client.discovery_plan()['read_only'] is True
        assert client.view_access('v1')['visibility'] == 'shared'
        assert client.share_view('v1', 'shared', ['viewer'])['visibility'] == 'shared'
        assert client.claim_view('v1')['owner'] == 'alice'
    assert ('GET', '/api/relationships/paths') in seen
    assert ('POST', '/api/views/v1/share') in seen


def test_cli_phase11_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/relationships'):
            return httpx.Response(200, json={'heuristic': True, 'node_count': 3})
        if path.endswith('/discovery/sources') and request.method == 'GET':
            return httpx.Response(200, json=[{'name': 's1', 'kind': 'aws'}])
        if path.endswith('/views/v1/access'):
            return httpx.Response(200, json={'visibility': 'tenant'})
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'relationships']) == 0
    assert 'heuristic' in capsys.readouterr().out

    assert cli_main(['--json', 'discovery-sources']) == 0
    assert 's1' in capsys.readouterr().out

    assert cli_main(['--json', 'view-access', 'v1']) == 0
    assert 'tenant' in capsys.readouterr().out
