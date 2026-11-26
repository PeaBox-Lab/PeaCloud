"""Tests for offline budgets, approval gates and the cost ledger."""

import pytest

from app.budgets import (
    COST_APPROVAL_THRESHOLD_ENV,
    DEFAULT_APPROVAL_THRESHOLD_USD,
    MAX_LEDGER_ENTRIES_PER_TENANT,
    Budget,
    BudgetStore,
    approval_decision,
    budget_store,
    cost_ledger,
    evaluate,
    format_summary,
)


@pytest.fixture(autouse=True)
def clean_global_stores(monkeypatch):
    """Every test starts and ends with empty global stores and default env."""

    budget_store.clear()
    cost_ledger.clear()
    monkeypatch.delenv(COST_APPROVAL_THRESHOLD_ENV, raising=False)
    yield
    budget_store.clear()
    cost_ledger.clear()


def cost(tenant, amount, **filters):
    entry = {'tenant': tenant, 'effective_cost': amount}
    entry.update(filters)
    return entry


def test_budget_defaults_and_to_dict():
    budget = Budget(name='team', tenant='alpha', amount_usd=250)
    data = budget.to_dict()

    assert data['name'] == 'team'
    assert data['tenant'] == 'alpha'
    assert data['amount_usd'] == 250.0
    assert data['period'] == 'monthly'
    assert data['provider'] is None
    assert data['service'] is None
    assert data['team'] is None
    assert data['thresholds'] == [0.5, 0.8, 1.0]
    assert data['enabled'] is True
    # Dict-style reads are supported for API-style callers.
    assert budget['name'] == 'team'
    assert budget.get('missing', 'fallback') == 'fallback'


def test_budget_to_dict_accepts_custom_scope_and_sorts_thresholds():
    budget = Budget(
        name='db', tenant='alpha', amount_usd='80.50', period='weekly',
        provider='AWS', service='billing', team='platform',
        thresholds=(1.0, 0.25, 0.75), enabled=False,
    )
    data = budget.to_dict()

    assert data['amount_usd'] == 80.5
    assert data['period'] == 'weekly'
    assert data['provider'] == 'AWS'
    assert data['service'] == 'billing'
    assert data['team'] == 'platform'
    assert data['thresholds'] == [0.25, 0.75, 1.0]
    assert data['enabled'] is False


def test_budget_store_tenant_isolation_remove_and_clear():
    store = BudgetStore()
    alpha = Budget('general', 'alpha', 100)
    beta = Budget('general', 'beta', 200)
    store.add(alpha)
    store.add(beta)
    store.add(Budget('db', 'alpha', 80))

    assert [item.name for item in store.for_tenant('alpha')] == ['db', 'general']
    assert [item.name for item in store.for_tenant('beta')] == ['general']
    assert store.for_tenant('gamma') == []

    # Stored objects are copies: external mutation cannot corrupt the store.
    alpha.name = 'renamed'
    assert [item.name for item in store.for_tenant('alpha')] == ['db', 'general']

    removed = store.remove('alpha', 'db')
    assert removed is not None and removed.name == 'db'
    assert store.remove('alpha', 'db') is None
    assert [item.name for item in store.for_tenant('alpha')] == ['general']

    store.clear('alpha')
    assert store.for_tenant('alpha') == []
    assert [item.name for item in store.for_tenant('beta')] == ['general']
    store.clear()
    assert store.for_tenant('beta') == []


def test_budget_store_accepts_dicts_and_validates():
    store = BudgetStore()
    store.add({'name': 'dict-budget', 'tenant': 'alpha', 'amount_usd': 50})
    assert store.for_tenant('alpha')[0].to_dict()['name'] == 'dict-budget'

    with pytest.raises(ValueError):
        store.add({'name': 'missing-tenant', 'amount_usd': 10})
    with pytest.raises(TypeError):
        store.add('not a budget')


def test_evaluate_statuses_and_sorting_with_global_store():
    budget_store.add(Budget('low-spend', 'alpha', 1000))
    budget_store.add(Budget('high-spend', 'alpha', 100))
    budget_store.add(Budget('other-tenant', 'beta', 1))
    costs = [
        cost('alpha', 10),
        cost('alpha', 90),
        cost('beta', 999),
    ]

    statuses = evaluate('alpha', costs)

    assert [item['name'] for item in statuses] == ['high-spend', 'low-spend']
    # Both global budgets see the same tenant spend (10 + 90).
    assert statuses[0]['spent'] == 100.0
    assert statuses[0]['percent'] == 100.0
    assert statuses[0]['status'] == 'breached'
    assert statuses[0]['headroom'] == 0.0
    assert statuses[1]['spent'] == 100.0
    assert statuses[1]['percent'] == 10.0
    assert statuses[1]['status'] == 'ok'  # 10% is below the first threshold
    assert all(item['currency'] == 'USD' for item in statuses)
    assert all(item['tenant'] == 'alpha' for item in statuses)


def test_evaluate_provider_service_team_scope_filters():
    budget_store.add(Budget('aws-only', 'alpha', 100, provider='aws'))
    budget_store.add(Budget('billing', 'alpha', 100, service='billing'))
    budget_store.add(Budget('platform', 'alpha', 100, team='platform'))
    budget_store.add(Budget('global', 'alpha', 100))
    costs = [
        cost('alpha', 20, provider='AWS', service='billing', team='platform'),
        cost('alpha', 30, provider='GCP', service='billing', team='platform'),
        cost('alpha', 40, provider='AWS', service='compute', team='platform'),
        cost('alpha', 50, provider='AWS', service='billing', team='other'),
        cost('beta', 1000, provider='AWS', service='billing', team='platform'),
    ]

    statuses = {item['name']: item for item in evaluate('alpha', costs)}

    assert statuses['aws-only']['spent'] == 110.0  # 20 + 40 + 50
    assert statuses['billing']['spent'] == 100.0  # 20 + 30 + 50
    assert statuses['platform']['spent'] == 90.0  # 20 + 30 + 40
    assert statuses['global']['spent'] == 140.0  # 20 + 30 + 40 + 50
    assert statuses['aws-only']['scope'] == {'provider': 'aws'}
    assert statuses['global']['scope'] == {}
    assert statuses['global']['status'] == 'breached'


def test_evaluate_explicit_budgets_disabled_and_tenant_filtering():
    explicit = [
        Budget('mine', 'alpha', 100),
        Budget('disabled', 'alpha', 100, enabled=False),
        Budget('theirs', 'beta', 100),
        {'name': 'dict-one', 'tenant': 'alpha', 'amount_usd': 50},
    ]
    statuses = evaluate('alpha', [cost('alpha', 25)], budgets=explicit)

    assert [item['name'] for item in statuses] == ['dict-one', 'mine']
    assert statuses[0]['percent'] == 50.0
    assert statuses[1]['percent'] == 25.0

    local_store = BudgetStore()
    local_store.add(Budget('from-store', 'alpha', 100))
    assert [item['name'] for item in evaluate('alpha', [], budgets=local_store)] == ['from-store']


def test_evaluate_safe_cost_values_and_zero_limit():
    budget_store.add(Budget('safe', 'alpha', 0))
    costs = [
        cost('alpha', '12.50'),
        cost('alpha', 'not a number'),
        cost('alpha', None),
        {'tenant': 'alpha'},  # no effective_cost at all
        'not a dict',
    ]

    statuses = evaluate('alpha', costs)
    assert statuses[0]['spent'] == 12.5
    assert statuses[0]['status'] == 'breached'  # zero limit with spend
    assert statuses[0]['percent'] == 100.0

    budget_store.clear()
    budget_store.add(Budget('normal', 'alpha', 100))
    assert evaluate('alpha', [{'tenant': 'alpha'}])[0]['spent'] == 0.0


def test_approval_threshold_from_environment(monkeypatch):
    monkeypatch.setenv(COST_APPROVAL_THRESHOLD_ENV, '5')
    decision = approval_decision('alpha', 5.0)

    assert decision['threshold_usd'] == 5.0
    assert decision['requires_approval'] is True
    assert decision['approved'] is False
    assert 'threshold' in decision['reason']

    decision = approval_decision('alpha', 4.99)
    assert decision['requires_approval'] is False
    assert decision['approved'] is True
    assert 'auto-approved' in decision['reason']

    monkeypatch.setenv(COST_APPROVAL_THRESHOLD_ENV, 'not-a-number')
    assert approval_decision('alpha', 1.0)['threshold_usd'] == DEFAULT_APPROVAL_THRESHOLD_USD


def test_approval_default_threshold(monkeypatch):
    monkeypatch.delenv(COST_APPROVAL_THRESHOLD_ENV, raising=False)
    assert approval_decision('alpha', 9.99)['requires_approval'] is False
    assert approval_decision('alpha', 10.0)['requires_approval'] is True
    assert approval_decision('alpha', -1)['requires_approval'] is False


def test_approval_budget_alerts_are_tenant_scoped():
    statuses = [
        {
            'name': 'other-team', 'tenant': 'beta', 'status': 'breached',
            'percent': 120.0,
        },
        {
            'name': 'alpha-budget', 'tenant': 'alpha', 'status': 'warning',
            'percent': 80.0,
        },
        {'name': 'alpha-ok', 'tenant': 'alpha', 'status': 'ok', 'percent': 5.0},
    ]

    decision = approval_decision('alpha', 1.0, statuses=statuses)
    assert decision['requires_approval'] is True
    assert decision['approved'] is False
    assert 'budget alert' in decision['reason']
    assert 'alpha-budget' in decision['reason']
    assert 'other-team' not in decision['reason']

    beta = approval_decision('beta', 1.0, statuses=statuses)
    assert beta['requires_approval'] is True
    assert 'other-team' in beta['reason']

    quiet = approval_decision('alpha', 1.0, statuses=[statuses[2]])
    assert quiet['requires_approval'] is False


def test_approval_both_reasons_and_invalid_estimate(monkeypatch):
    monkeypatch.setenv(COST_APPROVAL_THRESHOLD_ENV, '2')
    statuses = [{
        'name': 'spiky', 'tenant': 'alpha', 'status': 'breached', 'percent': 150.0,
    }]

    decision = approval_decision('alpha', 'bad-value', statuses=statuses)
    assert decision['requires_approval'] is True
    assert 'budget alert' in decision['reason']

    decision = approval_decision('alpha', 9, statuses=statuses)
    assert 'threshold' in decision['reason']
    assert 'budget alert' in decision['reason']
    assert set(decision) == {'approved', 'requires_approval', 'reason', 'threshold_usd'}


def test_cost_ledger_records_totals_and_clear():
    entry = cost_ledger.record('alpha', 'job-1', 'hash', 1.0, 1.5)
    cost_ledger.record('alpha', 'job-2', 'uuid', 2.0, 1.0)
    cost_ledger.record('beta', 'job-1', 'hash', 100.0, 90.0, currency='EUR')

    assert entry['id'] == 'alpha:job-1'
    assert entry['kind'] == 'hash'
    assert entry['delta_usd'] == 0.5
    assert entry['timestamp'] > 0
    assert entry['currency'] == 'USD'

    alpha = cost_ledger.for_tenant('alpha')
    assert [item['job_id'] for item in alpha] == ['job-1', 'job-2']
    assert alpha[1]['delta_usd'] == -1.0
    assert cost_ledger.for_tenant('gamma') == []

    totals = cost_ledger.totals('alpha')
    assert totals['entries'] == 2
    assert totals['estimated_usd'] == 3.0
    assert totals['actual_usd'] == 2.5
    assert totals['delta_usd'] == -0.5
    assert cost_ledger.totals('beta')['actual_usd'] == 90.0
    assert cost_ledger.for_tenant('beta')[0]['currency'] == 'EUR'

    cost_ledger.clear('alpha')
    assert cost_ledger.for_tenant('alpha') == []
    assert cost_ledger.totals('beta')['entries'] == 1
    cost_ledger.clear()
    assert cost_ledger.for_tenant('beta') == []


def test_cost_ledger_caps_entries_per_tenant():
    for index in range(MAX_LEDGER_ENTRIES_PER_TENANT + 5):
        cost_ledger.record('alpha', f'job-{index}', 'hash', 1, 2)

    entries = cost_ledger.for_tenant('alpha')
    assert len(entries) == MAX_LEDGER_ENTRIES_PER_TENANT
    assert entries[0]['job_id'] == 'job-5'  # oldest five were dropped
    assert entries[-1]['job_id'] == f'job-{MAX_LEDGER_ENTRIES_PER_TENANT + 4}'
    assert cost_ledger.totals('alpha')['entries'] == MAX_LEDGER_ENTRIES_PER_TENANT


def test_format_summary():
    assert format_summary([]) == '0 budget(s): ok=0, warning=0, breached=0'
    statuses = [
        {'name': 'a', 'status': 'ok', 'percent': 5.0},
        {'name': 'b', 'status': 'warning', 'percent': 60.0},
        {'name': 'c', 'status': 'breached', 'percent': 120.0},
    ]
    summary = format_summary(statuses)
    assert 'ok=1' in summary
    assert 'warning=1' in summary
    assert 'breached=1' in summary
    assert 'worst=c 120.0%' in summary
