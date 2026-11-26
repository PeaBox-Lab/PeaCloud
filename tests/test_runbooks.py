"""Tests for offline runbooks and unexecuted remediation proposals."""

import json
from types import SimpleNamespace

import pytest

from app import estimates, jobs, runbooks, workflows
from app.runbooks import Runbook, RunbookError

BUILTIN_NAMES = ['cost-anomaly', 'idle-resource', 'rightsizing', 'untagged-resource']
OFFLINE_KINDS = {'diagnostic', 'discovery', 'cost_estimate'}


@pytest.fixture(autouse=True)
def isolated_catalog():
    runbooks.reset()
    yield
    runbooks.reset()


@pytest.fixture(autouse=True)
def forbid_execution(monkeypatch):
    """Proposals must never create, run, or queue any workflow or job."""

    def forbidden(*args, **kwargs):
        raise AssertionError('a workflow or job execution path was used')

    monkeypatch.setattr(workflows, 'create_workflow', forbidden)
    monkeypatch.setattr(workflows, 'execute_workflow', forbidden)
    monkeypatch.setattr(jobs.queue, 'enqueue', forbidden)


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

def test_list_and_get_shape():
    listed = runbooks.list_runbooks()
    assert [item['name'] for item in listed] == BUILTIN_NAMES
    for item in listed:
        assert set(item) == {
            'name', 'title', 'triggers', 'severity', 'summary', 'steps',
            'workflow_template', 'estimated_monthly_usd',
        }
        assert isinstance(item['triggers'], list)
        assert isinstance(item['steps'], list)
        assert isinstance(item['estimated_monthly_usd'], float)
        json.dumps(item)

    runbook = runbooks.get_runbook('idle-resource')
    assert isinstance(runbook, Runbook)
    assert runbook.name == 'idle-resource'
    assert runbooks.get_runbook('does-not-exist') is None


def test_builtin_triggers():
    triggers = {
        name: runbooks.get_runbook(name).triggers
        for name in BUILTIN_NAMES
    }
    assert triggers['idle-resource'] == [{'rule': 'idle'}]
    assert triggers['untagged-resource'] == [{'rule': 'untagged'}]
    assert triggers['cost-anomaly'] == [{'intent': 'cost_anomaly'}]
    assert {'rule': 'oversized'} in triggers['rightsizing']
    assert {'intent': 'savings'} in triggers['rightsizing']


def test_to_dict_is_json_friendly_and_detached():
    runbook = runbooks.get_runbook('idle-resource')
    data = runbook.to_dict()
    json.dumps(data)
    data['triggers'][0]['rule'] = 'changed'
    data['workflow_template']['steps'][0]['payload']['reason'] = 'changed'
    assert runbook.triggers[0]['rule'] == 'idle'
    assert 'idle-resource' in runbook.workflow_template['steps'][0]['payload']['reason']


def test_templates_only_use_offline_handlers_with_an_approval_gate():
    for item in runbooks.list_runbooks():
        steps = item['workflow_template']['steps']
        kinds = {step['kind'] for step in steps}
        assert OFFLINE_KINDS <= kinds <= OFFLINE_KINDS
        assert all(step['read_only'] is True for step in steps)

        gated = [step for step in steps if step['approval_required']]
        assert len(gated) == 1
        assert gated[0]['rollback_kind'] in OFFLINE_KINDS
        assert isinstance(gated[0]['rollback_payload'], dict)
        assert gated[0]['rollback_payload']

        for step in steps:
            assert step['kind'] in OFFLINE_KINDS
            assert isinstance(step['depends_on'], list)
            assert isinstance(step['payload'], dict)


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def test_match_finding_dicts_and_objects():
    finding = {
        'id': 'acme:idle:vm-1', 'tenant': 'acme', 'rule': 'idle',
        'severity': 'low', 'resource_id': 'vm-1',
    }
    matches = runbooks.match_runbooks(findings=[finding])
    assert [item['runbook']['name'] for item in matches] == ['idle-resource']
    assert matches[0]['evidence'] == finding
    assert matches[0]['matched'] is True

    finding_object = SimpleNamespace(
        rule='untagged', severity='medium', resource_id='vm-2',
        resource_name='vm-2', tenant='acme',
    )
    matches = runbooks.match_runbooks(findings=finding_object)
    assert [item['runbook']['name'] for item in matches] == ['untagged-resource']
    assert matches[0]['evidence']['resource_id'] == 'vm-2'


def test_match_nested_object_with_to_dict():
    class Finding:
        def to_dict(self):
            return {'rule': 'idle', 'severity': 'low', 'id': 'f1'}

    matches = runbooks.match_runbooks(findings=[Finding()])
    assert [item['runbook']['name'] for item in matches] == ['idle-resource']


def test_match_anomaly_and_recommendation():
    anomaly = {
        'id': 'anomaly-vm-1-2026-02-01', 'resource_id': 'vm-1',
        'delta_pct': 55.0, 'severity': 'high',
    }
    matches = runbooks.match_runbooks(anomalies=[anomaly])
    assert [item['runbook']['name'] for item in matches] == ['cost-anomaly']
    assert matches[0]['evidence']['delta_pct'] == 55.0

    recommendation = {
        'rule': 'oversized_vm', 'severity': 'medium',
        'resource_id': 'vm-2', 'savings_usd': 50.0,
    }
    matches = runbooks.match_runbooks(recommendations=[recommendation])
    assert [item['runbook']['name'] for item in matches] == ['rightsizing']
    assert matches[0]['evidence']['rule'] == 'oversized_vm'

    # The same rule in a policy finding matches the same runbook.
    matches = runbooks.match_runbooks(findings=[recommendation])
    assert [item['runbook']['name'] for item in matches] == ['rightsizing']


def test_match_is_deduplicated_and_empty_inputs_match_nothing():
    finding = {'rule': 'idle', 'resource_id': 'vm-1', 'severity': 'low'}
    matches = runbooks.match_runbooks(findings=[finding, dict(finding)])
    assert len(matches) == 1
    assert runbooks.match_runbooks(findings=[{'rule': 'unknown-rule'}]) == []
    assert runbooks.match_runbooks() == []


# ---------------------------------------------------------------------------
# Proposals
# ---------------------------------------------------------------------------

def test_propose_remediation_shape_without_execution():
    evidence = {
        'rule': 'idle', 'severity': 'low', 'resource_id': 'vm-1',
        'tenant': 'acme',
    }
    result = runbooks.propose_remediation(evidence, 'acme')
    assert set(result) == {
        'runbook', 'workflow', 'cost_preview', 'approval_required',
        'executed', 'tenant',
    }
    assert result['runbook']['name'] == 'idle-resource'
    assert result['tenant'] == 'acme'
    assert result['approval_required'] is True
    assert result['executed'] is False

    workflow = result['workflow']
    assert set(workflow) == {'name', 'steps', 'context'}
    assert workflow['name'] == 'runbook-idle-resource'
    assert workflow['context']['tenant'] == 'acme'
    assert workflow['context']['runbook'] == 'idle-resource'
    assert workflow['context']['evidence'] == evidence
    assert all(step['payload']['evidence'] == evidence for step in workflow['steps'])
    assert all(step['payload']['tenant'] == 'acme' for step in workflow['steps'])
    assert all(step['kind'] in OFFLINE_KINDS for step in workflow['steps'])

    gated = [step for step in workflow['steps'] if step['approval_required']]
    assert len(gated) == 1
    assert gated[0]['rollback_kind'] in OFFLINE_KINDS
    assert gated[0]['rollback_payload']['tenant'] == 'acme'
    estimate_step = next(step for step in workflow['steps']
                         if step['kind'] == 'cost_estimate')
    assert estimate_step['payload']['resources'][0]['id'] == 'vm-1'

    assert result['cost_preview'] == estimates.estimate_job(
        'diagnostic', {'reason': workflow['context']['reason']}
    )
    assert workflows.workflow_store.for_tenant('acme') == []


def test_propose_remediation_uses_explicit_runbook_and_implicit_buckets():
    explicit = runbooks.propose_remediation(
        {'runbook': 'rightsizing', 'resource_id': 'vm-2'}, 'acme'
    )
    assert explicit['runbook']['name'] == 'rightsizing'
    assert explicit['workflow']['context']['runbook'] == 'rightsizing'

    anomaly = runbooks.propose_remediation(
        {'delta_pct': 45.0, 'resource_id': 'vm-3'}, 'acme'
    )
    assert anomaly['runbook']['name'] == 'cost-anomaly'

    recommendation = runbooks.propose_remediation(
        {'rule': 'oversized_vm', 'savings_usd': 25.0, 'resource_id': 'vm-4'},
        'acme',
    )
    assert recommendation['runbook']['name'] == 'rightsizing'

    by_type = runbooks.propose_remediation(
        {'type': 'savings', 'resource_id': 'vm-5'}, 'acme'
    )
    assert by_type['runbook']['name'] == 'rightsizing'

    with pytest.raises(RunbookError):
        runbooks.propose_remediation({'runbook': 'missing'}, 'acme')
    with pytest.raises(RunbookError):
        runbooks.propose_remediation({'rule': 'not-a-real-rule'}, 'acme')


def test_proposal_evidence_cannot_mutate_the_catalog():
    evidence = {'rule': 'idle', 'resource_id': 'vm-1', 'runbook': 'idle-resource'}
    runbooks.propose_remediation(evidence, 'acme')
    assert runbooks.get_runbook('idle-resource').triggers == [{'rule': 'idle'}]
    assert runbooks.get_runbook('idle-resource').workflow_template[
        'steps'
    ][0]['payload']['resources'] == []


# ---------------------------------------------------------------------------
# reset
# ---------------------------------------------------------------------------

def test_reset_restores_builtins():
    custom = Runbook(
        name='custom', title='Custom', triggers=[], severity='low',
        summary='temporary', steps=[], workflow_template={},
    )
    runbooks.register_runbook(custom)
    assert 'custom' in [item['name'] for item in runbooks.list_runbooks()]
    assert runbooks.get_runbook('custom') is custom

    runbooks.reset()
    assert [item['name'] for item in runbooks.list_runbooks()] == BUILTIN_NAMES
    assert runbooks.get_runbook('custom') is None
    assert isinstance(runbooks.get_runbook('rightsizing'), Runbook)

    with pytest.raises(RunbookError):
        runbooks.register_runbook('not-a-runbook')
