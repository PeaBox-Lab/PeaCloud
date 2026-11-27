"""Tests for the governed, offline MCP-style tool server."""

import hashlib
import json

import pytest

from app import budgets, cost, mcp, policy, rightsizing, workflows
from app.auth import Principal
from app.query import QueryError

TENANT = 'mcp-tenant'
OTHER_TENANT = 'mcp-other'
READ_PERMISSIONS = frozenset({'resources:read'})
WRITE_PERMISSIONS = frozenset({'resources:read', 'job:create'})


def make_principal(
    permissions=READ_PERMISSIONS, *, tenant=TENANT, subject='user@example.com'
):
    """Build a principal with explicit permissions (no implicit defaults)."""
    return Principal(
        subject=subject,
        role='operator',
        tenant=tenant,
        permissions=frozenset(permissions),
    )


def workflow_args(name='plan'):
    return {'name': name, 'steps': [{'id': 'step-1', 'kind': 'hash'}]}


def arguments_hash(arguments):
    canonical = json.dumps(arguments, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


@pytest.fixture(autouse=True)
def isolated_mcp():
    """Keep approvals, custom tools and the stores used here test-local."""

    def clean():
        mcp.reset()
        cost.clear(TENANT)
        cost.clear(OTHER_TENANT)
        budgets.budget_store.clear(TENANT)
        budgets.budget_store.clear(OTHER_TENANT)
        workflows.workflow_store.clear(TENANT)
        workflows.workflow_store.clear(OTHER_TENANT)
        policy.finding_store.clear(TENANT)
        rightsizing.recommendation_store.clear(TENANT)

    clean()
    yield
    clean()


def test_list_tools_and_permission_filtering():
    tools = mcp.tool_registry.list_tools()
    names = [tool['name'] for tool in tools]

    assert set(names) == set(mcp.BUILTIN_TOOL_NAMES)
    assert names[0] == 'inventory_list'
    assert names[-1] == 'intelligence_propose'
    assert all('handler' not in tool for tool in tools)

    readable = [
        tool['name']
        for tool in mcp.tool_registry.list_tools(frozenset({'resources:read'}))
    ]
    writable = [
        tool['name']
        for tool in mcp.tool_registry.list_tools(frozenset({'job:create'}))
    ]
    assert 'inventory_list' in readable
    assert 'intelligence_query' in readable
    assert 'create_workflow' not in readable
    assert writable == ['create_workflow', 'intelligence_propose']


def test_describe_omits_handler():
    description = mcp.tool_registry.describe('create_workflow')

    assert description['name'] == 'create_workflow'
    assert description['permission'] == 'job:create'
    assert description['read_only'] is False
    assert description['allowlist_reason'] == (
        'creates an offline planned workflow; no provider writes'
    )
    assert 'handler' not in description
    with pytest.raises(mcp.ToolError):
        mcp.tool_registry.describe('does-not-exist')


def test_inventory_list_is_read_only_and_ignores_tokens(monkeypatch):
    resources = [{'id': 'vm-1', 'tenant': TENANT, 'name': 'vm-1'}]

    def fake_resource_dicts(tenant):
        assert tenant == TENANT
        return list(resources)

    monkeypatch.setattr(mcp.inventory, 'resource_dicts', fake_resource_dicts)
    result = mcp.call_tool(
        'inventory_list', {}, make_principal(), approval_token='garbage'
    )

    assert result == {
        'tool': 'inventory_list',
        'tenant': TENANT,
        'read_only': True,
        'result': {'value': resources},
    }


def test_findings_and_rightsizing_lists_return_dicts():
    finding = policy.Finding(
        id='f-1', tenant=TENANT, rule='untagged', severity='low',
        resource_id='vm-1', resource_name='vm-1', message='missing owner',
    )
    policy.finding_store.add_many([finding])
    recommendation = rightsizing.Recommendation(
        id='r-1', tenant=TENANT, resource_id='vm-1', resource_name='vm-1',
        provider='AWS', rule='idle_vm', severity='high',
        current_monthly_usd=100.0, projected_monthly_usd=0.0,
        savings_usd=100.0, message='idle',
    )
    rightsizing.recommendation_store.add_many(TENANT, [recommendation])

    findings = mcp.call_tool('findings_list', {}, make_principal())['result']['value']
    recommendations = mcp.call_tool(
        'rightsizing_list', {}, make_principal()
    )['result']['value']

    assert findings[0]['rule'] == 'untagged'
    assert findings[0]['tenant'] == TENANT
    assert recommendations[0]['rule'] == 'idle_vm'


def test_query_inventory_allows_select_and_rejects_write(monkeypatch):
    monkeypatch.setattr(
        mcp.inventory,
        'resource_dicts',
        lambda tenant: [
            {'id': 'vm-1', 'tenant': tenant, 'name': 'vm-1'},
            {'id': 'vm-2', 'tenant': tenant, 'name': 'vm-2'},
        ],
    )
    result = mcp.call_tool(
        'query_inventory',
        {'sql': f"SELECT id FROM resources WHERE tenant = '{TENANT}'", 'limit': 5},
        make_principal(),
    )
    assert result['result']['row_count'] == 2
    assert result['result']['columns'] == ['id']

    with pytest.raises(mcp.ToolError, match='SELECT'):
        mcp.call_tool(
            'query_inventory', {'sql': 'DELETE FROM resources'}, make_principal()
        )
    with pytest.raises(QueryError):
        mcp.tool_registry.get('query_inventory').handler(
            {'sql': 'DELETE FROM resources'}, TENANT, make_principal()
        )


def test_cost_summary_empty_has_no_demo_side_effects():
    result = mcp.call_tool('cost_summary', {}, make_principal())

    assert result['result']['total_billed'] == 0.0
    assert result['result']['total_effective'] == 0.0
    assert result['result']['top_resources'] == []
    assert cost.costs_for(TENANT) == []


def test_budget_status_uses_ingested_costs():
    cost.record_costs([{
        'tenant': TENANT, 'provider': 'AWS', 'date': '2026-01-01',
        'effective_cost': 4.0,
    }])
    budgets.budget_store.add(
        budgets.Budget(name='cap', tenant=TENANT, amount_usd=10.0)
    )

    result = mcp.call_tool('budget_status', {}, make_principal())
    statuses = result['result']['value']
    assert len(statuses) == 1
    assert statuses[0]['spent'] == 4.0
    assert statuses[0]['status'] == 'ok'


def test_estimate_plan_uses_offline_plan():
    plan = {'resources': [{'name': 'vm-1', 'type': 'vm', 'monthly_usd': 12.5}]}
    result = mcp.call_tool('estimate_plan', {'plan': plan}, make_principal())

    assert result['result']['monthly_usd'] == 12.5
    assert result['result']['basis'] == 'peacloud-resource-list-v1'


def test_mutating_tool_without_token_raises_approval_required():
    args = workflow_args()
    with pytest.raises(mcp.ApprovalRequired) as exc_info:
        mcp.call_tool('create_workflow', args, make_principal(WRITE_PERMISSIONS))

    assert exc_info.value.requirements == {
        'tool': 'create_workflow',
        'arguments_hash': arguments_hash(args),
        'expires_at': None,
    }


def test_issued_token_allows_create_workflow():
    writer = make_principal(WRITE_PERMISSIONS)
    args = workflow_args()
    issued = mcp.issue_approval_token('create_workflow', args, writer)

    assert set(issued) == {
        'token', 'tool', 'arguments_hash', 'tenant', 'subject', 'expires_at',
    }
    assert issued['tool'] == 'create_workflow'
    assert issued['arguments_hash'] == arguments_hash(args)
    assert issued['tenant'] == TENANT
    assert issued['subject'] == writer.subject
    assert issued['expires_at'] > 0

    result = mcp.call_tool(
        'create_workflow', args, writer, approval_token=issued['token']
    )
    assert result['read_only'] is False
    assert result['tenant'] == TENANT
    assert result['result']['name'] == 'plan'
    assert result['result']['status'] == 'planned'
    assert workflows.workflow_store.get(result['result']['id'], TENANT) is not None


def test_tokens_are_bound_to_tool_arguments_tenant_subject_and_expiry():
    writer = make_principal(WRITE_PERMISSIONS)
    args = workflow_args()
    token = mcp.issue_approval_token('create_workflow', args, writer)['token']

    mcp.tool_registry.register(mcp.Tool(
        name='other_mutate', description='', permission='job:create',
        handler=lambda a, t, p: {'ok': True}, read_only=False,
    ))
    tampered = token[:-1] + ('0' if token[-1] != '0' else '1')
    bad_calls = (
        ('other_mutate', args, writer, token),
        ('create_workflow', workflow_args('different'), writer, token),
        ('create_workflow', args,
         make_principal(WRITE_PERMISSIONS, tenant=OTHER_TENANT), token),
        ('create_workflow', args,
         make_principal(WRITE_PERMISSIONS, subject='someone-else'), token),
        ('create_workflow', args, writer, tampered),
    )
    for name, call_args, principal, supplied in bad_calls:
        with pytest.raises(mcp.ApprovalRequired) as exc_info:
            mcp.call_tool(name, call_args, principal, approval_token=supplied)
        assert set(exc_info.value.requirements) == {
            'tool', 'arguments_hash', 'expires_at',
        }
        assert exc_info.value.requirements['tool'] == name

    expired = mcp.issue_approval_token(
        'create_workflow', args, writer, ttl_seconds=0
    )['token']
    with pytest.raises(mcp.ApprovalRequired):
        mcp.call_tool(
            'create_workflow', args, writer, approval_token=expired
        )


def test_revoke_and_clear_approvals():
    writer = make_principal(WRITE_PERMISSIONS)
    args = workflow_args()
    first = mcp.issue_approval_token('create_workflow', args, writer)['token']
    second = mcp.issue_approval_token('create_workflow', args, writer)['token']

    assert mcp.revoke_approval_token(first) is True
    assert mcp.revoke_approval_token(first) is False
    with pytest.raises(mcp.ApprovalRequired):
        mcp.call_tool('create_workflow', args, writer, approval_token=first)

    mcp.clear_approvals()
    with pytest.raises(mcp.ApprovalRequired):
        mcp.call_tool('create_workflow', args, writer, approval_token=second)


def test_custom_tool_registration_and_replacement():
    first = mcp.Tool(
        name='echo', description='echo arguments', permission='resources:read',
        handler=lambda a, t, p: {'args': a, 'tenant': t},
    )
    mcp.tool_registry.register(first)
    assert mcp.tool_registry.describe('echo')['description'] == 'echo arguments'
    with pytest.raises(mcp.ToolError, match='already registered'):
        mcp.tool_registry.register(first)

    replacement = {
        'name': 'echo', 'description': 'replaced', 'permission': 'resources:read',
        'handler': lambda a, t, p: 'replaced',
    }
    mcp.tool_registry.register(replacement, replace=True)
    result = mcp.call_tool('echo', {'x': 1}, make_principal())
    assert result['result'] == {'value': 'replaced'}

    mcp.tool_registry.clear()
    names = [tool['name'] for tool in mcp.tool_registry.list_tools()]
    assert 'echo' not in names
    assert set(mcp.BUILTIN_TOOL_NAMES) <= set(names)


def test_call_tool_validation_and_handler_error_wrapping():
    reader = make_principal()
    with pytest.raises(mcp.ToolError, match='unknown tool'):
        mcp.call_tool('missing', {}, reader)
    with pytest.raises(mcp.ToolError, match='permission resources:read'):
        mcp.call_tool('inventory_list', {}, make_principal(frozenset()))
    with pytest.raises(mcp.ToolError, match='arguments must be a dict'):
        mcp.call_tool('inventory_list', ['not-a-dict'], reader)

    def raise_tool_error(arguments, tenant, principal):
        raise mcp.ToolError('denied')

    def raise_runtime_error(arguments, tenant, principal):
        raise RuntimeError('boom')

    mcp.tool_registry.register(mcp.Tool(
        'tool_denied', '', 'resources:read', raise_tool_error,
    ))
    mcp.tool_registry.register(mcp.Tool(
        'tool_broken', '', 'resources:read', raise_runtime_error,
    ))
    with pytest.raises(mcp.ToolError, match='denied'):
        mcp.call_tool('tool_denied', {}, reader)
    with pytest.raises(mcp.ToolError, match='tool failed: boom'):
        mcp.call_tool('tool_broken', {}, reader)


def test_reset_clears_custom_tools_and_approvals():
    writer = make_principal(WRITE_PERMISSIONS)
    args = workflow_args()
    token = mcp.issue_approval_token('create_workflow', args, writer)['token']
    mcp.tool_registry.register(mcp.Tool(
        'temp', '', 'resources:read', lambda a, t, p: {'ok': True},
    ))

    mcp.reset()

    assert mcp.tool_registry.get('temp') is None
    assert mcp.tool_registry.get('inventory_list') is not None
    with pytest.raises(mcp.ApprovalRequired):
        mcp.call_tool('create_workflow', args, writer, approval_token=token)
