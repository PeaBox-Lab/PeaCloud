"""API/CLI integration tests for Phase 7 drift snapshots and ownership."""

import httpx
import pytest
from fastapi.testclient import TestClient

import app.inventory as inventory
import app.ownership as ownership
import app.snapshots as snapshots
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase7-api-test'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


def resource(rid, state='running', provider='AWS', tags=None):
    return {
        'id': rid, 'name': rid, 'provider': provider, 'type': 'Virtual machine',
        'region': 'ap-south-1', 'state': state, 'tenant': TENANT,
        'tags': tags or {}, 'extra': {}, 'source': 'test',
    }


@pytest.fixture(autouse=True)
def reset_phase7(monkeypatch):
    snapshots.reset()
    ownership.reset()
    monkeypatch.delenv('PEACLOUD_SNAPSHOT_FILE', raising=False)
    current = [resource('vm-1'), resource('vm-2', state='stopped')]
    monkeypatch.setattr(
        inventory, 'resource_dicts', lambda tenant: [dict(item) for item in current]
    )
    yield current
    snapshots.reset()
    ownership.reset()


def test_snapshot_create_list_get_latest_and_diff(reset_phase7):
    current = reset_phase7
    first = c.post('/api/snapshots', headers=headers(), json={'name': 'before'}).json()
    current[:] = [resource('vm-1', state='stopped'), resource('vm-3', provider='GCP')]
    second = c.post('/api/snapshots', headers=headers(), json={'name': 'after'}).json()

    listed = c.get('/api/snapshots', headers=headers()).json()
    assert len(listed) == 2
    assert c.get('/api/snapshots/latest', headers=headers()).json()['id'] == second['id']
    assert c.get(f"/api/snapshots/{first['id']}", headers=headers()).json()['name'] == 'before'
    assert c.get('/api/snapshots', headers=headers(tenant='other')).json() == []

    diff = c.post('/api/snapshots/diff', headers=headers(), json={
        'from_id': first['id'], 'to_id': second['id'],
    }).json()
    assert diff['read_only'] is True
    assert {item['id'] for item in diff['added']} == {'vm-3'}
    assert {item['id'] for item in diff['removed']} == {'vm-2'}
    changed = {item['id']: item for item in diff['changed']}
    assert changed['vm-1']['severity'] == 'high'
    assert any(change['field'] == 'state' for change in changed['vm-1']['changes'])

    latest = c.get('/api/snapshots/diff-latest', headers=headers()).json()
    assert latest['summary']['total_changes'] == diff['summary']['total_changes']


def test_ownership_and_saved_views(reset_phase7):
    current = reset_phase7
    current[:] = [
        resource('vm-1', provider='AWS', tags={'Owner': 'payments'}),
        resource('vm-2', provider='Azure', tags={'team': 'platform'}),
        resource('vm-3', provider='AWS'),
    ]
    map_result = c.get('/api/ownership', headers=headers()).json()
    assert map_result['read_only'] is True
    assert map_result['summary']['assigned'] == 2
    assert map_result['summary']['unassigned'] == 1
    assert 'payments' in map_result['owners']

    costs = c.get('/api/ownership/costs', headers=headers()).json()
    assert costs['read_only'] is True
    assert 'unallocated_usd' in costs

    denied = c.post('/api/views', headers=headers('viewer'), json={
        'name': 'aws', 'filters': {'provider': 'AWS'},
    })
    assert denied.status_code == 403

    saved = c.post('/api/views', headers=headers(), json={
        'name': 'aws', 'filters': {'provider': 'AWS'}, 'description': 'AWS only',
    })
    assert saved.status_code == 200
    assert any(view['name'] == 'aws' for view in c.get('/api/views', headers=headers()).json())

    ran = c.get('/api/views/aws/run', headers=headers()).json()
    assert ran['read_only'] is True
    assert ran['count'] == 2

    assert c.delete('/api/views/aws', headers=headers()).status_code == 200
    assert c.get('/api/views', headers=headers()).json() == []


def test_sdk_phase7_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/snapshots'):
            if request.method == 'POST':
                return httpx.Response(200, json={'id': 's1'})
            return httpx.Response(200, json=[{'id': 's1'}])
        if path.endswith('/snapshots/latest'):
            return httpx.Response(200, json={'id': 's1'})
        if path.endswith('/snapshots/diff-latest'):
            return httpx.Response(200, json={'summary': {}})
        if path.endswith('/ownership'):
            return httpx.Response(200, json={'owners': {}})
        if path.endswith('/ownership/costs'):
            return httpx.Response(200, json={'owners': {}})
        if path.endswith('/views'):
            if request.method == 'POST':
                return httpx.Response(200, json={'name': 'v1'})
            return httpx.Response(200, json=[{'name': 'v1'}])
        if path.endswith('/views/v1/run'):
            return httpx.Response(200, json={'count': 1})
        if path.endswith('/views/v1'):
            return httpx.Response(200, json={'deleted': True})
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.create_snapshot('before')['id'] == 's1'
        assert client.snapshots()[0]['id'] == 's1'
        assert client.latest_snapshot()['id'] == 's1'
        assert client.diff_latest()['summary'] == {}
        assert client.ownership_map()['owners'] == {}
        assert client.ownership_costs()['owners'] == {}
        assert client.save_view('v1', {'provider': 'AWS'})['name'] == 'v1'
        assert client.run_view('v1')['count'] == 1
        assert client.delete_view('v1')['deleted'] is True
    assert ('GET', '/api/snapshots/latest') in seen
    assert ('DELETE', '/api/views/v1') in seen


def test_cli_phase7_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/snapshots'):
            if request.method == 'POST':
                return httpx.Response(200, json={'id': 's1', 'name': 'manual'})
            return httpx.Response(200, json=[{'id': 's1'}])
        if path.endswith('/ownership'):
            return httpx.Response(200, json={'summary': {'total_resources': 1}})
        if path.endswith('/views'):
            return httpx.Response(200, json=[{'name': 'v1'}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'snapshot-create', '--name', 'manual']) == 0
    assert 's1' in capsys.readouterr().out

    assert cli_main(['--json', 'snapshots']) == 0
    assert 's1' in capsys.readouterr().out

    assert cli_main(['--json', 'ownership']) == 0
    assert 'total_resources' in capsys.readouterr().out

    assert cli_main(['--json', 'views']) == 0
    assert 'v1' in capsys.readouterr().out
