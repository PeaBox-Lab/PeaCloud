"""Tests for the offline self-service catalog and tenant quotas."""

import copy

import pytest

from app.catalog import (
    Quota,
    QuotaStore,
    Template,
    check_quota,
    get_template,
    list_templates,
    quota_store,
    register_template,
    render_template,
    request_environment,
    templates,
)


@pytest.fixture(autouse=True)
def clean_quota_store():
    """Every test starts and ends with an empty quota store."""

    quota_store.clear()
    yield
    quota_store.clear()


@pytest.fixture
def nested_template():
    """Register a template with nested payload placeholders, then clean up."""

    template = Template(
        name='nested-test',
        description='Nested placeholder test template',
        inputs={
            'service': {'type': 'string', 'default': None, 'required': True,
                        'description': 'Service'},
            'region': {'type': 'string', 'default': 'ap-south-1', 'required': False,
                       'description': 'Region'},
            'count': {'type': 'integer', 'default': 1, 'required': False,
                      'description': 'Count'},
        },
        steps=[{
            'id': 'nested',
            'kind': 'diagnostic',
            'approval_required': True,
            'payload': {
                'outer': {
                    'items': [
                        {'name': 'svc-{input.service}', 'exact': '{input.region}'},
                        'region={input.region}',
                    ],
                    'count': '{input.count}',
                },
            },
            'rollback_kind': 'diagnostic',
            'rollback_payload': {'action': 'undo-{input.service}'},
        }],
        estimated_monthly_usd=3,
        tags={'purpose': 'test'},
    )
    templates.pop(template.name, None)
    register_template(template)
    yield template
    templates.pop(template.name, None)


def _steps_by_id(rendered):
    return {step['id']: step for step in rendered['steps']}


def test_builtin_templates_are_listed_as_summaries():
    summaries = list_templates()
    names = [item['name'] for item in summaries]

    assert names == sorted(names)
    assert set(names) == {'preview-env', 'sandbox', 'cost-review'}
    assert all('steps' not in item for item in summaries)
    assert all(set(item) == {
        'name', 'description', 'inputs', 'estimated_monthly_usd', 'tags',
    } for item in summaries)

    preview = next(item for item in summaries if item['name'] == 'preview-env')
    assert preview['estimated_monthly_usd'] == 25.0
    assert preview['tags'] == {'purpose': 'preview', 'managed-by': 'peacloud'}
    assert preview['inputs']['service']['required'] is True
    assert preview['inputs']['branch']['default'] == 'main'

    # Summaries are copies: callers cannot rewrite the registry.
    preview['tags']['purpose'] = 'mutated'
    assert get_template('preview-env').tags['purpose'] == 'preview'


def test_template_to_dict_and_registration_is_idempotent():
    definition = Template(
        name='custom-test',
        description='Custom',
        inputs={'value': {'type': 'string', 'default': 'x', 'required': False}},
        steps=[{'id': 'one', 'kind': 'discovery', 'payload': {'value': '{input.value}'}}],
        estimated_monthly_usd='2.50',
        tags={'purpose': 'test'},
    )
    templates.pop(definition.name, None)
    try:
        data = definition.to_dict()
        assert set(data) == {
            'name', 'description', 'inputs', 'steps', 'estimated_monthly_usd', 'tags',
        }
        assert data['estimated_monthly_usd'] == 2.5
        assert definition['name'] == 'custom-test'
        assert definition.get('missing', 'fallback') == 'fallback'

        before = len(templates)
        first = register_template(definition)
        second = register_template(definition.to_dict())
        assert len(templates) == before + 1
        assert first.to_dict() == second.to_dict()
        assert templates['custom-test'].name == 'custom-test'

        # Registration copies the definition and returns copies.
        definition.tags['purpose'] = 'changed'
        assert get_template('custom-test').tags == {'purpose': 'test'}
    finally:
        templates.pop('custom-test', None)


def test_render_requires_inputs_applies_defaults_and_rejects_unknown():
    with pytest.raises(ValueError, match='service'):
        render_template('preview-env', {})
    with pytest.raises(ValueError, match='service'):
        render_template('preview-env', {'service': ''})
    with pytest.raises(ValueError, match='bogus'):
        render_template('preview-env', {'service': 'api', 'bogus': 1})
    with pytest.raises(ValueError, match='Unknown template'):
        render_template('does-not-exist', {})

    rendered = render_template('preview-env', {'service': 'api', 'ttl_hours': '48'})
    assert set(rendered) == {
        'name', 'description', 'inputs', 'steps', 'estimated_monthly_usd', 'tags',
    }
    assert rendered['inputs'] == {
        'service': 'api', 'branch': 'main', 'ttl_hours': 48, 'region': 'ap-south-1',
    }
    assert rendered['estimated_monthly_usd'] == 25.0


def test_render_never_mutates_registered_template():
    original = get_template('preview-env').to_dict()

    rendered = render_template('preview-env', {'service': 'api', 'branch': 'feature'})
    rendered['steps'][0]['payload']['service'] = 'overwritten'
    rendered['inputs']['branch'] = 'overwritten'
    rendered['tags']['purpose'] = 'overwritten'

    assert get_template('preview-env').to_dict() == original
    assert templates['preview-env'].to_dict() == original


def test_render_nested_placeholders_and_rollback(nested_template):
    rendered = render_template('nested-test', {'service': 'api', 'count': '3'})

    step = _steps_by_id(rendered)['nested']
    assert step['payload']['outer']['items'][0] == {
        'name': 'svc-api', 'exact': 'ap-south-1',
    }
    assert step['payload']['outer']['items'][1] == 'region=ap-south-1'
    # A whole-string placeholder keeps the coerced integer type.
    assert step['payload']['outer']['count'] == 3
    assert step['rollback_payload'] == {'action': 'undo-api'}
    assert step['approval_required'] is True

    # Rendering again from the registry is unaffected by the first render.
    assert render_template('nested-test', {'service': 'web'})['inputs']['count'] == 1


def test_preview_env_template_rendering():
    rendered = render_template('preview-env', {'service': 'checkout'})
    steps = _steps_by_id(rendered)

    assert list(steps) == ['validate-inputs', 'create-preview', 'smoke-test']
    assert steps['validate-inputs']['kind'] == 'discovery'
    assert steps['validate-inputs']['read_only'] is True

    create = steps['create-preview']
    assert create['kind'] == 'diagnostic'
    assert create['approval_required'] is True
    assert create['read_only'] is False
    assert create['payload']['service'] == 'checkout'
    assert create['payload']['branch'] == 'main'
    assert create['payload']['ttl_hours'] == 24
    assert create['payload']['region'] == 'ap-south-1'
    assert create['rollback_kind'] == 'diagnostic'
    assert create['rollback_payload'] == {'action': 'destroy-preview'}
    assert create['rollback'] == {'action': 'destroy-preview'}

    smoke = steps['smoke-test']
    assert smoke['kind'] == 'diagnostic'
    assert smoke['depends_on'] == ['create-preview']
    assert smoke['payload']['service'] == 'checkout'


def test_sandbox_template_rendering():
    with pytest.raises(ValueError, match='owner'):
        render_template('sandbox', {})

    rendered = render_template('sandbox', {'owner': 'alice'})
    assert rendered['inputs'] == {'owner': 'alice', 'size': 'small'}
    assert rendered['estimated_monthly_usd'] == 10.0

    steps = _steps_by_id(rendered)
    assert list(steps) == ['create-sandbox']
    step = steps['create-sandbox']
    assert step['kind'] == 'diagnostic'
    assert step['approval_required'] is True
    assert step['read_only'] is False
    assert step['payload'] == {
        'action': 'create-sandbox', 'owner': 'alice', 'size': 'small',
    }
    assert step['rollback_kind'] == 'diagnostic'
    assert step['rollback_payload'] == {'action': 'destroy-sandbox'}


def test_cost_review_template_rendering():
    rendered = render_template('cost-review', {'provider': 'aws'})
    assert rendered['inputs'] == {'provider': 'aws'}
    assert rendered['estimated_monthly_usd'] == 0.0

    steps = rendered['steps']
    assert [step['kind'] for step in steps] == ['cost_estimate', 'diagnostic']
    assert steps[0]['payload']['resources'][0]['provider'] == 'aws'
    assert steps[0]['payload']['resources'][0]['id'] == 'review-aws'
    assert steps[1]['depends_on'] == [steps[0]['id']]
    assert steps[1]['payload']['provider'] == 'aws'

    assert render_template('cost-review', {})['inputs'] == {'provider': 'all'}


def test_quota_defaults_and_to_dict():
    quota = Quota('alpha')
    assert quota.to_dict() == {
        'tenant': 'alpha',
        'max_environments': 5,
        'max_monthly_usd': 200.0,
        'enabled': True,
    }
    assert quota['tenant'] == 'alpha'
    assert quota.get('missing') is None

    custom = Quota('beta', max_environments='2', max_monthly_usd='15.50', enabled=False)
    assert custom.to_dict() == {
        'tenant': 'beta',
        'max_environments': 2,
        'max_monthly_usd': 15.5,
        'enabled': False,
    }


def test_quota_store_tenant_isolation_and_clear():
    store = QuotaStore()
    alpha = store.add(Quota('alpha', 2, 20))
    store.add(Quota('beta', 9, 900))
    store.add({'tenant': 'gamma', 'max_environments': 1})

    assert store.for_tenant('alpha').to_dict() == alpha.to_dict()
    assert store.for_tenant('beta').max_environments == 9
    assert store.for_tenant('missing') is None

    # Callers only get copies.
    alpha.max_environments = 99
    assert store.for_tenant('alpha').max_environments == 2
    with pytest.raises(ValueError):
        store.add({'max_environments': 1})
    with pytest.raises(TypeError):
        store.add('not a quota')

    store.clear('alpha')
    assert store.for_tenant('alpha') is None
    assert store.for_tenant('beta').tenant == 'beta'
    store.clear()
    assert store.for_tenant('beta') is None


def test_check_quota_default_limits_and_denial_reasons():
    allowed = check_quota('alpha', 5, 200)
    assert allowed == {
        'allowed': True,
        'tenant': 'alpha',
        'active_environments': 5,
        'max_environments': 5,
        'estimated_monthly_usd': 200.0,
        'max_monthly_usd': 200.0,
        'reasons': [],
    }

    env_denied = check_quota('alpha', 6, 10)
    assert env_denied['allowed'] is False
    assert len(env_denied['reasons']) == 1
    assert 'environments' in env_denied['reasons'][0]

    cost_denied = check_quota('alpha', 1, 200.01)
    assert cost_denied['allowed'] is False
    assert len(cost_denied['reasons']) == 1
    assert 'USD' in cost_denied['reasons'][0]

    both = check_quota('alpha', 99, 999)
    assert both['allowed'] is False
    assert len(both['reasons']) == 2

    # Invalid numeric values fall back to safe values rather than crashing.
    safe = check_quota('alpha', 'bad', 'bad')
    assert safe['active_environments'] == 0
    assert safe['estimated_monthly_usd'] == 0.0
    assert safe['allowed'] is True


def test_check_quota_custom_and_disabled():
    quota_store.add(Quota('alpha', max_environments=2, max_monthly_usd=15))

    denied = check_quota('alpha', 3, 10)
    assert denied['allowed'] is False
    assert denied['max_environments'] == 2
    assert denied['max_monthly_usd'] == 15.0

    allowed = check_quota('alpha', 2, 15)
    assert allowed['allowed'] is True

    quota_store.add(Quota('disabled', 0, 0, enabled=False))
    ignored = check_quota('disabled', 50, 5000)
    assert ignored['allowed'] is True
    assert ignored['reasons'] == []

    # Other tenants keep the default quota.
    assert check_quota('beta', 5, 200)['allowed'] is True
    assert check_quota('beta', 6, 200)['allowed'] is False


def test_request_environment_allowed_shape_and_context():
    result = request_environment('alpha', 'preview-env', {'service': 'api'}, 2)

    assert set(result) == {'allowed', 'reason', 'quota', 'template', 'workflow'}
    assert result['allowed'] is True
    assert result['reason'] == 'within tenant quota'
    assert result['quota']['active_environments'] == 3
    assert result['quota']['tenant'] == 'alpha'
    assert result['template']['name'] == 'preview-env'

    assert set(result['workflow']) == {'name', 'steps', 'context'}
    assert result['workflow']['name'] == 'preview-env'
    assert result['workflow']['context'] == {
        'tenant': 'alpha',
        'service': 'api',
        'branch': 'main',
        'ttl_hours': 24,
        'region': 'ap-south-1',
    }
    steps = _steps_by_id(result['workflow'])
    assert steps['create-preview']['approval_required'] is True
    assert steps['create-preview']['payload']['ttl_hours'] == 24
    assert steps['smoke-test']['depends_on'] == ['create-preview']


def test_request_environment_denied_still_returns_plan():
    quota_store.add(Quota('alpha', max_environments=2, max_monthly_usd=100))

    result = request_environment('alpha', 'preview-env', {'service': 'api'}, 2)

    assert result['allowed'] is False
    assert 'exceeds' in result['reason']
    assert result['quota']['reasons'] == result['reason'].split('; ')
    # The plan is still available for review even though it was denied.
    assert result['template']['inputs']['service'] == 'api'
    assert result['workflow']['steps']
    assert result['workflow']['context']['tenant'] == 'alpha'


def test_request_environment_sandbox_and_cost_denial():
    result = request_environment('beta', 'sandbox', {'owner': 'alice', 'size': 'large'})
    assert result['allowed'] is True
    assert result['workflow']['context']['owner'] == 'alice'
    assert result['workflow']['context']['size'] == 'large'

    quota_store.add(Quota('beta', max_environments=10, max_monthly_usd=5))
    denied = request_environment('beta', 'sandbox', {'owner': 'alice'})
    assert denied['allowed'] is False
    assert 'USD' in denied['reason']
    assert denied['quota']['estimated_monthly_usd'] == 10.0


def test_request_environment_validates_inputs_before_quota():
    with pytest.raises(ValueError, match='service'):
        request_environment('alpha', 'preview-env', {})
    with pytest.raises(ValueError, match='Unknown'):
        request_environment('alpha', 'nope', {})
