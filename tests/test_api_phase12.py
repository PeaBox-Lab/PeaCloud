"""API/CLI integration tests for Phase 12 trust tiers and policy engines."""

import copy
import httpx
import pytest
from fastapi.testclient import TestClient

import app.attestation as attestation
import app.policy_bundles as policy_bundles
import app.policy_engines as policy_engines
import app.trust as trust
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase12-api-test'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


@pytest.fixture(autouse=True)
def reset_phase12(monkeypatch):
    trust.reset()
    attestation.reset()
    policy_bundles.reset()
    policy_engines.reset()
    for key in ('PEACLOUD_TRUST_KEYS', 'PEACLOUD_TRUST_AUTHORITY_URL',
                'PEACLOUD_POLICY_ENGINES'):
        monkeypatch.delenv(key, raising=False)
    yield
    policy_engines.reset()
    trust.reset()
    attestation.reset()
    policy_bundles.reset()


def register_keypair(kid='api-key'):
    pair = trust.generate_keypair(kid)
    response = c.post('/api/trust/keys', headers=headers(), json={
        'kid': kid, 'public_key_pem': pair['public_key_pem'],
    })
    assert response.status_code == 200
    return pair


def test_trust_key_endpoints():
    denied = c.post('/api/trust/keys', headers=headers('viewer'), json={
        'kid': 'k', 'public_key_pem': 'x',
    })
    assert denied.status_code == 403

    pair = register_keypair()
    listed = c.get('/api/trust/keys', headers=headers('viewer')).json()
    assert [key['kid'] for key in listed] == ['api-key']
    assert 'private' not in str(listed).lower()
    assert listed[0]['fingerprint']

    revoked = c.post('/api/trust/keys/api-key/revoke', headers=headers()).json()
    assert revoked['status'] == 'revoked'
    assert c.post(
        '/api/trust/keys/api-key/revoke', headers=headers()
    ).status_code == 403


def test_bundle_signature_flow():
    pair = register_keypair('sign-key')
    signed = c.post('/api/trust/bundles/baseline-v1/sign', headers=headers(), json={
        'kid': 'sign-key', 'private_key_pem': pair['private_key_pem'],
    })
    assert signed.status_code == 200
    token = signed.json()
    assert token['kid'] == 'sign-key'
    assert token['signature']

    verified = c.post(
        '/api/trust/bundles/baseline-v1/verify', headers=headers('viewer'),
        json={'token': token},
    ).json()
    assert verified['valid'] is True
    assert verified['tier'] == 'signed'

    tampered = copy.deepcopy(token)
    tampered['signature'] = 'AAAA'
    bad = c.post(
        '/api/trust/bundles/baseline-v1/verify', headers=headers(),
        json={'token': tampered},
    ).json()
    assert bad['valid'] is False
    assert c.post(
        '/api/trust/bundles/baseline-v1/apply', headers=headers(),
        json={'token': tampered},
    ).status_code == 400

    applied = c.post(
        '/api/trust/bundles/baseline-v1/apply', headers=headers(),
        json={'token': token},
    )
    assert applied.status_code == 200
    assert applied.json()['applied'] is True
    assert c.get(
        '/api/policy-bundles/baseline-v1', headers=headers()
    ).json()['trust'] == 'signed'

    status = c.get(
        '/api/trust/bundles/baseline-v1/status', headers=headers('viewer')
    ).json()
    assert status['tier'] == 'signed'
    assert status['signed'] is True


def test_evaluation_tier_gate(monkeypatch):
    assert c.post(
        '/api/policy-bundles/baseline-v1/evaluate', headers=headers()
    ).status_code == 200

    monkeypatch.setenv('PEACLOUD_REQUIRE_BUNDLE_TIER', 'signed')
    blocked = c.post(
        '/api/policy-bundles/baseline-v1/evaluate', headers=headers()
    )
    assert blocked.status_code == 403
    assert 'below required signed' in blocked.json()['detail']

    pair = register_keypair('gate-key')
    token = c.post('/api/trust/bundles/baseline-v1/sign', headers=headers(), json={
        'kid': 'gate-key', 'private_key_pem': pair['private_key_pem'],
    }).json()
    assert c.post(
        '/api/trust/bundles/baseline-v1/apply', headers=headers(),
        json={'token': token},
    ).status_code == 200
    assert c.post(
        '/api/policy-bundles/baseline-v1/evaluate', headers=headers()
    ).status_code == 200


def test_authority_plan_is_offline():
    plan = c.post(
        '/api/trust/authority/fetch-plan', headers=headers('viewer')
    ).json()
    assert plan['read_only'] is True
    assert plan['authority_configured'] is False
    assert 'no fetch is performed' in plan['note']


def test_engine_endpoints():
    denied = c.post('/api/policy-engines', headers=headers('viewer'), json={
        'name': 'opa', 'kind': 'opa', 'endpoint': 'https://opa.example.test',
    })
    assert denied.status_code == 403

    created = c.post('/api/policy-engines', headers=headers(), json={
        'name': 'opa-local', 'kind': 'opa',
        'endpoint': 'http://127.0.0.1:8181/v1/data',
    })
    assert created.status_code == 200
    assert created.json()['enabled'] is False

    listed = c.get('/api/policy-engines', headers=headers('viewer')).json()
    assert [engine['name'] for engine in listed] == ['opa-local']

    blocked = c.post(
        '/api/policy-engines/opa-local/evaluate', headers=headers(), json={}
    )
    assert blocked.status_code == 403

    calls = []

    def adapter(engine, tenant, resources):
        calls.append((engine.name, tenant, len(resources)))
        return {'findings': [{'message': 'external rule hit', 'severity': 'HIGH'}]}

    enabled = c.post('/api/policy-engines', headers=headers(), json={
        'name': 'opa-enabled', 'kind': 'opa',
        'endpoint': 'http://127.0.0.1:8181/v1/data', 'enabled': True,
    })
    assert enabled.status_code == 200

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setitem(policy_engines.ADAPTERS, 'opa', adapter)
    try:
        result = c.post(
            '/api/policy-engines/opa-enabled/evaluate', headers=headers(), json={}
        )
        assert result.status_code == 200
        body = result.json()
        assert body['count'] == 1
        assert body['findings'][0]['severity'] == 'high'
        assert body['read_only'] is True
        assert calls and calls[0][0] == 'opa-enabled' and calls[0][1] == TENANT
    finally:
        monkeypatch.undo()

    assert c.delete(
        '/api/policy-engines/opa-local', headers=headers()
    ).status_code == 200
    assert c.delete(
        '/api/policy-engines/opa-enabled', headers=headers()
    ).status_code == 200
    assert c.delete(
        '/api/policy-engines/opa-local', headers=headers()
    ).status_code == 404


def test_sdk_phase12_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/trust/keys') and request.method == 'GET':
            return httpx.Response(200, json=[{'kid': 'k1'}])
        if path.endswith('/trust/keys'):
            return httpx.Response(200, json={'kid': 'k1'})
        if path.endswith('/trust/keys/k1/revoke'):
            return httpx.Response(200, json={'status': 'revoked'})
        if path.endswith('/sign'):
            return httpx.Response(200, json={'signature': 'sig'})
        if path.endswith('/verify'):
            return httpx.Response(200, json={'valid': True})
        if path.endswith('/apply'):
            return httpx.Response(200, json={'applied': True})
        if path.endswith('/status'):
            return httpx.Response(200, json={'tier': 'signed'})
        if path.endswith('/trust/authority/fetch-plan'):
            return httpx.Response(200, json={'read_only': True})
        if path.endswith('/policy-engines') and request.method == 'GET':
            return httpx.Response(200, json=[{'name': 'e1'}])
        if path.endswith('/policy-engines'):
            return httpx.Response(200, json={'name': 'e1'})
        if path.endswith('/policy-engines/e1/evaluate'):
            return httpx.Response(200, json={'count': 0})
        if path.endswith('/policy-engines/e1'):
            return httpx.Response(200, json={'deleted': 'e1'})
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.trust_keys()[0]['kid'] == 'k1'
        assert client.register_trust_key('k1', 'pem')['kid'] == 'k1'
        assert client.revoke_trust_key('k1')['status'] == 'revoked'
        assert client.sign_bundle('b', 'k1', 'private')['signature'] == 'sig'
        assert client.verify_bundle_signature('b', {'signature': 'sig'})['valid'] is True
        assert client.apply_bundle_signature('b', {'signature': 'sig'})['applied'] is True
        assert client.bundle_trust_status('b')['tier'] == 'signed'
        assert client.trust_authority_plan()['read_only'] is True
        assert client.policy_engines()[0]['name'] == 'e1'
        assert client.register_policy_engine('e1', 'opa', 'https://x')['name'] == 'e1'
        assert client.evaluate_with_engine('e1')['count'] == 0
        assert client.delete_policy_engine('e1')['deleted'] == 'e1'
    assert ('POST', '/api/trust/authority/fetch-plan') in seen
    assert ('POST', '/api/policy-engines/e1/evaluate') in seen


def test_cli_phase12_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/trust/keys'):
            return httpx.Response(200, json=[{'kid': 'k1', 'status': 'active'}])
        if path.endswith('/policy-engines'):
            return httpx.Response(200, json=[{'name': 'e1', 'enabled': False}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'trust-keys']) == 0
    assert 'k1' in capsys.readouterr().out

    assert cli_main(['--json', 'engines']) == 0
    assert 'e1' in capsys.readouterr().out
