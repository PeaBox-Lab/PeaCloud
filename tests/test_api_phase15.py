"""API, SDK and CLI integration tests for Phase 15 enterprise identity."""

import importlib
import json
import time

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

import app.audit_chain as audit_chain
import app.auth as auth_module
import app.cost_proof as proof
import app.identity as identity
import app.tenants as tenants
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase15-api-test'
OTHER = 'phase15-other'
IDENTITY_SECRET = 'phase15-api-identity-secret-0123456789abcdef'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


def focus_payload():
    return {
        'rows': [{
            'BillingDate': '2026-01-01',
            'ResourceId': 'i-1',
            'ServiceName': 'Virtual machine',
            'BilledCost': '100',
            'EffectiveCost': '100',
            'Currency': 'USD',
        }],
        'source': {
            'name': 'phase15-api-export',
            'period_start': '2026-01-01',
            'period_end': '2026-01-30',
        },
        'cost_basis': 'billed',
        'threshold_pct': 10,
    }


def oidp_providers():
    return [{
        'name': 'acme-idp',
        'kind': 'oidc',
        'algorithm': 'HS256',
        'secret': IDENTITY_SECRET,
        'audience': 'peacloud',
        'issuer': 'https://idp.example.internal/',
        'tenant_claim': 'tenant',
        'group_claim': 'groups',
        'tenant_map': {'acme-prod': 'acme'},
        'group_role_map': {'readers': 'viewer', 'admins': 'admin'},
        'default_role': 'viewer',
    }]


def identity_token(role_group='readers', **overrides):
    claims = {
        'sub': 'alice',
        'tenant': 'acme-prod',
        'groups': [role_group],
        'idp': 'acme-idp',
        'aud': 'peacloud',
        'iss': 'https://idp.example.internal/',
        'exp': int(time.time()) + 300,
    }
    claims.update(overrides)
    return jwt.encode(claims, IDENTITY_SECRET, algorithm='HS256')


@pytest.fixture(autouse=True)
def reset_phase15(monkeypatch):
    proof.reset()
    tenants.reset()
    identity.reset()
    audit_chain.reset()
    monkeypatch.delenv(identity.PROVIDERS_ENV, raising=False)
    monkeypatch.delenv(identity.STORE_ENV, raising=False)
    monkeypatch.delenv(tenants.STORE_ENV, raising=False)
    monkeypatch.delenv(proof.STORE_ENV, raising=False)
    monkeypatch.delenv(proof.APPROVAL_ENV, raising=False)
    yield
    proof.reset()
    tenants.reset()
    identity.reset()
    audit_chain.reset()


def test_identity_provider_plan_and_verify(monkeypatch):
    monkeypatch.setenv(identity.PROVIDERS_ENV, json.dumps(oidp_providers()))
    plan = c.get('/api/identity/providers', headers=headers('viewer'))
    assert plan.status_code == 200
    assert plan.json()['providers'][0]['name'] == 'acme-idp'
    assert IDENTITY_SECRET not in plan.text

    verified = c.post('/api/identity/verify', headers=headers('viewer'), json={
        'provider': 'acme-idp', 'token': identity_token('admins'),
    })
    assert verified.status_code == 200
    assert verified.json()['role'] == 'admin'
    assert verified.json()['tenant'] == 'acme'

    missing = c.post('/api/identity/verify', headers=headers(), json={
        'provider': 'missing', 'token': identity_token(),
    })
    assert missing.status_code == 404


def test_scim_provision_requires_admin_and_is_tenant_scoped(monkeypatch):
    providers = oidp_providers()
    providers[0] = {
        'name': 'acme-scim', 'kind': 'scim',
        'tenant_map': {'acme-prod': 'acme'},
        'group_role_map': {'readers': 'viewer', 'operators': 'operator'},
        'default_role': 'viewer',
    }
    monkeypatch.setenv(identity.PROVIDERS_ENV, json.dumps(providers))
    body = {
        'provider': 'acme-scim',
        'tenant': TENANT,
        'resource': {
            'schemas': ['urn:ietf:params:scim:schemas:core:2.0:User'],
            'userName': 'alice', 'groups': ['readers'], 'tenant': TENANT,
        },
    }
    denied = c.post('/api/identity/scim/provision', headers=headers('operator'), json=body)
    assert denied.status_code == 403
    created = c.post('/api/identity/scim/provision', headers=headers('admin'), json=body)
    assert created.status_code == 200
    assert created.json()['tenant'] == TENANT
    assert len(c.get('/api/identity/users', headers=headers()).json()) == 1
    assert c.get('/api/identity/users', headers=headers('viewer', OTHER)).json() == []


def test_tenant_lifecycle_blocks_disabled_tenants_and_is_audited():
    assert c.get('/api/tenants', headers=headers('viewer')).status_code == 403
    created = c.post('/api/tenants', headers=headers('admin'), json={
        'name': OTHER, 'metadata': {'source': 'test'},
    })
    assert created.status_code == 200
    disabled = c.post(f'/api/tenants/{OTHER}/state', headers=headers('admin'), json={
        'enabled': False,
    })
    assert disabled.json()['status'] == 'disabled'
    blocked = c.get('/api/jobs', headers=headers('operator', OTHER))
    assert blocked.status_code == 403
    assert 'disabled' in blocked.json()['detail']

    export = c.get(f'/api/tenants/{OTHER}/export', headers=headers('admin'))
    assert export.status_code == 200
    assert export.json()['tenant'] == OTHER
    assert export.json()['content_hash']
    assert c.delete(f'/api/tenants/{OTHER}', headers=headers('admin')).status_code == 400
    deleted = c.delete(
        f'/api/tenants/{OTHER}?confirm=true', headers=headers('admin')
    )
    assert deleted.status_code == 200
    assert deleted.json()['status'] == 'deleted'

    entries = c.get('/api/audit/chain', headers=headers('auditor')).json()['entries']
    actions = {entry['event']['action'] for entry in entries}
    assert {'tenant_created', 'tenant_state_changed', 'tenant_deleted'} <= actions
    verified = c.post('/api/audit/chain/verify', headers=headers('auditor')).json()
    assert verified['valid'] is True


def test_migration_persistence_and_rbac_endpoints(monkeypatch, tmp_path):
    monkeypatch.setenv(proof.STORE_ENV, str(tmp_path / 'cost-proof.json'))
    plan = c.get('/api/postgres/migration-plan', headers=headers('viewer')).json()
    assert plan['applied'] is False
    assert plan['verification']['valid'] is True
    assert c.post('/api/postgres/migration/verify', headers=headers('viewer')).json()['valid'] is True

    status = c.get('/api/persistence/status', headers=headers('viewer')).json()
    assert status['stores']['cost_proof']['durable'] is True
    assert status['stores']['cost_proof']['path'].endswith('cost-proof.json')

    policies = c.get('/api/rbac/policies', headers=headers('viewer')).json()
    assert 'view:share' in policies['policies']
    decision = c.post('/api/rbac/decisions', headers=headers('viewer'), json={
        'resource': 'tenant', 'action': 'manage', 'metadata': {},
    }).json()
    assert decision['allowed'] is False


def test_cost_proof_export_and_explicit_retention(monkeypatch, tmp_path):
    path = tmp_path / 'cost-proof.json'
    clock = {'now': 1_700_000_000.0}
    monkeypatch.setattr(proof.time, 'time', lambda: clock['now'])
    monkeypatch.setenv(proof.STORE_ENV, str(path))
    created = c.post('/api/cost-proof/reconcile', headers=headers(), json=focus_payload())
    assert created.status_code == 200
    exported = c.post('/api/cost-proof/export', headers=headers()).json()
    assert exported['tenant'] == TENANT
    assert exported['reconciliations'][0]['id'] == created.json()['id']
    assert len(exported['content_hash']) == 64

    kept = c.post('/api/cost-proof/retention', headers=headers(), json={
        'retention_days': 30,
    }).json()
    assert kept['removed']['reconciliations'] == 0
    clock['now'] += 2 * 86400
    removed = c.post('/api/cost-proof/retention', headers=headers(), json={
        'retention_days': 1,
    }).json()
    assert removed['removed']['reconciliations'] == 1
    assert c.get('/api/cost-proof/reconciliations', headers=headers()).json() == []


def test_cost_proof_records_reload_from_configured_file(monkeypatch, tmp_path):
    monkeypatch.setenv(proof.STORE_ENV, str(tmp_path / 'cost-proof.json'))
    created = c.post('/api/cost-proof/reconcile', headers=headers(), json=focus_payload()).json()
    proof._reconciliations.clear()
    proof._loaded = False
    reloaded = c.get('/api/cost-proof/reconciliations', headers=headers()).json()
    assert [item['id'] for item in reloaded] == [created['id']]


def test_federated_token_maps_to_principal_in_jwt_mode(monkeypatch):
    monkeypatch.setenv('PEACLOUD_DEV_MODE', 'false')
    monkeypatch.setenv('PEACLOUD_JWT_SECRET', IDENTITY_SECRET)
    monkeypatch.setenv('PEACLOUD_JWT_ALGORITHM', 'HS256')
    monkeypatch.setenv(identity.PROVIDERS_ENV, json.dumps(oidp_providers()))
    importlib.reload(auth_module)
    try:
        token = identity_token('admins')
        listed = c.get('/api/jobs', headers={'Authorization': f'Bearer {token}'})
        assert listed.status_code == 200
        tenants_list = c.get('/api/tenants', headers={'Authorization': f'Bearer {token}'})
        assert tenants_list.status_code == 200
        assert c.get('/api/jobs', headers=headers('viewer')).status_code == 401
    finally:
        importlib.reload(auth_module)


def test_sdk_phase15_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, dict(request.url.params)))
        path = request.url.path
        if path.endswith('/identity/providers'):
            return httpx.Response(200, json={'providers': []})
        if path.endswith('/identity/verify'):
            return httpx.Response(200, json={'role': 'viewer'})
        if path.endswith('/identity/scim/provision'):
            return httpx.Response(200, json={'id': 'user-1'})
        if path.endswith('/identity/users'):
            return httpx.Response(200, json=[{'id': 'user-1'}])
        if path.endswith('/postgres/migration-plan'):
            return httpx.Response(200, json={'applied': False})
        if path.endswith('/postgres/migration/verify'):
            return httpx.Response(200, json={'valid': True})
        if path.endswith('/persistence/status'):
            return httpx.Response(200, json={'stores': {}})
        if path.endswith('/tenants') and request.method == 'GET':
            return httpx.Response(200, json=[{'name': 'acme'}])
        if path.endswith('/tenants') and request.method == 'POST':
            return httpx.Response(200, json={'name': 'acme'})
        if path.endswith('/state'):
            return httpx.Response(200, json={'status': 'disabled'})
        if path.endswith('/export'):
            return httpx.Response(200, json={'tenant': 'acme'})
        if path.endswith('/tenants/acme') and request.method == 'DELETE':
            return httpx.Response(200, json={'status': 'deleted'})
        if path.endswith('/rbac/policies'):
            return httpx.Response(200, json={'policies': {}})
        if path.endswith('/rbac/decisions'):
            return httpx.Response(200, json={'allowed': True})
        if path.endswith('/cost-proof/export'):
            return httpx.Response(200, json={'tenant': 'acme'})
        if path.endswith('/cost-proof/retention'):
            return httpx.Response(200, json={'removed': {}})
        return httpx.Response(404, json={'detail': path})

    transport = httpx.MockTransport(handler)
    with PeaCloudClient(client=httpx.Client(transport=transport)) as client:
        assert client.identity_providers()['providers'] == []
        assert client.identity_verify('acme-idp', 'token')['role'] == 'viewer'
        assert client.provision_scim('acme-scim', {'userName': 'alice'})['id'] == 'user-1'
        assert client.identity_users()[0]['id'] == 'user-1'
        assert client.postgres_migration_plan()['applied'] is False
        assert client.verify_postgres_migration()['valid'] is True
        assert client.persistence_status()['stores'] == {}
        assert client.tenants()[0]['name'] == 'acme'
        assert client.create_tenant('acme')['name'] == 'acme'
        assert client.set_tenant_state('acme', False)['status'] == 'disabled'
        assert client.export_tenant('acme')['tenant'] == 'acme'
        assert client.delete_tenant('acme', confirm=True)['status'] == 'deleted'
        assert client.rbac_policies()['policies'] == {}
        assert client.rbac_decision('view', 'read')['allowed'] is True
        assert client.export_cost_proof()['tenant'] == 'acme'
        assert client.apply_cost_proof_retention(30)['removed'] == {}

    assert ('GET', '/api/identity/providers', {}) in seen
    assert ('DELETE', '/api/tenants/acme', {'confirm': 'true'}) in seen


def test_cli_phase15_commands(monkeypatch, tmp_path, capsys):
    token_file = tmp_path / 'idp.token'
    token_file.write_text('federated-token\n', encoding='utf-8')
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, dict(request.url.params)))
        path = request.url.path
        if path.endswith('/identity/verify'):
            return httpx.Response(200, json={'role': 'viewer'})
        if path.endswith('/identity/scim/provision'):
            return httpx.Response(200, json={'id': 'user-1'})
        if path.endswith('/tenants') and request.method == 'POST':
            return httpx.Response(200, json={'name': 'acme'})
        if path.endswith('/state'):
            return httpx.Response(200, json={'status': 'disabled'})
        if path.endswith('/tenants/acme') and request.method == 'DELETE':
            return httpx.Response(200, json={'status': 'deleted'})
        if path.endswith('/rbac/decisions'):
            return httpx.Response(200, json={'allowed': True})
        if path.endswith('/cost-proof/retention'):
            return httpx.Response(200, json={'removed': {}})
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main([
        '--json', 'identity-verify', 'acme-idp', '--token-file', str(token_file),
    ]) == 0
    assert cli_main([
        '--json', 'scim-provision', 'acme-scim',
        '--resource', '{"userName":"alice","groups":["readers"]}',
    ]) == 0
    assert cli_main(['--json', 'tenant-create', 'acme', '--metadata', '{}']) == 0
    assert cli_main(['--json', 'tenant-state', 'acme', '--disable']) == 0
    assert cli_main(['--json', 'tenant-delete', 'acme', '--confirm']) == 0
    assert cli_main([
        '--json', 'rbac-decision', 'view', 'read', '--metadata', '{}',
    ]) == 0
    assert cli_main(['--json', 'cost-proof-retention', '--days', '30']) == 0
    assert 'acme' in capsys.readouterr().out
    assert ('POST', '/api/identity/verify', {}) in seen
    assert ('DELETE', '/api/tenants/acme', {'confirm': 'true'}) in seen
