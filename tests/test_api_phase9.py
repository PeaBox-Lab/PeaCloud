"""API/CLI integration tests for Phase 9 attestation and evidence packs."""

import copy
import httpx
import pytest
from fastapi.testclient import TestClient

import app.attestation as attestation
import app.audit_chain as audit_chain
import app.drift_rules as drift_rules
import app.evidence as evidence
import app.inventory as inventory
import app.ownership as ownership
import app.policy_bundles as policy_bundles
import app.snapshots as snapshots
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase9-api-test'
SECRET = 'phase9-test-secret'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


@pytest.fixture(autouse=True)
def reset_phase9(monkeypatch):
    for module in (
        attestation, audit_chain, drift_rules, evidence, ownership,
        policy_bundles, snapshots,
    ):
        module.reset()
    monkeypatch.setenv('PEACLOUD_APPROVAL_SECRET', SECRET)
    monkeypatch.delenv('PEACLOUD_REQUIRE_ATTESTED_BUNDLES', raising=False)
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
    for module in (
        attestation, audit_chain, drift_rules, evidence, ownership,
        policy_bundles, snapshots,
    ):
        module.reset()


def attest_baseline():
    response = c.post('/api/policy-bundles/baseline-v1/attest', headers=headers())
    assert response.status_code == 200
    return response.json()


def test_bundle_attestation_flow():
    denied = c.post('/api/policy-bundles/baseline-v1/attest', headers=headers('viewer'))
    assert denied.status_code == 403

    token = attest_baseline()
    assert token['tier'] == 'attested'
    assert token['bundle'] == 'baseline-v1'
    assert token['signature']

    verified = c.post(
        '/api/policy-bundles/baseline-v1/verify-attestation',
        headers=headers('viewer'), json={'token': token},
    ).json()
    assert verified['valid'] is True
    assert verified['tier'] == 'attested'

    applied = c.post(
        '/api/policy-bundles/baseline-v1/apply-attestation',
        headers=headers(), json={'token': token},
    )
    assert applied.status_code == 200
    assert applied.json()['applied'] is True
    assert c.get('/api/policy-bundles/baseline-v1', headers=headers()).json()['trust'] == 'attested'

    tampered = copy.deepcopy(token)
    tampered['signature'] = '0' * 64
    bad = c.post(
        '/api/policy-bundles/baseline-v1/verify-attestation',
        headers=headers(), json={'token': tampered},
    ).json()
    assert bad['valid'] is False
    assert c.post(
        '/api/policy-bundles/baseline-v1/apply-attestation',
        headers=headers(), json={'token': tampered},
    ).status_code == 400


def test_attestation_enforcement_gate(monkeypatch):
    monkeypatch.setenv('PEACLOUD_REQUIRE_ATTESTED_BUNDLES', 'true')
    blocked = c.post('/api/policy-bundles/baseline-v1/evaluate', headers=headers())
    assert blocked.status_code == 403

    token = attest_baseline()
    assert c.post(
        '/api/policy-bundles/baseline-v1/apply-attestation',
        headers=headers(), json={'token': token},
    ).status_code == 200
    allowed = c.post('/api/policy-bundles/baseline-v1/evaluate', headers=headers())
    assert allowed.status_code == 200
    assert allowed.json()['read_only'] is True


def test_evidence_pack_build_and_verify():
    pack = c.get('/api/evidence/pack', headers=headers()).json()
    assert pack['format'] == 'peacloud-evidence-pack-v1'
    assert pack['tenant'] == TENANT
    assert pack['read_only'] is True
    assert pack['attestation']['tier'] == 'attested'
    assert set(pack['sections']) == {
        'audit_chain', 'policy_bundles', 'drift_rules',
        'snapshots', 'drift_check', 'ownership', 'cost_proof',
    }
    assert c.get('/api/evidence/pack', headers=headers(tenant='other')).json()['tenant'] == 'other'

    verified = c.post('/api/evidence/verify', headers=headers('viewer'), json=pack).json()
    assert verified['valid'] is True
    assert verified['checks']['signature'] is True

    tampered = copy.deepcopy(pack)
    tampered['sections']['ownership']['read_only'] = False
    bad = c.post('/api/evidence/verify', headers=headers(), json=tampered).json()
    assert bad['valid'] is False
    assert bad['checks']['content_hash'] is False

    malformed = c.post('/api/evidence/verify', headers=headers(), json={'format': 'wrong'}).json()
    assert malformed['valid'] is False
    assert malformed['checks']['format'] is False


def test_sdk_phase9_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/attest'):
            return httpx.Response(200, json={'bundle': 'b1', 'tier': 'attested', 'signature': 'abc'})
        if path.endswith('/apply-attestation'):
            return httpx.Response(200, json={'applied': True, 'bundle': 'b1'})
        if path.endswith('/verify-attestation'):
            return httpx.Response(200, json={'valid': True})
        if path.endswith('/evidence/pack'):
            return httpx.Response(200, json={'format': 'peacloud-evidence-pack-v1', 'content_hash': 'h'})
        if path.endswith('/evidence/verify'):
            return httpx.Response(200, json={'valid': True})
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.attest_policy_bundle('b1')['tier'] == 'attested'
        assert client.apply_policy_bundle_attestation('b1', {'signature': 'abc'})['applied'] is True
        assert client.verify_policy_bundle_attestation('b1', {'signature': 'abc'})['valid'] is True
        assert client.evidence_pack()['content_hash'] == 'h'
        assert client.verify_evidence_pack({'format': 'x'})['valid'] is True
    assert ('POST', '/api/policy-bundles/b1/apply-attestation') in seen
    assert ('POST', '/api/evidence/verify') in seen


def test_cli_phase9_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/attest'):
            return httpx.Response(200, json={'tier': 'attested'})
        if path.endswith('/evidence/pack'):
            return httpx.Response(200, json={'format': 'peacloud-evidence-pack-v1'})
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'bundle-attest', 'baseline-v1']) == 0
    assert 'attested' in capsys.readouterr().out

    assert cli_main(['--json', 'evidence-pack']) == 0
    assert 'peacloud-evidence-pack-v1' in capsys.readouterr().out
