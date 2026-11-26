"""Tests for the offline workflow DAG engine."""

import json

import pytest

from app import workflows
from app.workflows import (
    MAX_WORKFLOWS_PER_TENANT,
    Step,
    WorkflowError,
    approve_step,
    create_workflow,
    execute_workflow,
    reset,
    topological_levels,
    validate_steps,
    workflow_status,
    workflow_store,
)


@pytest.fixture(autouse=True)
def isolated_workflows():
    """No workflow may leak between tests (or into sibling test modules)."""

    reset()
    yield
    reset()


def recording_executor(calls, failures=(), non_dict=()):
    """Deterministic in-process executor used by most tests."""

    def executor(kind, payload, dry_run=True):
        calls.append((kind, dict(payload), dry_run))
        if kind in failures:
            raise RuntimeError('boom')
        if kind in non_dict:
            return 42
        return {'kind': kind, 'tenant': payload.get('tenant')}

    return executor


def one_step(step_id='s', kind='work', **extra):
    definition = {'id': step_id, 'kind': kind}
    definition.update(extra)
    return [definition]


# ---------------------------------------------------------------------------
# Validation and DAG shape
# ---------------------------------------------------------------------------

def test_validate_steps_accepts_dicts_and_steps_preserving_input_order():
    parsed = validate_steps([
        {'id': 'b', 'kind': 'work', 'depends_on': ['a']},
        Step(id='a', kind='work'),
    ])
    assert [step.id for step in parsed] == ['b', 'a']
    assert all(isinstance(step, Step) for step in parsed)
    assert parsed[0].depends_on == ('a',)
    assert parsed[0].payload == {}


def test_validate_steps_rejects_invalid_definitions():
    with pytest.raises(WorkflowError, match='at least one step'):
        validate_steps([])
    with pytest.raises(WorkflowError, match='Duplicate step id'):
        validate_steps([{'id': 'a', 'kind': 'k'}, {'id': 'a', 'kind': 'k'}])
    with pytest.raises(WorkflowError, match='Unknown dependency'):
        validate_steps([{'id': 'a', 'kind': 'k', 'depends_on': ['missing']}])
    with pytest.raises(WorkflowError, match='Cycle detected'):
        validate_steps([
            {'id': 'a', 'kind': 'k', 'depends_on': ['b']},
            {'id': 'b', 'kind': 'k', 'depends_on': ['a']},
        ])
    with pytest.raises(WorkflowError, match='Cycle detected'):
        validate_steps([{'id': 'a', 'kind': 'k', 'depends_on': ['a']}])
    with pytest.raises(WorkflowError, match='payload must be a dict'):
        validate_steps([{'id': 'a', 'kind': 'k', 'payload': ['bad']}])
    with pytest.raises(WorkflowError, match='rollback_payload must be a dict'):
        validate_steps([Step(id='a', kind='k', rollback_payload='bad')])
    with pytest.raises(WorkflowError, match='requires a non-empty kind'):
        validate_steps([{'id': 'a', 'kind': ''}])


def test_topological_levels_groups_independent_steps_in_input_order():
    steps = validate_steps([
        {'id': 'c', 'kind': 'k', 'depends_on': ['a', 'b']},
        {'id': 'a', 'kind': 'k'},
        {'id': 'b', 'kind': 'k', 'depends_on': ['a']},
        {'id': 'd', 'kind': 'k'},
    ])
    assert [[step.id for step in level] for level in topological_levels(steps)] == [
        ['a', 'd'], ['b'], ['c'],
    ]


def test_topological_levels_rejects_cycles():
    with pytest.raises(WorkflowError, match='Cycle detected'):
        topological_levels([
            {'id': 'a', 'kind': 'k', 'depends_on': ['b']},
            {'id': 'b', 'kind': 'k', 'depends_on': ['a']},
        ])


# ---------------------------------------------------------------------------
# Store and tenant isolation
# ---------------------------------------------------------------------------

def test_store_is_tenant_scoped_and_upserts_by_id():
    first = create_workflow('acme', 'first', one_step(), workflow_id='wf-1')
    second = create_workflow('beta', 'second', one_step(), workflow_id='wf-2')

    assert workflow_store.get('wf-1', 'acme') is first
    assert workflow_store.get('wf-1', 'beta') is None
    assert [item.id for item in workflow_store.for_tenant('acme')] == ['wf-1']
    assert [item.id for item in workflow_store.for_tenant('beta')] == ['wf-2']

    with pytest.raises(WorkflowError, match='Workflow not found'):
        approve_step('wf-1', 'beta', 's')
    with pytest.raises(WorkflowError, match='Workflow not found'):
        execute_workflow('wf-1', 'beta')
    with pytest.raises(WorkflowError, match='Workflow not found'):
        workflow_status('wf-1', 'beta')

    replacement = create_workflow(
        'acme', 'replacement', one_step(step_id='s2'), workflow_id='wf-1'
    )
    assert workflow_store.get('wf-1', 'acme') is replacement
    assert len(workflow_store.for_tenant('acme')) == 1

    workflow_store.clear('acme')
    assert workflow_store.get('wf-1', 'acme') is None
    assert workflow_store.get('wf-2', 'beta') is second


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------

def test_approval_gate_stops_execution_and_resumes_after_approval():
    calls = []
    workflow = create_workflow('acme', 'gated', [
        {'id': 'prepare', 'kind': 'make'},
        {'id': 'gate', 'kind': 'write', 'approval_required': True,
         'depends_on': ['prepare']},
        {'id': 'finish', 'kind': 'finish', 'depends_on': ['gate']},
    ], context={'region': 'dev'})

    stopped = execute_workflow(workflow.id, 'acme', recording_executor(calls))
    assert stopped.status == 'awaiting_approval'
    assert [call[0] for call in calls] == ['make']
    assert 'gate' not in stopped.results and 'finish' not in stopped.results
    assert stopped.results['prepare']['tenant'] == 'acme'
    assert calls[0][1]['region'] == 'dev'
    assert workflow_status(workflow.id, 'acme')['steps_awaiting'] == 1

    approved = approve_step(workflow.id, 'acme', 'gate', approver='alice')
    assert approved.approvals['gate']['approver'] == 'alice'
    assert approved.approvals['gate']['timestamp'] > 0
    with pytest.raises(WorkflowError, match='already approved'):
        approve_step(workflow.id, 'acme', 'gate')

    calls.clear()
    resumed = execute_workflow(workflow.id, 'acme', recording_executor(calls))
    assert resumed.status == 'previewed'
    assert [call[0] for call in calls] == ['write', 'finish']
    assert workflow_status(workflow.id, 'acme')['steps_completed'] == 3


def test_approval_gate_in_a_level_blocks_later_steps_in_that_level():
    calls = []
    workflow = create_workflow('acme', 'gate-first', [
        {'id': 'gate', 'kind': 'write', 'approval_required': True},
        {'id': 'independent', 'kind': 'independent'},
    ])
    result = execute_workflow(workflow.id, 'acme', recording_executor(calls))
    assert result.status == 'awaiting_approval'
    assert calls == []
    assert result.results == {}


def test_approved_flag_bypasses_all_gates():
    calls = []
    workflow = create_workflow('acme', 'bypass', [
        {'id': 'gate', 'kind': 'write', 'approval_required': True},
        {'id': 'next', 'kind': 'after', 'depends_on': ['gate']},
    ])
    result = execute_workflow(
        workflow.id, 'acme', recording_executor(calls), approved=True
    )
    assert result.status == 'previewed'
    assert [call[0] for call in calls] == ['write', 'after']
    assert result.approvals == {}


def test_approve_step_rejects_unknown_step():
    workflow = create_workflow('acme', 'gated', one_step(kind='write', approval_required=True))
    with pytest.raises(WorkflowError, match='Step not found'):
        approve_step(workflow.id, 'acme', 'missing')


# ---------------------------------------------------------------------------
# Execution, ordering and compensation
# ---------------------------------------------------------------------------

def test_dry_run_uses_builtin_diagnostic_handler_without_running_it():
    workflow = create_workflow(
        'acme', 'diagnostic', one_step(kind='diagnostic', payload={'anything': 1}),
        context={'team': 'platform'},
    )
    result = execute_workflow(workflow.id, 'acme')
    assert result.status == 'previewed'
    assert result.results['s'] == {
        'dry_run': True, 'kind': 'diagnostic', 'preview': {},
    }


def test_execution_follows_dependency_order_not_declaration_order():
    calls = []
    workflow = create_workflow('acme', 'ordered', [
        {'id': 'c', 'kind': 'c', 'depends_on': ['b']},
        {'id': 'a', 'kind': 'a'},
        {'id': 'b', 'kind': 'b', 'depends_on': ['a']},
    ])
    result = execute_workflow(workflow.id, 'acme', recording_executor(calls))
    assert result.status == 'previewed'
    assert [call[0] for call in calls] == ['a', 'b', 'c']


def test_non_dict_executor_results_are_wrapped():
    workflow = create_workflow('acme', 'scalar', one_step(kind='scalar'))
    result = execute_workflow(
        workflow.id, 'acme', recording_executor([], non_dict={'scalar'})
    )
    assert result.results['s'] == {'value': 42}


def test_failed_dependency_and_its_dependents_are_marked_skipped():
    calls = []
    workflow = create_workflow('acme', 'skipped', [
        {'id': 'a', 'kind': 'boom'},
        {'id': 'b', 'kind': 'after', 'depends_on': ['a']},
        {'id': 'c', 'kind': 'later', 'depends_on': ['b']},
        {'id': 'd', 'kind': 'independent'},
    ])
    result = execute_workflow(
        workflow.id, 'acme', recording_executor(calls, failures={'boom'})
    )
    assert result.status == 'failed'
    assert [call[0] for call in calls] == ['boom']
    assert result.results['b']['skipped'] is True
    assert result.results['c']['skipped'] is True
    assert 'dependency' in result.results['b']['reason']
    assert 'd' not in result.results


def test_failure_runs_compensation_in_reverse_topological_order():
    calls = []
    workflow = create_workflow('acme', 'compensate', [
        {'id': 'a', 'kind': 'make_a', 'payload': {'n': 1},
         'rollback_kind': 'undo_a', 'rollback_payload': {'target': 'a'}},
        {'id': 'b', 'kind': 'make_b', 'depends_on': ['a'],
         'rollback_kind': 'undo_b', 'rollback_payload': {'target': 'b'}},
        {'id': 'c', 'kind': 'boom', 'depends_on': ['b'],
         'rollback_kind': 'undo_c', 'rollback_payload': {'target': 'c'}},
    ], context={'env': 'dev'})

    result = execute_workflow(
        workflow.id, 'acme', recording_executor(calls, failures={'boom'})
    )
    assert result.status == 'rolled_back'
    assert [call[0] for call in calls] == [
        'make_a', 'make_b', 'boom', 'undo_b', 'undo_a',
    ]
    assert calls[-1][1] == {'target': 'a', 'env': 'dev', 'tenant': 'acme'}
    assert result.results['c']['error'] == 'boom'
    assert result.results['b']['_wf_compensation']['status'] == 'compensated'
    assert result.results['b']['_wf_compensation']['result']['kind'] == 'undo_b'
    assert '_wf_compensation' not in result.results['c']


def test_compensation_error_still_leads_to_rolled_back_status():
    def executor(kind, payload, dry_run=True):
        if kind == 'undo_a':
            raise RuntimeError('rollback failed')
        if kind == 'boom':
            raise RuntimeError('boom')
        return {'kind': kind}

    workflow = create_workflow('acme', 'bad-rollback', [
        {'id': 'a', 'kind': 'make_a', 'rollback_kind': 'undo_a'},
        {'id': 'b', 'kind': 'boom', 'depends_on': ['a']},
    ])
    result = execute_workflow(workflow.id, 'acme', executor)
    assert result.status == 'rolled_back'
    assert result.results['a']['_wf_compensation']['status'] == 'failed'
    assert any('rollback failed' in error for error in result.errors)


def test_failure_without_rollback_steps_is_failed():
    calls = []
    workflow = create_workflow('acme', 'no-rollback', [
        {'id': 'a', 'kind': 'make_a'},
        {'id': 'b', 'kind': 'boom', 'depends_on': ['a']},
    ])
    result = execute_workflow(
        workflow.id, 'acme', recording_executor(calls, failures={'boom'})
    )
    assert result.status == 'failed'
    assert [call[0] for call in calls] == ['make_a', 'boom']
    assert all('_wf_compensation' not in item for item in result.results.values())
    assert result.errors == ['b: boom']


def test_non_dry_run_success_status_is_succeeded():
    calls = []
    workflow = create_workflow('acme', 'real', one_step(kind='work'))
    result = execute_workflow(
        workflow.id, 'acme', recording_executor(calls), dry_run=False
    )
    assert result.status == 'succeeded'
    assert calls[0][2] is False


# ---------------------------------------------------------------------------
# Serialization, summaries, cap and reset
# ---------------------------------------------------------------------------

def test_workflow_status_shape_and_counts():
    workflow = create_workflow('acme', 'summary', [
        {'id': 'a', 'kind': 'work'},
        {'id': 'gate', 'kind': 'write', 'approval_required': True,
         'depends_on': ['a']},
        {'id': 'c', 'kind': 'after', 'depends_on': ['gate']},
    ])
    execute_workflow(workflow.id, 'acme', recording_executor([]))
    summary = workflow_status(workflow.id, 'acme')
    assert set(summary) == {
        'id', 'name', 'status', 'steps_total', 'steps_completed',
        'steps_pending', 'steps_awaiting', 'results', 'approvals', 'errors',
    }
    assert summary['id'] == workflow.id
    assert summary['status'] == 'awaiting_approval'
    assert summary['steps_total'] == 3
    assert summary['steps_completed'] == 1
    assert summary['steps_awaiting'] == 1
    assert summary['steps_pending'] == 1
    assert summary['results'] == ['a']
    assert summary['approvals'] == []
    assert summary['errors'] == []


def test_to_dict_is_json_friendly_and_detached():
    workflow = create_workflow(
        'acme', 'serializable', one_step(kind='work', payload={'nested': {'v': 1}}),
        context={'nested': {'v': 2}},
    )
    execute_workflow(workflow.id, 'acme', recording_executor([]))
    data = workflow.to_dict()
    json.dumps(data)
    data['context']['nested']['v'] = 99
    data['steps'][0]['payload']['nested']['v'] = 99
    data['results']['s']['kind'] = 'changed'
    assert workflow.context['nested']['v'] == 2
    assert workflow.steps[0].payload['nested']['v'] == 1
    assert workflow.results['s']['kind'] == 'work'


def test_store_cap_evicts_oldest_and_reset_clears_everything():
    for index in range(MAX_WORKFLOWS_PER_TENANT + 1):
        create_workflow(
            'acme', f'wf-{index}', one_step(), workflow_id=f'wf-{index:04d}'
        )
    stored = workflow_store.for_tenant('acme')
    assert len(stored) == MAX_WORKFLOWS_PER_TENANT
    assert stored[0].id == 'wf-0001'
    assert workflow_store.get('wf-0000', 'acme') is None
    assert workflow_store.get('wf-1000', 'acme') is not None

    create_workflow('beta', 'other', one_step(), workflow_id='wf-beta')
    assert workflows.WORKFLOW_STORE is workflow_store
    reset()
    assert workflow_store.for_tenant('acme') == []
    assert workflow_store.for_tenant('beta') == []
