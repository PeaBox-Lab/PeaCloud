"""Tests for deterministic, tenant-scoped ask helpers."""

import pytest

from app import ask, budgets, cost, inventory, policy, rightsizing


@pytest.fixture(autouse=True)
def isolated_stores():
    """Every test starts and ends with empty process-local stores."""

    def clear():
        cost.clear()
        budgets.budget_store.clear()
        policy.finding_store.clear()
        rightsizing.clear()

    clear()
    yield
    clear()


def no_read(*args, **kwargs):
    raise AssertionError('a data source was read for an unsafe question')


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('question,intent', [
    ('how many resources do we have?', 'inventory_count'),
    ('show resources by provider', 'inventory_count'),
    ('which resources are idle or wasteful?', 'inventory_idle'),
    ('what did we spend by team?', 'cost_allocation'),
    ('how much did we spend last month?', 'cost_summary'),
    ('show cost anomalies', 'cost_anomalies'),
    ('what is our budget status?', 'budget_status'),
    ('where can we save money?', 'rightsizing'),
])
def test_parse_question_recognizes_every_intent(question, intent):
    parsed = ask.parse_question(question)
    assert parsed['intent'] == intent
    assert parsed['safe'] is True
    assert isinstance(parsed['keywords'], list)
    assert 'resources' in parsed['keywords'] or parsed['keywords']


def test_parse_question_unknown_is_still_safe():
    parsed = ask.parse_question('what is the weather in Paris?')
    assert parsed == {
        'intent': 'unknown',
        'keywords': ['what', 'is', 'the', 'weather', 'in', 'paris'],
        'safe': True,
    }


@pytest.mark.parametrize('question', [
    'select * from resources',
    'INSERT INTO resources VALUES (1)',
    'update resources set name = "x"',
    'delete from resources',
    'drop table resources',
    'show resources; drop table costs',
    'show -- hidden comment',
])
def test_sql_and_statement_markers_are_rejected(question):
    parsed = ask.parse_question(question)
    assert parsed['intent'] == 'unknown'
    assert parsed['safe'] is False


def test_parse_question_rejects_non_strings():
    with pytest.raises(ask.AskError):
        ask.parse_question(None)
    with pytest.raises(ask.AskError):
        ask.answer(42, 'acme')


def test_suggestions_are_safe_questions():
    assert len(ask.SUGGESTED_QUESTIONS) == 6
    for question in ask.SUGGESTED_QUESTIONS:
        assert ask.parse_question(question)['intent'] != 'unknown'
        assert ask.parse_question(question)['safe'] is True


# ---------------------------------------------------------------------------
# Response shape and unsafe handling
# ---------------------------------------------------------------------------

def test_answer_shape_and_alias():
    assert ask.ask is ask.answer
    result = ask.ask('what is our budget status?', 'acme')
    assert set(result) == {
        'question', 'tenant', 'intent', 'answer', 'data', 'sources',
        'read_only', 'disclaimer',
    }
    assert result['question'] == 'what is our budget status?'
    assert result['tenant'] == 'acme'
    assert result['intent'] == 'budget_status'
    assert result['read_only'] is True
    assert result['disclaimer'] == 'Deterministic local analysis; no LLM and no external calls.'


@pytest.mark.parametrize('question', [
    'select * from resources',
    'show costs; drop the table',
    'delete from costs',
])
def test_unsafe_answers_do_not_read_any_store(question, monkeypatch):
    for module, name in (
        (inventory, 'resource_dicts'),
        (cost, 'costs_for'),
        (cost, 'summarize'),
        (cost, 'allocation'),
        (cost, 'detect_anomalies'),
        (budgets, 'evaluate'),
        (rightsizing, 'summarize'),
    ):
        monkeypatch.setattr(module, name, no_read)
    monkeypatch.setattr(policy.finding_store, 'for_tenant', no_read)
    monkeypatch.setattr(rightsizing.recommendation_store, 'for_tenant', no_read)

    result = ask.answer(question, 'acme')
    assert result['intent'] == 'unknown'
    assert result['sources'] == []
    assert result['data']['safe'] is False
    assert result['data']['suggestions'] == ask.SUGGESTED_QUESTIONS
    assert result['read_only'] is True


def test_unknown_safe_question_returns_suggestions():
    result = ask.answer('tell me a joke', 'acme')
    assert result['intent'] == 'unknown'
    assert result['data']['safe'] is True
    assert result['data']['suggestions'] == ask.SUGGESTED_QUESTIONS
    assert any(question in result['answer'] for question in ask.SUGGESTED_QUESTIONS)


# ---------------------------------------------------------------------------
# Answers with small fake data
# ---------------------------------------------------------------------------

def test_all_intents_with_fake_data(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        {'id': 'vm-1', 'tenant': tenant, 'provider': 'AWS', 'state': 'running'},
        {'id': 'vm-2', 'tenant': tenant, 'provider': 'Azure', 'state': 'stopped'},
        {'id': 'db-1', 'tenant': tenant, 'provider': 'GCP', 'state': 'available'},
    ])
    monkeypatch.setattr(policy.finding_store, 'for_tenant', lambda tenant: [
        {'id': 'acme:idle:vm-1', 'tenant': tenant, 'rule': 'idle',
         'severity': 'low', 'resource_id': 'vm-1'},
    ])
    monkeypatch.setattr(cost, 'summarize', lambda tenant, group_by=None: {
        'currency': 'USD', 'period_days': 7, 'total_billed': 45.0,
        'total_effective': 42.5, 'daily_average': 6.07,
        'run_rate_monthly': 182.1, 'breakdown': {},
        'top_resources': [], 'unit_costs': [],
    })
    monkeypatch.setattr(cost, 'allocation', lambda tenant: {
        'tenant': {tenant: 42.5}, 'team': {'platform': 12.5},
        'environment': {}, 'tag:owner': {}, 'resource_id': {},
    })
    monkeypatch.setattr(cost, 'detect_anomalies', lambda tenant, threshold_pct=30: [
        {'id': 'anomaly-vm-1', 'tenant': tenant, 'resource_id': 'vm-1',
         'date': '2026-02-01', 'delta_pct': 55.0, 'severity': 'high'},
    ])
    monkeypatch.setattr(budgets, 'evaluate', lambda tenant, costs, budgets=None: [
        {'name': 'monthly', 'tenant': tenant, 'status': 'breached',
         'spent': 120.0, 'limit': 100.0, 'percent': 120.0},
    ])
    monkeypatch.setattr(rightsizing.recommendation_store, 'for_tenant', lambda tenant: [
        {'id': 'rec-1', 'tenant': tenant, 'rule': 'oversized_vm',
         'savings_usd': 10.0, 'severity': 'medium'},
    ])
    monkeypatch.setattr(rightsizing, 'summarize', lambda recommendations: {
        'total_savings_usd': 10.0, 'count': 1,
        'by_rule': {'oversized_vm': 1}, 'by_severity': {'medium': 1},
    })

    count = ask.answer('how many resources do we have?', 'acme')
    assert count['data']['total'] == 3
    assert count['data']['by_provider'] == {'AWS': 1, 'Azure': 1, 'GCP': 1}
    assert '3 resource' in count['answer']
    assert count['sources'] == ['inventory']

    idle = ask.answer('which resources are idle or wasteful?', 'acme')
    assert idle['data']['count'] == 1
    assert idle['data']['findings'][0]['resource_id'] == 'vm-1'
    assert idle['sources'] == ['inventory', 'policy.findings']

    total = ask.answer('how much did we spend?', 'acme')
    assert total['data']['total_effective'] == 42.5
    assert '$42.50' in total['answer']
    assert total['sources'] == ['cost.summary']

    allocation = ask.answer('what did we spend by team?', 'acme')
    assert allocation['data']['team'] == {'platform': 12.5}
    assert 'platform $12.50' in allocation['answer']
    assert allocation['sources'] == ['cost.allocation']

    anomalies = ask.answer('show cost anomalies', 'acme')
    assert anomalies['data']['count'] == 1
    assert 'vm-1' in anomalies['answer'] and '+55.0%' in anomalies['answer']
    assert anomalies['sources'] == ['cost.anomalies']

    budget = ask.answer('what is our budget status?', 'acme')
    assert budget['data']['count'] == 1
    assert budget['data']['statuses'][0]['status'] == 'breached'
    assert 'budget' in budget['answer']
    assert budget['sources'] == ['budgets']

    savings = ask.answer('where can we save money?', 'acme')
    assert savings['data']['count'] == 1
    assert savings['data']['total_savings_usd'] == 10.0
    assert '$10.00' in savings['answer']
    assert savings['sources'] == ['rightsizing.recommendations']


# ---------------------------------------------------------------------------
# Tenant isolation and empty data
# ---------------------------------------------------------------------------

def test_inventory_answers_are_tenant_scoped(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [
        {'id': 'vm-acme', 'tenant': 'acme', 'provider': 'AWS', 'state': 'running'},
        {'id': 'vm-other', 'tenant': 'other', 'provider': 'GCP', 'state': 'running'},
        {'id': 'vm-shared'},
    ])
    acme = ask.answer('how many resources do we have?', 'acme')
    other = ask.answer('how many resources do we have?', 'other')
    assert acme['data']['total'] == 2
    assert other['data']['total'] == 2
    assert 'vm-other' not in acme['answer']
    assert {item['id'] for item in acme['data']['resources']} == {'vm-acme', 'vm-shared'}
    assert {item['id'] for item in other['data']['resources']} == {'vm-other', 'vm-shared'}


def test_cost_and_finding_answers_are_tenant_scoped():
    cost.record_costs([
        cost.CostRecord(date='2026-03-01', tenant='acme', provider='AWS',
                        team='platform', billed_cost=10.0, effective_cost=10.0),
        cost.CostRecord(date='2026-03-01', tenant='other', provider='AWS',
                        team='platform', billed_cost=99.0, effective_cost=99.0),
    ])
    policy.finding_store.add_many([
        policy.Finding(id='a', tenant='acme', rule='idle', severity='low',
                       resource_id='vm-a', resource_name='vm-a', message='idle'),
        policy.Finding(id='b', tenant='other', rule='idle', severity='low',
                       resource_id='vm-b', resource_name='vm-b', message='idle'),
    ])
    summary = ask.answer('how much did we spend?', 'acme')
    assert summary['data']['total_effective'] == 10.0
    assert ask.answer('how much did we spend?', 'other')['data']['total_effective'] == 99.0

    idle = ask.answer('which resources are idle or wasteful?', 'acme')
    assert [item['resource_id'] for item in idle['data']['findings']] == ['vm-a']


def test_empty_data_returns_zero_or_empty_summaries(monkeypatch):
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: [])
    monkeypatch.setattr(cost, 'demo_costs', no_read)

    questions = [
        'how many resources do we have?',
        'which resources are idle or wasteful?',
        'how much did we spend?',
        'what did we spend by team?',
        'show cost anomalies',
        'what is our budget status?',
        'where can we save money?',
    ]
    results = {q: ask.answer(q, 'empty') for q in questions}
    for result in results.values():
        assert result['read_only'] is True
        assert isinstance(result['data'], dict)
        assert result['answer']

    assert results[questions[0]]['data']['total'] == 0
    assert results[questions[1]]['data']['findings'] == []
    assert results[questions[2]]['data']['total_effective'] == 0.0
    assert results[questions[3]]['data']['team'] == {}
    assert results[questions[4]]['data']['anomalies'] == []
    assert results[questions[5]]['data']['statuses'] == []
    assert results[questions[6]]['data']['summary']['count'] == 0
