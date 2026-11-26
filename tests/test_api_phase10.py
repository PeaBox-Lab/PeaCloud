"""API/CLI integration tests for Phase 10 opt-in scheduling and alerts."""

import copy
import httpx
import pytest
from fastapi.testclient import TestClient

import app.alerts as alerts
import app.scheduler as scheduler
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase10-api-test'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


@pytest.fixture(autouse=True)
def reset_phase10(monkeypatch):
    scheduler.stop()
    scheduler.reset()
    alerts.reset()
    for key in (
        'PEACLOUD_SCHEDULER_ENABLED', 'PEACLOUD_SCHEDULE_FILE',
        'PEACLOUD_ALERT_FILE', 'PEACLOUD_ALERT_WEBHOOKS',
        'PEACLOUD_ALERT_SUPPRESSION_SECONDS',
    ):
        monkeypatch.delenv(key, raising=False)
    yield
    scheduler.stop()
    scheduler.reset()
    alerts.reset()


def test_schedule_lifecycle_and_runs(monkeypatch):
    denied = c.post('/api/schedules', headers=headers('viewer'), json={
        'kind': 'drift_check', 'interval_seconds': 60,
    })
    assert denied.status_code == 403

    created = c.post('/api/schedules', headers=headers(), json={
        'kind': 'drift_check', 'interval_seconds': 60,
        'sinks': ['log'], 'severity_threshold': 'medium',
    })
    assert created.status_code == 200
    schedule = created.json()
    assert schedule['enabled'] is True
    assert schedule['tenant'] == TENANT

    assert c.get('/api/schedules', headers=headers()).json()[0]['id'] == schedule['id']
    assert c.get(f"/api/schedules/{schedule['id']}", headers=headers()).status_code == 200
    assert c.get('/api/schedules', headers=headers(tenant='other')).json() == []

    disabled = c.post(
        f"/api/schedules/{schedule['id']}/enable",
        headers=headers(), json={'enabled': False},
    )
    assert disabled.status_code == 200
    assert disabled.json()['enabled'] is False

    deleted = c.delete(f"/api/schedules/{schedule['id']}", headers=headers())
    assert deleted.status_code == 200
    assert c.get(f"/api/schedules/{schedule['id']}", headers=headers()).status_code == 404

    monkeypatch.setattr(
        scheduler, 'process_due', lambda tenant=None, now=None: [{
            'id': 'run-1', 'status': 'success', 'summary': {'findings': 0},
        }],
    )
    tick = c.post('/api/scheduler/tick', headers=headers())
    assert tick.status_code == 200
    assert tick.json()[0]['id'] == 'run-1'


def test_scheduler_start_requires_environment(monkeypatch):
    blocked = c.post('/api/scheduler/start', headers=headers(), json={'poll_seconds': 5})
    assert blocked.status_code == 400

    monkeypatch.setenv('PEACLOUD_SCHEDULER_ENABLED', 'true')
    started = c.post('/api/scheduler/start', headers=headers(), json={'poll_seconds': 60})
    assert started.status_code == 200
    assert started.json()['running'] is True
    stopped = c.post('/api/scheduler/stop', headers=headers()).json()
    assert stopped['running'] is False


def test_alerts_endpoint_is_tenant_scoped():
    event = {
        'tenant': TENANT, 'severity': 'high', 'title': 'API test alert',
        'kind': 'drift_check', 'summary': {'findings': 1},
    }
    result = alerts.dispatch_alert(event, TENANT, sinks=['log'])
    assert result['suppressed'] is False
    listed = c.get('/api/alerts', headers=headers()).json()
    assert len(listed) >= 1
    assert c.get('/api/alerts', headers=headers(tenant='other')).json() == []

    status = c.get('/api/scheduler/status', headers=headers('viewer')).json()
    assert status['enabled_env'] is False
    assert status['running'] is False


def test_sdk_phase10_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/schedules') and request.method == 'GET':
            return httpx.Response(200, json=[{'id': 's1'}])
        if path.endswith('/schedules') and request.method == 'POST':
            return httpx.Response(200, json={'id': 's1'})
        if path.endswith('/schedules/s1/enable'):
            return httpx.Response(200, json={'id': 's1', 'enabled': True})
        if path.endswith('/schedules/s1/runs'):
            return httpx.Response(200, json=[{'id': 'r1'}])
        if path.endswith('/schedules/s1') and request.method == 'DELETE':
            return httpx.Response(200, json={'deleted': 's1'})
        if path.endswith('/schedules/s1'):
            return httpx.Response(200, json={'id': 's1'})
        if path.endswith('/scheduler/status'):
            return httpx.Response(200, json={'running': False})
        if path.endswith('/scheduler/tick'):
            return httpx.Response(200, json=[{'id': 'r1'}])
        if path.endswith('/scheduler/start') or path.endswith('/scheduler/stop'):
            return httpx.Response(200, json={'running': False})
        if path.endswith('/alerts'):
            return httpx.Response(200, json=[{'severity': 'high'}])
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.schedules()[0]['id'] == 's1'
        assert client.create_schedule('drift_check', 60)['id'] == 's1'
        assert client.schedule('s1')['id'] == 's1'
        assert client.set_schedule_enabled('s1', True)['enabled'] is True
        assert client.schedule_runs('s1')[0]['id'] == 'r1'
        assert client.scheduler_status()['running'] is False
        assert client.scheduler_tick()[0]['id'] == 'r1'
        assert client.scheduler_start()['running'] is False
        assert client.scheduler_stop()['running'] is False
        assert client.alerts()[0]['severity'] == 'high'
        assert client.delete_schedule('s1') == {'deleted': 's1'}
    assert ('POST', '/api/scheduler/tick') in seen
    assert ('GET', '/api/alerts') in seen


def test_cli_phase10_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/schedules') and request.method == 'GET':
            return httpx.Response(200, json=[{'id': 's1', 'kind': 'drift_check'}])
        if path.endswith('/scheduler/status'):
            return httpx.Response(200, json={'running': False})
        if path.endswith('/alerts'):
            return httpx.Response(200, json=[{'severity': 'high'}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'schedules']) == 0
    assert 's1' in capsys.readouterr().out

    assert cli_main(['--json', 'scheduler-status']) == 0
    assert 'running' in capsys.readouterr().out

    assert cli_main(['--json', 'alerts']) == 0
    assert 'high' in capsys.readouterr().out
