import importlib
import time

import jwt
from fastapi.testclient import TestClient

from app import auth as auth_module
from app.main import app

c = TestClient(app)


def test_no_headers_is_unauthorized_in_dev_mode():
    assert c.get('/api/jobs').status_code == 401
    assert c.get('/api/audit').status_code == 401
    assert c.post('/api/jobs/diagnostic').status_code == 401


def test_unknown_role_rejected(dev_headers):
    resp = c.get('/api/jobs', headers=dev_headers('superuser', 'auth-unknown-role'))
    assert resp.status_code == 403


def test_viewer_can_read_but_not_enqueue(dev_headers):
    tenant = 'auth-viewer'
    assert c.get('/api/jobs', headers=dev_headers('viewer', tenant)).status_code == 200
    resp = c.post('/api/jobs/diagnostic', headers=dev_headers('viewer', tenant))
    assert resp.status_code == 403


def test_auditor_can_read_audit(dev_headers):
    tenant = 'auth-audit'
    created = c.post('/api/jobs/diagnostic', headers=dev_headers('operator', tenant))
    assert created.status_code == 200

    resp = c.get('/api/audit', headers=dev_headers('auditor', tenant))
    assert resp.status_code == 200
    entries = [e for e in resp.json() if e['resource'] == created.json()['id']]
    assert entries
    assert entries[0]['user'] == f'dev:operator@{tenant}'
    assert entries[0]['tenant'] == tenant


def test_audit_is_tenant_scoped(dev_headers):
    own_tenant = 'auth-audit-scope-a'
    other_tenant = 'auth-audit-scope-b'
    created = c.post('/api/jobs/diagnostic', headers=dev_headers('operator', own_tenant))
    assert created.status_code == 200

    other_view = c.get('/api/audit', headers=dev_headers('auditor', other_tenant))
    assert other_view.status_code == 200
    assert all(e.get('tenant') != own_tenant for e in other_view.json())

    own_view = c.get('/api/audit', headers=dev_headers('auditor', own_tenant))
    assert own_view.status_code == 200
    assert any(e['resource'] == created.json()['id'] for e in own_view.json())


def test_jwt_mode_accepts_valid_token_and_rejects_invalid(monkeypatch):
    secret = 'unit-test-jwt-secret-0123456789abcdef'
    monkeypatch.setenv('PEACLOUD_DEV_MODE', 'false')
    monkeypatch.setenv('PEACLOUD_JWT_SECRET', secret)
    monkeypatch.setenv('PEACLOUD_JWT_ALGORITHM', 'HS256')
    importlib.reload(auth_module)

    def make_token(signing_secret=secret, **overrides):
        claims = {
            'sub': 'alice',
            'role': 'operator',
            'tenant': 'jwt-tenant',
            'exp': int(time.time()) + 300,
        }
        claims.update(overrides)
        return jwt.encode(claims, signing_secret, algorithm='HS256')

    try:
        valid = make_token()
        created = c.post('/api/jobs/diagnostic', headers={'Authorization': f'Bearer {valid}'})
        assert created.status_code == 200

        auditor_token = make_token(sub='auditor-user', role='auditor')
        audited = c.get('/api/audit', headers={'Authorization': f'Bearer {auditor_token}'})
        assert audited.status_code == 200
        entries = [e for e in audited.json() if e['resource'] == created.json()['id']]
        assert entries
        assert entries[0]['user'] == 'alice'
        assert entries[0]['tenant'] == 'jwt-tenant'

        bad_signature = make_token(signing_secret='wrong-jwt-secret-0123456789abcdef')
        assert c.get('/api/jobs', headers={'Authorization': f'Bearer {bad_signature}'}).status_code == 401

        expired = make_token(exp=int(time.time()) - 10)
        assert c.get('/api/jobs', headers={'Authorization': f'Bearer {expired}'}).status_code == 401

        assert c.get('/api/jobs').status_code == 401
        assert c.get('/api/jobs', headers={'X-Role': 'operator', 'X-Tenant': 'jwt-tenant'}).status_code == 401
    finally:
        importlib.reload(auth_module)
