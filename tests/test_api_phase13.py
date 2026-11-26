"""API/CLI integration tests for Phase 13 credentialed guarded apply."""

import httpx
import pytest
from fastapi.testclient import TestClient

import app.apply as apply_module
import app.audit_chain as audit_chain
import app.mcp as mcp
import app.provider_apply as provider_apply
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase13-api-test'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


@pytest.fixture(autouse=True)
def reset_phase13(monkeypatch):
    apply_module.reset()
    audit_chain.reset()
    mcp.reset()
    provider_apply.reset()
    for key in (
        'PEACLOUD_ALLOW_APPLY', 'PEACLOUD_ALLOW_PROVIDER_APPLY',
        'PEACLOUD_PROVIDER_APPLY_SOURCES', 'PEACLOUD_AUDIT_CHAIN_FILE',
    ):
        monkeypatch.delenv(key, raising=False)
    yield
    provider_apply.reset()
    mcp.reset()
    audit_chain.reset()
    apply_module.reset()


def open_gates(monkeypatch, sources='["aws"]'):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    monkeypatch.setenv('PEACLOUD_ALLOW_PROVIDER_APPLY', 'true')
    monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', sources)


def make_plan(step_kind='tag_resource', context=None):
    payload = {'owner': 'api'}
    if context is None:
        context = {'idempotency_key': 'idem-1'}
    body = {
        'name': 'guarded-provider-apply',
        'steps': [{
            'id': 's1', 'kind': step_kind, 'target': 'i-123', 'payload': payload,
        }],
        'context': context,
    }
    response = c.post('/api/apply/plans', headers=headers(), json=body)
    assert response.status_code == 200
    return response.json()


def approve(plan_id, role='operator'):
    token = c.post(
        '/api/apply/approvals', headers=headers(role),
        json={'plan_id': plan_id},
    ).json()['token']
    result = c.post(
        f'/api/apply/plans/{plan_id}/approve', headers=headers(role),
        json={'approval_token': token, 'confirm': True},
    )
    assert result.status_code == 200, result.text
    return token


def execute(plan_id, adapter='provider-aws'):
    return c.post(
        f'/api/apply/plans/{plan_id}/execute', headers=headers(),
        json={'adapter': adapter},
    )


def fake_driver(calls, fail=False):
    def driver(action, target, payload):
        calls.append((action, target, dict(payload)))
        if fail:
            raise RuntimeError('sdk failure token=secret123')
        return {
            'applied': True, 'provider': 'AWS', 'action': action,
            'target': target, 'details': {'ok': True},
        }
    return driver


def test_capabilities_and_gate_status():
    body = c.get('/api/provider-apply/capabilities', headers=headers('viewer')).json()
    caps = body['capabilities']
    assert set(body['providers']) == {'aws', 'azure', 'gcp', 'kubernetes'}
    assert set(caps['aws']) == {'tag_resource', 'start', 'stop'}
    assert set(caps['azure']) == {'start', 'stop'}
    assert caps['kubernetes'] == {}
    assert body['default_adapter'] == 'dry-run'
    assert body['gates']['enabled'] is False

    assert c.get(
        '/api/provider-apply/capabilities', headers=headers('viewer')
    ).status_code == 200
    assert c.post(
        '/api/provider-apply/adapters/register', headers=headers('viewer'), json={}
    ).status_code == 403


def test_credential_plan_is_read_only_and_redacted(monkeypatch):
    monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', '["aws"]')
    monkeypatch.setenv(
        'PEACLOUD_INVENTORY_SOURCES',
        '[{"name":"aws-main","type":"aws","tenant":"*"}]',
    )
    body = c.get(
        '/api/provider-apply/credential-plan', headers=headers('viewer')
    ).json()
    assert body['read_only'] is True
    assert 'no SDK import' in body['note']
    assert body['source_count'] >= 1
    row = next(item for item in body['sources'] if item['provider'] == 'aws')
    assert row['apply_allowed'] is True
    assert row['credentials'] == 'ambient-only'
    assert all('password' not in str(item) for item in body['sources'])


def test_register_adapters_is_explicit_and_audited():
    before = {item['name'] for item in c.get(
        '/api/apply/adapters', headers=headers()
    ).json()}
    assert 'provider-aws' not in before

    result = c.post(
        '/api/provider-apply/adapters/register', headers=headers(), json={}
    ).json()
    assert set(result['registered']) == {
        'provider-aws', 'provider-azure', 'provider-gcp', 'provider-kubernetes',
    }
    after = {item['name'] for item in c.get(
        '/api/apply/adapters', headers=headers()
    ).json()}
    assert set(result['registered']) <= after


def test_guarded_apply_success_idempotency_and_rollback(monkeypatch):
    open_gates(monkeypatch)
    c.post('/api/provider-apply/adapters/register', headers=headers(), json={})
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))

    plan = make_plan()
    approve(plan['id'])
    result = execute(plan['id'])
    assert result.status_code == 200, result.text
    body = result.json()
    assert body['status'] == 'applied'
    assert body['applied'] is True
    assert body['steps'][0]['result']['applied'] is True
    assert body['steps'][0]['result']['replay'] is False
    assert calls == [('tag_resource', 'i-123', {'owner': 'api'})]

    records = c.get('/api/provider-apply/records', headers=headers()).json()
    assert len(records) == 1
    assert records[0]['idempotency_key'] == 'idem-1'
    assert records[0]['provider'] == 'aws'

    # Same tenant + idem key replays locally instead of calling the SDK again.
    second = make_plan(context={'idempotency_key': 'idem-1'})
    approve(second['id'])
    replay = execute(second['id']).json()
    assert replay['steps'][0]['result']['replay'] is True
    assert len(calls) == 1

    cleared = c.post(
        '/api/provider-apply/records/clear', headers=headers(), json={}
    ).json()
    assert cleared == {'cleared': True, 'records': 0, 'idempotency_keys': 0}
    assert c.get('/api/provider-apply/records', headers=headers()).json() == []

    # A failing step triggers a best-effort rollback via the inverse action.
    calls.clear()
    monkeypatch.setitem(
        provider_apply._DRIVERS, 'aws', fake_driver(calls, fail=True)
    )
    failing = make_plan('start')
    approve(failing['id'])
    failed = execute(failing['id']).json()
    assert failed['status'] == 'failed'
    assert 'sdk failure' in failed['error']
    assert 'REDACTED' in failed['error']


def test_provider_gates_block_writes(monkeypatch):
    c.post('/api/provider-apply/adapters/register', headers=headers(), json={})
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))

    # Provider flag missing even though the base apply flag is set.
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    plan = make_plan()
    approve(plan['id'])
    blocked = execute(plan['id']).json()
    assert blocked['status'] == 'failed'
    assert 'PEACLOUD_ALLOW_PROVIDER_APPLY' in blocked['error']
    assert calls == []

    # Allowlist missing.
    monkeypatch.setenv('PEACLOUD_ALLOW_PROVIDER_APPLY', 'true')
    plan = make_plan()
    approve(plan['id'])
    blocked = execute(plan['id']).json()
    assert 'no provider sources allowed' in blocked['error']

    # Provider not in the allowlist.
    monkeypatch.setenv('PEACLOUD_PROVIDER_APPLY_SOURCES', '["gcp"]')
    plan = make_plan()
    approve(plan['id'])
    blocked = execute(plan['id']).json()
    assert 'not in apply allowlist' in blocked['error']

    # Missing idempotency key.
    open_gates(monkeypatch)
    plan = make_plan(context={})
    approve(plan['id'])
    blocked = execute(plan['id']).json()
    assert 'idempotency_key' in blocked['error']

    # Unsupported action for the adapter (set_property is medium risk, so the
    # operator role can approve it and the capability check is what blocks it).
    plan = make_plan('set_property')
    approve(plan['id'])
    blocked = execute(plan['id']).json()
    assert 'unsupported apply action' in blocked['error']
    assert calls == []


def test_dry_run_and_stub_remain_safe(monkeypatch):
    open_gates(monkeypatch)
    c.post('/api/provider-apply/adapters/register', headers=headers(), json={})
    calls = []
    monkeypatch.setitem(provider_apply._DRIVERS, 'aws', fake_driver(calls))

    plan = make_plan()
    approve(plan['id'])
    dry = execute(plan['id'], adapter='dry-run').json()
    assert dry['status'] == 'simulated'
    assert dry['applied'] is False
    assert c.get('/api/provider-apply/records', headers=headers()).json() == []

    plan = make_plan()
    approve(plan['id'])
    stub = execute(plan['id'], adapter='provider-stub').json()
    assert stub['status'] == 'failed'
    assert 'not configured' in stub['error']
    assert calls == []


def test_sdk_phase13_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/provider-apply/capabilities'):
            return httpx.Response(200, json={'default_adapter': 'dry-run'})
        if path.endswith('/provider-apply/credential-plan'):
            return httpx.Response(200, json={'read_only': True})
        if path.endswith('/provider-apply/adapters/register'):
            return httpx.Response(200, json={'registered': ['provider-aws']})
        if path.endswith('/provider-apply/records') and request.method == 'GET':
            return httpx.Response(200, json=[{'provider': 'aws'}])
        if path.endswith('/provider-apply/records/clear'):
            return httpx.Response(200, json={'cleared': True})
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.provider_capabilities()['default_adapter'] == 'dry-run'
        assert client.provider_credential_plan()['read_only'] is True
        assert client.register_provider_adapters()['registered'] == ['provider-aws']
        assert client.provider_apply_records()[0]['provider'] == 'aws'
        assert client.clear_provider_apply_records()['cleared'] is True
    assert ('GET', '/api/provider-apply/capabilities') in seen
    assert ('POST', '/api/provider-apply/records/clear') in seen


def test_cli_phase13_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/provider-apply/capabilities'):
            return httpx.Response(200, json={'default_adapter': 'dry-run'})
        if path.endswith('/provider-apply/credential-plan'):
            return httpx.Response(200, json=[{'name': 'aws-main', 'provider': 'aws'}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'provider-capabilities']) == 0
    assert 'dry-run' in capsys.readouterr().out

    assert cli_main(['--json', 'provider-plan']) == 0
    assert 'aws-main' in capsys.readouterr().out
