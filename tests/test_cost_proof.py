"""Unit tests for Phase 14 cost reconciliation and delivery proof."""

import pytest

import app.apply as apply_module
import app.cost_proof as proof
import app.rightsizing as rightsizing


TENANT = 'cost-proof-unit'


@pytest.fixture(autouse=True)
def isolated_proof(monkeypatch):
    proof.reset()
    rightsizing.clear(TENANT)
    apply_module.reset()
    monkeypatch.delenv(proof.APPROVAL_ENV, raising=False)
    yield
    proof.reset()
    rightsizing.clear(TENANT)
    apply_module.reset()


def source(days=30, currency=''):
    return {
        'name': 'billing-export',
        'period_start': '2026-01-01',
        'period_end': f'2026-01-{days:02d}',
        'currency': currency,
    }


def rows(amount='100', resource='i-1', currency='USD'):
    return [{
        'BillingDate': '2026-01-01',
        'ResourceId': resource,
        'ServiceName': 'Virtual machine',
        'BilledCost': amount,
        'EffectiveCost': amount,
        'Currency': currency,
    }]


def seed_recommendation(provider='AWS'):
    resource = {
        'id': 'i-1',
        'tenant': TENANT,
        'name': 'vm-1',
        'provider': provider,
        'type': 'Virtual machine',
        'region': 'us-east-1',
        'state': 'running',
        'tags': {'owner': 'platform'},
        'extra': {'metrics': {'cpu_avg_pct': 2}},
    }
    recommendations = rightsizing.evaluate([resource], TENANT)
    rightsizing.recommendation_store.add_many(TENANT, recommendations)
    return recommendations[0].to_dict()


def preview_resource(kind='stop', provider='aws', tags=None):
    return {
        'id': 'i-1',
        'provider': provider,
        'kind': kind,
        'region': 'us-east-1',
        'tags': tags if tags is not None else {
            'peacloud:preview': 'true', 'peacloud:owner': 'preview-1',
        },
    }


def test_parse_focus_validates_rows():
    assert proof.parse_focus(rows())[0]['ResourceId'] == 'i-1'
    assert proof.parse_focus({'rows': rows()})
    with pytest.raises(proof.CostProofError, match='at least one row'):
        proof.parse_focus([])
    with pytest.raises(proof.CostProofError, match='mapping'):
        proof.parse_focus(['bad'])
    with pytest.raises(proof.CostProofError, match='cost column'):
        proof.parse_focus([{'ResourceId': 'i-1'}])
    with pytest.raises(proof.CostProofError, match='exceeds'):
        proof.parse_focus([rows()[0]] * (proof.MAX_ROWS + 1))


def test_reconcile_with_operator_expected_is_passing():
    report = proof.reconcile_focus(
        TENANT, rows('100'), source(30), expected={'i-1': 100.0},
    )
    assert report['tenant'] == TENANT
    assert report['period']['days'] == 30
    assert report['period']['factor'] == pytest.approx(1.0)
    assert report['expected']['source'] == 'operator-supplied'
    assert report['totals'] == {
        'actual_usd': 100.0,
        'expected_usd': 100.0,
        'variance_usd': 0.0,
        'variance_pct': 0.0,
    }
    assert report['gate']['passed'] is True
    assert report['evidence']['attestation'] is None
    assert report['read_only'] is True


def test_reconcile_prorates_expected_to_export_period():
    report = proof.reconcile_focus(
        TENANT, rows('50'), source(15), expected={'i-1': 100.0},
    )
    assert report['period']['factor'] == pytest.approx(0.5)
    assert report['totals']['expected_usd'] == pytest.approx(50.0)
    assert report['totals']['variance_usd'] == 0.0


def test_reconcile_uses_effective_cost_basis():
    report = proof.reconcile_focus(
        TENANT, rows('100'), source(30),
        cost_basis='effective', expected={'i-1': 90.0},
    )
    assert report['cost_basis'] == 'effective'
    assert report['totals']['actual_usd'] == 100.0
    assert report['totals']['variance_pct'] == pytest.approx(11.1111)


def test_reconcile_gate_fails_on_variance_and_unmatched():
    report = proof.reconcile_focus(
        TENANT, rows('200'), source(30), expected={'i-1': 100.0},
    )
    assert report['gate']['passed'] is False
    assert any('exceeds threshold' in item for item in report['gate']['reasons'])

    unmatched = proof.reconcile_focus(TENANT, rows(), source(30), expected={})
    assert unmatched['gate']['unmatched_resources'] == ['i-1']
    assert unmatched['gate']['passed'] is False


def test_reconcile_rejects_non_finite_threshold():
    with pytest.raises(proof.CostProofError, match='finite'):
        proof.reconcile_focus(
            TENANT, rows(), source(30), expected={'i-1': 100},
            threshold_pct=float('nan'),
        )


def test_reconcile_uses_rate_card_when_expected_missing():
    report = proof.reconcile_focus(TENANT, rows(), source(30))
    assert report['expected']['source'] == 'rightsizing-rate-card'
    assert 'not a cloud price list' in report['expected']['note']


def test_reconcile_requires_period_and_valid_currency():
    no_period = source()
    no_period['period_start'] = ''
    with pytest.raises(proof.CostProofError, match='ISO dates'):
        proof.reconcile_focus(TENANT, rows(), no_period, expected={'i-1': 100})

    bad_order = source()
    bad_order['period_end'] = '2025-12-31'
    with pytest.raises(proof.CostProofError, match='on or after'):
        proof.reconcile_focus(TENANT, rows(), bad_order, expected={'i-1': 100})

    mixed = rows() + rows('20', 'i-2', 'EUR')
    with pytest.raises(proof.CostProofError, match='mixes currencies'):
        proof.reconcile_focus(
            TENANT, mixed, source(30), expected={'i-1': 100, 'i-2': 20},
        )

    with pytest.raises(proof.CostProofError, match='does not match'):
        proof.reconcile_focus(
            TENANT, rows(), source(30, currency='EUR'), expected={'i-1': 100},
        )
    with pytest.raises(proof.CostProofError, match='does not match'):
        proof.reconcile_focus(
            TENANT, rows(currency='EUR'), source(30, currency='USD'),
            expected={'i-1': 100},
        )


def test_reconcile_attests_when_secret_configured(monkeypatch):
    monkeypatch.setenv(proof.APPROVAL_ENV, 'unit-secret')
    report = proof.reconcile_focus(
        TENANT, rows(), source(30), expected={'i-1': 100.0},
    )
    assert len(report['evidence']['attestation']) == 64
    assert 'not a signed software release' in report['evidence']['attestation_note']


def test_reconciliation_storage_is_tenant_scoped():
    proof.reconcile_focus(TENANT, rows(), source(30), expected={'i-1': 100})
    proof.reconcile_focus('other-tenant', rows(), source(30), expected={'i-1': 100})
    assert len(proof.reconciliations(TENANT)) == 1
    assert len(proof.reconciliations('other-tenant')) == 1
    with pytest.raises(proof.CostProofError, match='not found'):
        proof.get_reconciliation(TENANT, 'missing')


def test_accept_rightsizing_creates_plan_only():
    recommendation = seed_recommendation()
    result = proof.accept_rightsizing(TENANT, recommendation['id'], 'idem-1')
    plan = result['plan']
    assert result['acceptance_only'] is True
    assert result['resize_execution_supported'] is False
    assert plan['status'] == 'planned'
    assert plan['steps'][0]['kind'] == 'tag_resource'
    assert plan['steps'][0]['payload']['action'] == 'tag_resource'
    assert plan['context']['idempotency_key'] == 'idem-1'
    assert any('approve' in item.lower() for item in result['next_steps'])
    assert any('blocked' in item.lower() for item in result['next_steps'])
    assert apply_module.apply_store.get(plan['id'], TENANT).status == 'planned'


def test_accept_rightsizing_rejects_unsupported_provider():
    recommendation = seed_recommendation('Azure')
    with pytest.raises(proof.CostProofError) as exc:
        proof.accept_rightsizing(TENANT, recommendation['id'], 'idem-1')
    assert exc.value.status == 403


def test_accept_rightsizing_requires_recommendation_and_key():
    with pytest.raises(proof.CostProofError, match='recommendation_id'):
        proof.accept_rightsizing(TENANT, '', 'idem-1')
    with pytest.raises(proof.CostProofError, match='idempotency_key'):
        proof.accept_rightsizing(TENANT, 'unknown', '')
    with pytest.raises(proof.CostProofError, match='not found'):
        proof.accept_rightsizing(TENANT, 'unknown', 'idem-1')


def test_preview_plan_validates_guardrails():
    result = proof.plan_preview(
        TENANT, 'preview-1', [preview_resource()], 'idem-1', 25.0,
    )
    assert result['proof']['status'] == 'planned'
    assert result['plan']['status'] == 'planned'
    assert result['proof']['guardrails']['max_monthly_usd'] == 25.0
    assert result['proof']['guardrails']['ttl_seconds'] == 600
    assert result['plan']['steps'][0]['payload']['action'] == 'stop'

    with pytest.raises(proof.CostProofError, match='idempotency_key'):
        proof.plan_preview(TENANT, 'p', [preview_resource()], '', 25)
    with pytest.raises(proof.CostProofError, match='positive'):
        proof.plan_preview(TENANT, 'p', [preview_resource()], 'k', 0)
    with pytest.raises(proof.CostProofError, match='ttl_seconds'):
        proof.plan_preview(TENANT, 'p', [preview_resource()], 'k', 25, 601)


def test_preview_plan_rejects_unsupported_actions_and_tags():
    with pytest.raises(proof.CostProofError, match='unsupported preview action'):
        proof.plan_preview(
            TENANT, 'p', [preview_resource(kind='delete')], 'k', 25,
        )
    with pytest.raises(proof.CostProofError, match='unsupported preview action'):
        proof.plan_preview(
            TENANT, 'p', [preview_resource(provider='kubernetes')], 'k', 25,
        )
    with pytest.raises(proof.CostProofError, match='required tag'):
        proof.plan_preview(
            TENANT, 'p', [preview_resource(tags={})], 'k', 25,
        )


def test_preview_verify_passes_for_stopped_resources():
    plan = proof.plan_preview(
        TENANT, 'preview-1', [preview_resource()], 'idem-1', 25.0,
    )
    proof_id = plan['proof']['id']
    verified = proof.verify_preview(TENANT, proof_id, {'i-1': 'stopped'})
    assert verified['passed'] is True
    assert verified['status'] == 'verified'
    assert verified['teardown_verified'] is True
    assert verified['delivered_in_time'] is True
    assert verified['duration_seconds'] >= 0
    assert verified['evidence']['content_hash']


def test_preview_verify_fails_for_running_and_late():
    plan = proof.plan_preview(
        TENANT, 'preview-1', [preview_resource()], 'idem-1', 25.0,
    )
    proof_id = plan['proof']['id']
    running = proof.verify_preview(TENANT, proof_id, {'i-1': 'running'})
    assert running['passed'] is False
    assert running['teardown_verified'] is False

    with proof._lock:
        proof._previews[TENANT][0]['started_at'] -= proof.PREVIEW_MAX_SECONDS + 1
    late = proof.verify_preview(TENANT, proof_id, {'i-1': 'absent'})
    assert late['delivered_in_time'] is False
    assert late['status'] == 'failed'


def test_preview_verify_requires_all_observed_states():
    plan = proof.plan_preview(
        TENANT, 'preview-1', [preview_resource()], 'idem-1', 25.0,
    )
    with pytest.raises(proof.CostProofError, match='no observed state'):
        proof.verify_preview(TENANT, plan['proof']['id'], {})
    with pytest.raises(proof.CostProofError, match='mapping'):
        proof.verify_preview(TENANT, plan['proof']['id'], [])
    with pytest.raises(proof.CostProofError, match='not found'):
        proof.verify_preview(TENANT, 'missing', {'i-1': 'stopped'})


def test_case_study_requires_real_report_and_assumptions():
    with pytest.raises(proof.CostProofError, match='not found'):
        proof.build_case_study(TENANT, 'missing', ['assumption'])
    report = proof.reconcile_focus(
        TENANT, rows(), source(30), expected={'i-1': 100},
    )
    with pytest.raises(proof.CostProofError, match='assumption'):
        proof.build_case_study(TENANT, report['id'], [])
    study = proof.build_case_study(TENANT, report['id'], ['Real export from billing'])
    assert study['savings_claim_status'] == 'unclaimed'
    assert study['verified_savings_usd'] is None
    assert study['inputs']['source']['content_sha256'] == report['source']['content_sha256']
    assert study['evidence']['content_hash']


def test_case_study_accepts_operator_verified_savings():
    report = proof.reconcile_focus(
        TENANT, rows(), source(30), expected={'i-1': 100},
    )
    study = proof.build_case_study(
        TENANT, report['id'], ['Real export'], verified_savings_usd=12.5,
    )
    assert study['savings_claim_status'] == 'verified-by-operator'
    assert study['verified_savings_usd'] == 12.5
    assert len(proof.case_studies(TENANT)) == 1


def test_evidence_snapshot_is_redacted_and_detached():
    proof.reconcile_focus(
        TENANT, rows(), source(30), expected={'i-1': 100},
    )
    snapshot = proof.evidence_snapshot(TENANT)
    assert snapshot['format'] == proof.FORMAT
    assert snapshot['reconciliations'][0]['tenant'] == TENANT
    snapshot['reconciliations'][0]['totals']['actual_usd'] = 999
    assert proof.reconciliations(TENANT)[0]['totals']['actual_usd'] == 100.0


def test_redaction_removes_secret_shaped_keys():
    redacted = proof._redact({'access_key': 'x', 'idempotency_key': 'ok', 'nested': {'token': 'y'}})
    assert redacted['access_key'] == '[redacted]'
    assert redacted['idempotency_key'] == 'ok'
    assert redacted['nested']['token'] == '[redacted]'


def test_reset_clears_all_proof_state():
    report = proof.reconcile_focus(TENANT, rows(), source(30), expected={'i-1': 100})
    proof.build_case_study(TENANT, report['id'], ['Real export'])
    proof.reset()
    assert proof.reconciliations(TENANT) == []
    assert proof.case_studies(TENANT) == []
    assert proof.previews(TENANT) == []
