"""API, SDK and CLI integration tests for Phase 14 cost proof."""

import httpx
import pytest
from fastapi.testclient import TestClient

import app.apply as apply_module
import app.audit_chain as audit_chain
import app.cost_proof as proof
import app.rightsizing as rightsizing
from app.main import app
from pea.cli import main as cli_main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase14-api-test'


def headers(role='operator', tenant=TENANT):
    return {'X-Role': role, 'X-Tenant': tenant}


@pytest.fixture(autouse=True)
def reset_phase14(monkeypatch):
    proof.reset()
    apply_module.reset()
    rightsizing.clear(TENANT)
    audit_chain.reset()
    monkeypatch.delenv(proof.APPROVAL_ENV, raising=False)
    yield
    proof.reset()
    apply_module.reset()
    rightsizing.clear(TENANT)
    audit_chain.reset()


def focus_payload(amount='100', resource='i-1'):
    return {
        'rows': [{
            'BillingDate': '2026-01-01',
            'ResourceId': resource,
            'ServiceName': 'Virtual machine',
            'BilledCost': amount,
            'EffectiveCost': amount,
            'Currency': 'USD',
        }],
        'source': {
            'name': 'api-export',
            'period_start': '2026-01-01',
            'period_end': '2026-01-30',
        },
        'expected': {resource: float(amount)},
        'cost_basis': 'billed',
        'threshold_pct': 10.0,
    }


def seed_recommendation():
    resource = {
        'id': 'i-1', 'tenant': TENANT, 'name': 'vm-1', 'provider': 'AWS',
        'type': 'Virtual machine', 'region': 'us-east-1', 'state': 'running',
        'tags': {'owner': 'platform'},
        'extra': {'metrics': {'cpu_avg_pct': 2}},
    }
    recommendations = rightsizing.evaluate([resource], TENANT)
    return recommendations[0].to_dict()


def preview_resources():
    return [{
        'id': 'i-1', 'provider': 'aws', 'kind': 'stop', 'region': 'us-east-1',
        'tags': {'peacloud:preview': 'true', 'peacloud:owner': 'preview-1'},
    }]


def test_reconcile_endpoint_and_tenant_isolation():
    response = c.post(
        '/api/cost-proof/reconcile', headers=headers(), json=focus_payload()
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report['gate']['passed'] is True
    assert report['source']['content_sha256']

    other = c.post(
        '/api/cost-proof/reconcile', headers=headers(tenant='other-tenant'),
        json=focus_payload(),
    ).json()
    assert other['tenant'] == 'other-tenant'

    listed = c.get(
        '/api/cost-proof/reconciliations', headers=headers()
    ).json()
    assert [item['id'] for item in listed] == [report['id']]
    assert c.get(
        '/api/cost-proof/reconciliations', headers=headers(tenant='other-tenant')
    ).json()[0]['id'] == other['id']


def test_reconcile_validation_and_permissions():
    assert c.post(
        '/api/cost-proof/reconcile', headers=headers('viewer'), json=focus_payload()
    ).status_code == 200
    bad = focus_payload()
    bad['source']['period_start'] = ''
    response = c.post(
        '/api/cost-proof/reconcile', headers=headers(), json=bad
    )
    assert response.status_code == 400
    assert 'ISO dates' in response.json()['detail']


def test_rightsizing_accept_endpoint_is_plan_only():
    recommendation = seed_recommendation()
    response = c.post(
        '/api/cost-proof/rightsizing/accept', headers=headers(),
        json={'recommendation_id': recommendation['id'], 'idempotency_key': 'idem-1'},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['acceptance_only'] is True
    assert body['plan']['status'] == 'planned'
    assert body['plan']['steps'][0]['kind'] == 'tag_resource'
    assert c.get(
        '/api/apply/plans', headers=headers()
    ).json()[0]['id'] == body['plan']['id']

    assert c.post(
        '/api/cost-proof/rightsizing/accept', headers=headers('viewer'),
        json={'recommendation_id': recommendation['id'], 'idempotency_key': 'k'},
    ).status_code == 403


def test_preview_plan_verify_and_case_study_endpoints():
    plan_response = c.post(
        '/api/cost-proof/preview/plan', headers=headers(),
        json={
            'name': 'preview-1', 'resources': preview_resources(),
            'idempotency_key': 'idem-1', 'max_monthly_usd': 25.0,
            'ttl_seconds': 600,
        },
    )
    assert plan_response.status_code == 200, plan_response.text
    plan = plan_response.json()
    assert plan['proof']['status'] == 'planned'
    assert plan['plan']['status'] == 'planned'

    verified = c.post(
        '/api/cost-proof/preview/verify', headers=headers(),
        json={'proof_id': plan['proof']['id'], 'observed_states': {'i-1': 'stopped'}},
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()['passed'] is True

    report = c.post(
        '/api/cost-proof/reconcile', headers=headers(), json=focus_payload()
    ).json()
    study = c.post(
        '/api/cost-proof/case-study', headers=headers(),
        json={
            'reconciliation_id': report['id'],
            'assumptions': ['Real export from the named billing account'],
        },
    )
    assert study.status_code == 200, study.text
    assert study.json()['savings_claim_status'] == 'unclaimed'
    studies = c.get(
        '/api/cost-proof/case-studies', headers=headers()
    ).json()
    assert [item['id'] for item in studies] == [study.json()['id']]


def test_audit_chain_captures_cost_proof_actions():
    report = c.post(
        '/api/cost-proof/reconcile', headers=headers(), json=focus_payload()
    ).json()
    c.post(
        '/api/cost-proof/case-study', headers=headers(),
        json={
            'reconciliation_id': report['id'],
            'assumptions': ['Real export from the named billing account'],
        },
    )
    chain = c.get('/api/audit/chain', headers=headers('admin')).json()
    actions = {
        (entry.get('event') or {}).get('action')
        for entry in chain.get('entries', chain)
        if isinstance(entry, dict)
    }
    assert {'cost_reconciled', 'cost_case_study_published'} <= actions


def test_sdk_phase14_methods():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith('/cost-proof/reconcile'):
            return httpx.Response(200, json={'id': 'report-1', 'gate': {'passed': True}})
        if path.endswith('/cost-proof/reconciliations'):
            return httpx.Response(200, json=[{'id': 'report-1'}])
        if path.endswith('/rightsizing/accept'):
            return httpx.Response(200, json={'plan': {'id': 'plan-1'}})
        if path.endswith('/preview/plan'):
            return httpx.Response(200, json={'proof': {'id': 'proof-1'}})
        if path.endswith('/preview/verify'):
            return httpx.Response(200, json={'passed': True})
        if path.endswith('/cost-proof/case-study'):
            return httpx.Response(200, json={'id': 'study-1'})
        if path.endswith('/cost-proof/case-studies'):
            return httpx.Response(200, json=[{'id': 'study-1'}])
        return httpx.Response(200, json={})

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.reconcile_focus([], {})['id'] == 'report-1'
        assert client.reconciliations()[0]['id'] == 'report-1'
        assert client.accept_rightsizing('r1', 'idem')['plan']['id'] == 'plan-1'
        assert client.plan_preview('p', [], 'idem', 10)['proof']['id'] == 'proof-1'
        assert client.verify_preview('proof-1', {'i-1': 'stopped'})['passed'] is True
        assert client.publish_case_study('report-1', ['assumption'])['id'] == 'study-1'
        assert client.case_studies()[0]['id'] == 'study-1'
    assert ('POST', '/api/cost-proof/reconcile') in seen
    assert ('GET', '/api/cost-proof/case-studies') in seen


def test_cli_cost_gate_reads_csv_and_exits_two(monkeypatch, tmp_path, capsys):
    export = tmp_path / 'focus.csv'
    export.write_text(
        'BillingDate,ResourceId,ServiceName,BilledCost,EffectiveCost,Currency\n'
        '2026-01-01,i-1,Virtual machine,100,100,USD\n',
        encoding='utf-8',
    )
    failed = {'gate': {'passed': False, 'reasons': ['total variance 25% exceeds threshold 10%']}}

    def handler(request):
        assert request.url.path.endswith('/cost-proof/reconcile')
        return httpx.Response(200, json=failed)

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    code = cli_main([
        '--json', 'cost-reconcile', '--file', str(export), '--format', 'csv',
        '--period-start', '2026-01-01', '--period-end', '2026-01-30',
        '--max-variance', '10',
    ])
    assert code == 2
    assert 'cost gate failed' in capsys.readouterr().err


def test_cli_phase14_commands(monkeypatch, capsys):
    def handler(request):
        path = request.url.path
        if path.endswith('/cost-proof/reconciliations'):
            return httpx.Response(200, json=[{'id': 'report-1'}])
        if path.endswith('/cost-proof/case-studies'):
            return httpx.Response(200, json=[{'id': 'study-1'}])
        return httpx.Response(200, json={})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert cli_main(['--json', 'cost-reconciliations']) == 0
    assert 'report-1' in capsys.readouterr().out
    assert cli_main(['--json', 'case-studies']) == 0
    assert 'study-1' in capsys.readouterr().out


def test_evidence_pack_includes_cost_proof():
    report = c.post(
        '/api/cost-proof/reconcile', headers=headers(), json=focus_payload()
    ).json()
    pack = c.get('/api/evidence/pack', headers=headers()).json()
    section = pack['sections']['cost_proof']
    assert section['reconciliations'][0]['id'] == report['id']
    assert section['format'] == proof.FORMAT
