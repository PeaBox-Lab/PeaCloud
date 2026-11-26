"""Tests for the guarded, offline plan -> approve -> apply pipeline."""

import hashlib
import json

import pytest

from app import apply, mcp
from app.auth import (
    ADMIN_PERMISSIONS,
    OPERATOR_PERMISSIONS,
    VIEWER_PERMISSIONS,
    Principal,
)
from app.apply import (
    STEP_KINDS,
    AdapterError,
    ApplyApprovalRequired,
    ApplyError,
    PlanNotFound,
    Step,
)

TENANT = 'apply-tenant'
OTHER_TENANT = 'apply-other'

PERMISSIONS = {
    'viewer': VIEWER_PERMISSIONS,
    'operator': OPERATOR_PERMISSIONS,
    'admin': ADMIN_PERMISSIONS,
}


def principal(role='operator', *, tenant=TENANT, subject='user@example.com', permissions=None):
    """Build a principal with explicit permissions (no implicit defaults)."""
    return Principal(
        subject=subject,
        role=role,
        tenant=tenant,
        permissions=frozenset(PERMISSIONS[role] if permissions is None else permissions),
    )


def make_step(step_id='s1', kind='tag_resource', target='vm-1', payload=None, **extra):
    definition = {
        'id': step_id,
        'kind': kind,
        'target': target,
        'payload': {} if payload is None else payload,
    }
    definition.update(extra)
    return definition


@pytest.fixture(autouse=True)
def isolated_apply(monkeypatch):
    """Reset global state and keep the mutating-adapter gate off by default."""
    monkeypatch.delenv('PEACLOUD_ALLOW_APPLY', raising=False)
    apply.reset()
    yield
    apply.reset()
    monkeypatch.delenv('PEACLOUD_ALLOW_APPLY', raising=False)


def approved_plan(steps=None, *, name='change', role='operator', permissions=None, context=None):
    who = principal(role, permissions=permissions)
    plan = apply.create_plan(
        TENANT, name, [make_step()] if steps is None else steps, context=context
    )
    token = apply.issue_apply_token(plan.id, who)['token']
    apply.approve_plan(plan.id, who, token, confirm=True)
    return plan, who


# ---------------------------------------------------------------------------
# Validation, objects and fingerprints
# ---------------------------------------------------------------------------

def test_step_kinds_are_allowlisted_with_expected_risk():
    assert STEP_KINDS == {
        'tag_resource': 'low',
        'set_property': 'medium',
        'start': 'medium',
        'stop': 'medium',
        'resize': 'high',
        'scale': 'high',
        'delete': 'critical',
    }


def test_step_derives_risk_and_serializes_detached_dicts():
    step = Step(id='s1', kind='stop', target='vm-1', payload={'force': True})
    assert step.risk == 'medium'
    data = step.to_dict()
    assert data == {
        'id': 's1',
        'kind': 'stop',
        'target': 'vm-1',
        'payload': {'force': True},
        'risk': 'medium',
        'reversible': True,
        'rollback_payload': {},
    }
    data['payload']['force'] = False
    assert step.payload == {'force': True}

    unknown = Step(id='s2', kind='not-allowed', target='vm-2', payload={})
    assert unknown.risk == ''


def test_create_plan_validates_inputs_and_rejects_unknown_kinds():
    valid = make_step()
    with pytest.raises(ApplyError, match='tenant'):
        apply.create_plan('', 'name', [valid])
    with pytest.raises(ApplyError, match='name'):
        apply.create_plan(TENANT, '  ', [valid])
    with pytest.raises(ApplyError, match='non-empty list'):
        apply.create_plan(TENANT, 'name', [])
    with pytest.raises(ApplyError, match='must be a dict or Step'):
        apply.create_plan(TENANT, 'name', ['nope'])
    with pytest.raises(ApplyError, match='id'):
        apply.create_plan(TENANT, 'name', [make_step(id='')])
    with pytest.raises(ApplyError, match='unknown step kind'):
        apply.create_plan(TENANT, 'name', [make_step(kind='execute_shell')])
    with pytest.raises(ApplyError, match='target'):
        apply.create_plan(TENANT, 'name', [make_step(target='')])
    with pytest.raises(ApplyError, match='payload'):
        apply.create_plan(TENANT, 'name', [make_step(payload='not-a-dict')])
    with pytest.raises(ApplyError, match='context'):
        apply.create_plan(TENANT, 'name', [valid], context=[])

    plan = apply.create_plan(TENANT, 'name', [valid], context={'reason': 'idle'})
    assert isinstance(plan.id, str) and len(plan.id) == 32
    assert plan.tenant == TENANT
    assert plan.status == 'planned'
    assert plan.result is None and plan.approval is None
    assert plan.steps[0].risk == 'low'
    assert plan.context == {'reason': 'idle'}
    assert plan.created_at > 0

    data = plan.to_dict()
    assert set(data) == {
        'id', 'tenant', 'name', 'steps', 'context', 'created_at',
        'status', 'result', 'approval',
    }
    data['context']['reason'] = 'changed'
    assert plan.context == {'reason': 'idle'}


def test_plan_fingerprint_is_canonical_and_bound_to_content():
    steps = [make_step()]
    first = apply.create_plan(TENANT, 'change', steps, context={'b': 2, 'a': 1})
    second = apply.create_plan(TENANT, 'change', steps, context={'a': 1, 'b': 2})
    assert first.id != second.id
    assert apply.plan_fingerprint(first) == apply.plan_fingerprint(second)

    expected = hashlib.sha256(json.dumps({
        'name': first.name,
        'steps': [step.to_dict() for step in first.steps],
        'tenant': first.tenant,
        'context': first.context,
    }, sort_keys=True, separators=(',', ':'), default=str).encode('utf-8')).hexdigest()
    assert apply.plan_fingerprint(first) == expected

    first.steps[0].payload['tag'] = 'tampered'
    assert apply.plan_fingerprint(first) != expected


# ---------------------------------------------------------------------------
# Store and tenant isolation
# ---------------------------------------------------------------------------

def test_tenant_isolation_for_get_status_and_list():
    mine = apply.create_plan(TENANT, 'mine', [make_step()])
    theirs = apply.create_plan(OTHER_TENANT, 'theirs', [make_step(step_id='other')])

    assert apply.apply_store.get(mine.id, TENANT) is mine
    assert apply.apply_store.get(mine.id, OTHER_TENANT) is None
    assert apply.plan_status(mine.id, TENANT)['name'] == 'mine'
    with pytest.raises(PlanNotFound):
        apply.plan_status(mine.id, OTHER_TENANT)
    with pytest.raises(PlanNotFound):
        apply.plan_status(theirs.id, TENANT)
    assert apply.apply_store.get(theirs.id, TENANT) is None

    assert [item['id'] for item in apply.list_plans(TENANT)] == [mine.id]
    assert [item['id'] for item in apply.list_plans(OTHER_TENANT)] == [theirs.id]
    assert apply.list_plans('unknown-tenant') == []


# ---------------------------------------------------------------------------
# Approval gate
# ---------------------------------------------------------------------------

def test_approval_requires_token_permission_and_confirm():
    who = principal()
    plan = apply.create_plan(TENANT, 'change', [make_step()])
    metadata = apply.issue_apply_token(plan.id, who)
    assert set(metadata) >= {'token', 'tool', 'arguments_hash', 'tenant', 'subject', 'expires_at'}
    assert metadata['tool'] == 'apply_plan' and metadata['tenant'] == TENANT
    token = metadata['token']
    assert isinstance(token, str) and len(token) == 64

    with pytest.raises(ApplyApprovalRequired) as required:
        apply.approve_plan(plan.id, who, None, confirm=True)
    assert required.value.requirements['tool'] == 'apply_plan'
    assert 'arguments_hash' in required.value.requirements

    viewer = principal('viewer')
    with pytest.raises(ApplyError, match='job:create'):
        apply.approve_plan(plan.id, viewer, token, confirm=True)

    with pytest.raises(ApplyError, match='confirm=true'):
        apply.approve_plan(plan.id, who, token, confirm=False)

    approved = apply.approve_plan(plan.id, who, token, confirm=True)
    assert approved['status'] == 'approved'
    assert approved['approval']['subject'] == who.subject
    assert approved['approval']['token_hash'] == hashlib.sha256(
        token.encode('utf-8')
    ).hexdigest()
    assert apply.plan_status(plan.id, TENANT)['status'] == 'approved'

    with pytest.raises(ApplyError, match='not awaiting approval'):
        apply.approve_plan(plan.id, who, token, confirm=True)


def test_tampered_steps_wrong_tenant_and_wrong_subject_are_rejected():
    who = principal()
    plan = apply.create_plan(TENANT, 'change', [make_step()])
    token = apply.issue_apply_token(plan.id, who)['token']

    plan.steps[0].payload['region'] = 'us-east-1'
    with pytest.raises(ApplyApprovalRequired, match='arguments'):
        apply.approve_plan(plan.id, who, token, confirm=True)
    del plan.steps[0].payload['region']

    with pytest.raises(PlanNotFound):
        apply.issue_apply_token(plan.id, principal(tenant=OTHER_TENANT))
    with pytest.raises(PlanNotFound):
        apply.approve_plan(plan.id, principal(tenant=OTHER_TENANT), token, confirm=True)
    with pytest.raises(ApplyApprovalRequired, match='different principal'):
        apply.approve_plan(plan.id, principal(subject='someone@example.com'), token, confirm=True)


def test_high_and_critical_steps_require_admin():
    plan = apply.create_plan(TENANT, 'resize', [make_step(kind='resize')])
    who = principal()
    token = apply.issue_apply_token(plan.id, who)['token']
    with pytest.raises(ApplyError, match='admin'):
        apply.approve_plan(plan.id, who, token, confirm=True)

    delegated = principal(permissions=OPERATOR_PERMISSIONS | frozenset({'admin:apply'}))
    delegated_token = apply.issue_apply_token(plan.id, delegated)['token']
    assert apply.approve_plan(plan.id, delegated, delegated_token, confirm=True)['status'] == 'approved'

    critical = apply.create_plan(TENANT, 'delete', [make_step(kind='delete')])
    admin = principal('admin')
    admin_token = apply.issue_apply_token(critical.id, admin)['token']
    assert apply.approve_plan(critical.id, admin, admin_token, confirm=True)['status'] == 'approved'

    low = apply.create_plan(TENANT, 'tag', [make_step(kind='tag_resource')])
    low_token = apply.issue_apply_token(low.id, who)['token']
    assert apply.approve_plan(low.id, who, low_token, confirm=True)['status'] == 'approved'


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def test_dry_run_is_default_does_not_mutate_and_logs():
    plan, who = approved_plan()
    events = []
    result = apply.execute_plan(
        plan.id,
        who,
        log_event=lambda **kwargs: events.append(kwargs),
    )
    assert result['plan_id'] == plan.id
    assert result['tenant'] == TENANT
    assert result['name'] == 'change'
    assert result['adapter'] == 'dry-run'
    assert result['mutating'] is False
    assert result['applied'] is False
    assert result['status'] == 'simulated'
    assert result['error'] is None
    assert result['rollbacks'] == []
    assert result['fingerprint'] == apply.plan_fingerprint(plan)
    assert len(result['steps']) == 1
    assert result['steps'][0]['applied'] is False
    assert result['steps'][0]['preview']['simulated'] is True
    assert result['steps'][0]['result']['applied'] is False

    assert apply.plan_status(plan.id, TENANT)['status'] == 'simulated'
    assert apply.apply_store.get(plan.id, TENANT).result == result
    assert apply.adapter_registry.get('local-log').records() == []
    assert events == [{
        'user': who.subject,
        'action': 'apply_plan_executed',
        'resource': plan.id,
        'details': {'status': 'simulated', 'adapter': 'dry-run', 'mutating': False},
        'tenant': TENANT,
    }]


def test_execute_requires_an_approved_plan_and_known_adapter():
    who = principal()
    plan = apply.create_plan(TENANT, 'change', [make_step()])
    with pytest.raises(ApplyError, match='not approved'):
        apply.execute_plan(plan.id, who)
    with pytest.raises(PlanNotFound):
        apply.execute_plan('missing', who)

    approved, who = approved_plan()
    with pytest.raises(AdapterError, match='unknown adapter'):
        apply.execute_plan(approved.id, who, adapter_name='nope')


def test_local_log_adapter_applies_and_records(monkeypatch):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    steps = [make_step(), make_step(step_id='s2', kind='set_property', target='vm-2')]
    plan, who = approved_plan(steps)
    result = apply.execute_plan(plan.id, who, adapter_name='local-log')

    assert result['status'] == 'applied'
    assert result['mutating'] is True
    assert result['applied'] is True
    assert result['error'] is None
    assert [item['id'] for item in result['steps']] == ['s1', 's2']
    assert all(item['applied'] for item in result['steps'])
    assert apply.plan_status(plan.id, TENANT)['status'] == 'applied'

    records = apply.adapter_registry.get('local-log').records()
    assert [record['operation'] for record in records] == ['apply', 'apply']
    assert records[0]['step']['id'] == 's1'
    assert records[0]['tenant'] == TENANT
    assert records[0]['payload'] == {}
    assert all(record['step']['kind'] for record in records)

    apply.adapter_registry.get('local-log').clear()
    assert apply.adapter_registry.get('local-log').records() == []


def test_failed_step_rolls_back_earlier_applied_steps_in_reverse(monkeypatch):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', '1')

    class FailingAdapter(apply.LocalLogAdapter):
        name = 'failing-log'

        def apply(self, step, tenant, context):
            if step.id == 's2':
                raise AdapterError('boom')
            return super().apply(step, tenant, context)

    apply.adapter_registry.register(FailingAdapter())
    steps = [make_step(), make_step(step_id='s2', kind='stop', target='vm-2')]
    plan, who = approved_plan(steps)
    result = apply.execute_plan(plan.id, who, adapter_name='failing-log')

    assert result['status'] == 'failed'
    assert result['error'] == 'boom'
    assert len(result['steps']) == 2
    assert result['steps'][1]['applied'] is False
    assert result['steps'][1]['error'] == 'boom'
    assert [item['step_id'] for item in result['rollbacks']] == ['s1']
    assert result['rollbacks'][0]['status'] == 'rolled_back'

    stored = apply.plan_status(plan.id, TENANT)
    assert stored['status'] == 'failed'
    assert stored['result'] == result
    records = apply.adapter_registry.get('local-log').records()
    assert [record['operation'] for record in records] == ['apply', 'rollback']
    assert records[-1]['step_id'] == 's1'
    assert records[-1]['rolled_back'] is True


def test_provider_stub_previews_but_refuses_mutations(monkeypatch):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'yes')
    adapter = apply.adapter_registry.get('provider-stub')
    step = Step(id='s1', kind='delete', target='vm-1', payload={})
    assert adapter.preview(step, TENANT, {})['plan']['operation'] == 'delete'
    with pytest.raises(AdapterError, match='provider apply is not configured in this build'):
        adapter.apply(step, TENANT, {})
    with pytest.raises(AdapterError, match='provider apply is not configured in this build'):
        adapter.rollback(step, TENANT, {})

    plan, who = approved_plan([make_step(kind='delete')], role='admin')
    result = apply.execute_plan(plan.id, who, adapter_name='provider-stub')
    assert result['status'] == 'failed'
    assert 'provider apply is not configured in this build' in result['error']
    assert result['steps'][0]['applied'] is False


@pytest.mark.parametrize('value', ['', 'false', 'maybe'])
def test_mutating_adapters_require_explicit_opt_in(monkeypatch, value):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', value)
    plan, who = approved_plan()
    with pytest.raises(AdapterError, match='PEACLOUD_ALLOW_APPLY=true'):
        apply.execute_plan(plan.id, who, adapter_name='local-log')
    assert apply.plan_status(plan.id, TENANT)['status'] == 'approved'
    assert apply.adapter_registry.get('local-log').records() == []


# ---------------------------------------------------------------------------
# Registry and reset
# ---------------------------------------------------------------------------

def test_adapter_registry_register_replace_list_and_reset():
    listed = apply.adapter_registry.list_adapters()
    assert {item['name'] for item in listed} == {'dry-run', 'local-log', 'provider-stub'}
    assert all(set(item) == {'name', 'mutating'} for item in listed)
    assert all(not callable(value) for item in listed for value in item.values())
    assert [item for item in listed if item['name'] == 'dry-run'][0]['mutating'] is False
    assert [item for item in listed if item['name'] == 'local-log'][0]['mutating'] is True

    custom = apply.DryRunAdapter()
    custom.name = 'custom'
    assert apply.adapter_registry.register(custom) is custom
    with pytest.raises(AdapterError, match='already registered'):
        apply.adapter_registry.register(custom)
    replacement = apply.DryRunAdapter()
    replacement.name = 'custom'
    assert apply.adapter_registry.register(replacement, replace=True) is replacement
    assert apply.adapter_registry.get('custom') is replacement
    assert 'custom' in [item['name'] for item in apply.adapter_registry.list_adapters()]


def test_reset_clears_plans_approvals_adapters_and_log_records(monkeypatch):
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'true')
    plan, who = approved_plan()
    apply.execute_plan(plan.id, who, adapter_name='local-log')
    standalone_token = mcp.issue_approval_token(
        'apply_plan', {'plan_id': plan.id}, who
    )['token']
    custom = apply.DryRunAdapter()
    custom.name = 'temporary'
    apply.adapter_registry.register(custom)
    assert apply.adapter_registry.get('local-log').records()

    apply.reset()

    assert apply.list_plans(TENANT) == []
    with pytest.raises(PlanNotFound):
        apply.plan_status(plan.id, TENANT)
    assert apply.adapter_registry.get('temporary') is None
    assert apply.adapter_registry.get('local-log').records() == []
    with pytest.raises(mcp.ApprovalRequired, match='not recognized'):
        mcp.verify_approval_token(
            standalone_token, 'apply_plan', {'plan_id': plan.id}, who
        )
