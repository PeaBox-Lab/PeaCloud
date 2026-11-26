"""Tests for the policy engine and its built-in rules."""

import json

import pytest

import app.policy as policy
from app.policy import (
    Finding,
    Rule,
    evaluate_resources,
    finding_store,
    list_rules,
    register_rule,
    rules,
    unregister_rule,
)
from app.policy.builtin import BUILTIN_RULES, register_builtin_rules

TENANT = 'acme'

BUILTIN_SEVERITIES = {
    'untagged': 'medium',
    'publicly_accessible': 'critical',
    'idle': 'low',
    'stale': 'low',
    'unowned': 'high',
    'unknown_state': 'info',
}

TAG_ACTION = {
    'action': 'tag_resource',
    'tags': {'owner': 'unassigned', 'environment': 'unknown'},
    'requires_approval': True,
}
RESTRICT_ACTION = {'action': 'restrict_access', 'requires_approval': True}
STOP_ACTION = {'action': 'stop_resource', 'requires_approval': True}
REVIEW_ACTION = {'action': 'review_or_delete', 'requires_approval': True}
OWNER_ACTION = {'action': 'assign_owner', 'requires_approval': True}


def make_resource(**overrides):
    """Build a normalized resource with sensible defaults."""

    resource = {
        'id': 'vm-1',
        'name': 'vm-1',
        'provider': 'aws',
        'type': 'vm',
        'region': 'us-east-1',
        'state': 'running',
        'tenant': TENANT,
        'tags': {},
        'extra': {},
        'source': 'test',
    }
    resource.update(overrides)
    return resource


def findings_for(resource, tenant=TENANT):
    return evaluate_resources([resource], tenant)


def matched_rules(findings):
    return {finding.rule for finding in findings}


@pytest.fixture(autouse=True)
def isolated_policy():
    """Snapshot the registry and clear the store around every test."""

    saved = dict(rules)
    rules.clear()
    finding_store.clear()
    register_builtin_rules()
    yield
    rules.clear()
    rules.update(saved)
    finding_store.clear()


# ---------------------------------------------------------------------------
# Finding / registry basics
# ---------------------------------------------------------------------------

def test_finding_to_dict_is_json_friendly_and_copied():
    finding = Finding(
        id='acme:x:vm-1',
        tenant='acme',
        rule='x',
        severity='high',
        resource_id='vm-1',
        resource_name='vm-1',
        message='something failed',
        proposed_action={'action': 'stop_resource'},
        evidence={'tags': {'owner': 'alice'}},
        created_at=123.5,
    )
    data = finding.to_dict()
    assert set(data) == {
        'id', 'tenant', 'rule', 'severity', 'resource_id', 'resource_name',
        'message', 'proposed_action', 'evidence', 'created_at',
    }
    assert data['created_at'] == 123.5
    json.dumps(data)

    data['evidence']['tags']['owner'] = 'bob'
    data['proposed_action']['action'] = 'changed'
    assert finding.evidence['tags']['owner'] == 'alice'
    assert finding.proposed_action['action'] == 'stop_resource'


def test_list_rules_shape_and_idempotent_registration():
    register_builtin_rules()
    catalog = list_rules()
    assert [item['name'] for item in catalog] == sorted(BUILTIN_SEVERITIES)
    for item in catalog:
        assert set(item) == {'name', 'description', 'severity', 'enabled'}
        assert isinstance(item['description'], str) and item['description']
        assert item['severity'] == BUILTIN_SEVERITIES[item['name']]
        assert item['enabled'] is True
    json.dumps(catalog)


def test_unregister_rule():
    removed = unregister_rule('idle')
    assert isinstance(removed, Rule) and removed.name == 'idle'
    assert 'idle' not in {item['name'] for item in list_rules()}
    assert unregister_rule('idle') is None


# ---------------------------------------------------------------------------
# Built-in rules: positive and negative cases
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('rule_name,overrides,action', [
    ('untagged', {'tags': {'owner': 'alice'}}, TAG_ACTION),
    ('untagged', {'tags': None}, TAG_ACTION),
    ('publicly_accessible', {'extra': {'public': True}}, RESTRICT_ACTION),
    ('publicly_accessible', {'tags': {'public': 'true'}}, RESTRICT_ACTION),
    ('publicly_accessible', {'extra': {'visibility': 'public'}}, RESTRICT_ACTION),
    ('idle', {'extra': {'metrics': {'cpu_avg_pct': 2}}}, STOP_ACTION),
    ('idle', {'extra': {'metrics': {'requests_24h': 0}}}, STOP_ACTION),
    ('stale', {'extra': {'last_used_days': 120}}, REVIEW_ACTION),
    ('unowned', {'extra': {'owner': ''}}, OWNER_ACTION),
    ('unknown_state', {'state': 'paused'}, None),
    ('unknown_state', {'state': None}, None),
])
def test_builtin_rule_positive(rule_name, overrides, action):
    findings = findings_for(make_resource(**overrides))
    matches = [finding for finding in findings if finding.rule == rule_name]
    assert len(matches) == 1
    finding = matches[0]
    assert finding.severity == BUILTIN_SEVERITIES[rule_name]
    assert finding.proposed_action == action
    assert finding.message
    assert finding.tenant == TENANT
    assert finding.id == f'{TENANT}:{rule_name}:vm-1'


@pytest.mark.parametrize('rule_name,overrides', [
    ('untagged', {'tags': {'owner': 'alice', 'environment': 'prod'}}),
    ('publicly_accessible', {
        'tags': {'public': 'false'},
        'extra': {'public': False, 'visibility': 'private'},
    }),
    ('idle', {'extra': {'metrics': {'cpu_avg_pct': 42, 'requests_24h': 5}}}),
    ('idle', {'extra': {}}),
    ('stale', {'extra': {'last_used_days': 10}}),
    ('stale', {'extra': {}}),
    ('unowned', {'tags': {'owner': 'alice', 'environment': 'prod'},
                 'extra': {'owner': 'alice'}}),
    ('unknown_state', {'state': 'running'}),
    ('unknown_state', {'state': 'STOPPED'}),
])
def test_builtin_rule_negative(rule_name, overrides):
    assert rule_name not in matched_rules(findings_for(make_resource(**overrides)))


def test_finding_carries_resource_context():
    resource = make_resource(
        extra={'public': True},
        tags={'owner': 'alice', 'environment': 'prod'},
    )
    finding = next(
        item for item in findings_for(resource)
        if item.rule == 'publicly_accessible'
    )
    assert finding.resource_id == 'vm-1'
    assert finding.resource_name == 'vm-1'
    assert finding.evidence['provider'] == 'aws'
    assert finding.evidence['type'] == 'vm'
    assert finding.evidence['region'] == 'us-east-1'
    assert finding.evidence['state'] == 'running'
    assert finding.evidence['tags'] == resource['tags']
    assert isinstance(finding.created_at, float)


def test_remediations_never_mutate_the_resource():
    resource = make_resource(tags={'public': 'true'}, extra={'public': True})
    before = json.dumps(resource, sort_keys=True)
    suggestions = [item.proposed_action for item in findings_for(resource)]
    assert all(item.get('requires_approval') is True for item in suggestions if item)
    assert json.dumps(resource, sort_keys=True) == before


# ---------------------------------------------------------------------------
# Scan behaviour
# ---------------------------------------------------------------------------

def test_tenant_filtering_and_store_scope():
    resources = [
        make_resource(id='vm-acme', tenant='acme', extra={'public': True}),
        make_resource(id='vm-other', tenant='other', extra={'public': True}),
    ]
    findings = evaluate_resources(resources, 'acme')
    assert {finding.resource_id for finding in findings} == {'vm-acme'}
    assert all(finding.tenant == 'acme' for finding in findings)
    assert all(finding.id.startswith('acme:') for finding in findings)

    stored = finding_store.for_tenant('acme')
    assert stored and all(item['tenant'] == 'acme' for item in stored)
    assert all(item['resource_id'] != 'vm-other' for item in stored)
    assert finding_store.for_tenant('other') == []


def test_ids_are_deterministic_and_store_upserts():
    resource = make_resource(extra={'public': True})
    first = evaluate_resources([resource], TENANT)
    second = evaluate_resources([resource], TENANT)
    assert [item.id for item in first] == [item.id for item in second]
    assert 'acme:publicly_accessible:vm-1' in {item.id for item in first}
    stored = finding_store.for_tenant(TENANT)
    assert len(stored) == len({item.id for item in first})


def test_findings_are_sorted_by_severity_then_rule_then_resource_id():
    rules.clear()
    for name, severity in (
        ('zeta', 'high'),
        ('alpha', 'high'),
        ('beta', 'critical'),
        ('omega', 'info'),
        ('gamma', 'medium'),
        ('delta', 'low'),
    ):
        register_rule(Rule(
            name=name,
            description=f'{name} rule',
            severity=severity,
            evaluate=lambda resource: True,
            remediation=lambda resource: None,
        ))

    findings = evaluate_resources(
        [make_resource(id='r2'), make_resource(id='r1')], TENANT
    )
    assert [(item.rule, item.resource_id) for item in findings] == [
        ('beta', 'r1'), ('beta', 'r2'),
        ('alpha', 'r1'), ('alpha', 'r2'),
        ('zeta', 'r1'), ('zeta', 'r2'),
        ('gamma', 'r1'), ('gamma', 'r2'),
        ('delta', 'r1'), ('delta', 'r2'),
        ('omega', 'r1'), ('omega', 'r2'),
    ]


def test_disabled_rules_are_skipped():
    rules.clear()
    register_rule(Rule(
        name='disabled',
        description='never runs',
        severity='critical',
        evaluate=lambda resource: True,
        remediation=lambda resource: {'action': 'stop_resource'},
        enabled=False,
    ))
    assert evaluate_resources([make_resource()], TENANT) == []


def test_faulty_rules_are_isolated():
    rules.clear()
    calls = []

    def boom(resource):
        raise RuntimeError('bad rule')

    def healthy(resource):
        calls.append(resource['id'])
        return True

    register_rule(Rule('boom', 'raises', 'critical', boom, lambda resource: None))
    register_rule(Rule('bad_fix', 'bad remediation', 'high', lambda resource: True, boom))
    register_rule(Rule('healthy', 'works', 'low', healthy, lambda resource: None))

    findings = evaluate_resources([make_resource()], TENANT)
    assert [item.rule for item in findings] == ['healthy']
    assert calls == ['vm-1']


def test_non_dict_resources_are_ignored():
    findings = evaluate_resources(['not-a-resource', make_resource()], TENANT)
    assert findings
    assert all(isinstance(item, Finding) for item in findings)


# ---------------------------------------------------------------------------
# Finding store
# ---------------------------------------------------------------------------

def make_finding(tenant, index):
    return Finding(
        id=f'{tenant}:cap:r{index}',
        tenant=tenant,
        rule='cap',
        severity='low',
        resource_id=f'r{index}',
        resource_name=f'r{index}',
        message='capacity test',
        proposed_action=None,
        evidence={},
        created_at=float(index),
    )


def test_store_caps_findings_per_tenant_and_drops_oldest():
    finding_store.add_many(make_finding('acme', index) for index in range(5002))
    stored = finding_store.for_tenant('acme')
    assert len(stored) == 5000
    assert stored[0]['id'] == 'acme:cap:r2'
    assert stored[-1]['id'] == 'acme:cap:r5001'


def test_store_clear_scoped_or_all():
    finding_store.add_many([
        make_finding('acme', 1),
        make_finding('other', 2),
    ])
    finding_store.clear('acme')
    assert finding_store.for_tenant('acme') == []
    assert len(finding_store.for_tenant('other')) == 1

    finding_store.clear()
    assert finding_store.for_tenant('other') == []


def test_store_rejects_non_findings():
    with pytest.raises(TypeError):
        finding_store.add_many([{'id': 'not-a-finding'}])
