"""Tests for opt-in, isolated external policy engine adapters."""

import hashlib
import json

import pytest

from app import inventory, policy
from app import policy_engines as engines
from app.policy_engines import (
    ENGINES_ENV,
    KINDS,
    MAX_FINDINGS,
    MAX_RESPONSE_BYTES,
    TIMEOUT_SECONDS,
    Engine,
    EngineError,
    _normalise_findings,
    _safe_url,
    _valid_url,
    delete_engine,
    evaluation_plan,
    evaluate,
    get_engine,
    list_engines,
    load_errors,
    register_adapter,
    register_engine,
    reset,
    set_enabled,
)

TENANT = 'engine-tenant'


@pytest.fixture(autouse=True)
def isolated_engines(monkeypatch):
    """Isolate env config, module state and any injected transport."""

    monkeypatch.delenv(ENGINES_ENV, raising=False)
    original_post = engines._post
    engines.reset()
    yield
    engines._post = original_post
    engines.reset()


def _register(name='opa-main', kind='opa', endpoint='https://opa.example/v1', **kwargs):
    return register_engine(name, kind, endpoint, **kwargs)


def _post_returning(payload):
    def fake_post(url, body, timeout):
        return payload

    return fake_post


def test_constants_and_canonical_json():
    assert ENGINES_ENV == 'PEACLOUD_POLICY_ENGINES'
    assert KINDS == ('opa', 'cedar', 'custodian')
    assert (MAX_RESPONSE_BYTES, MAX_FINDINGS, TIMEOUT_SECONDS) == (262144, 500, 5)
    assert engines._LOOPBACK_HOSTS == frozenset({'localhost', '127.0.0.1'})
    assert EngineError('bad config').status == 400
    assert EngineError('remote failed', 502).status == 502
    assert engines._canonical({'b': 1, 'a': 2}) == '{"a":2,"b":1}'


def test_valid_url_allows_https_and_loopback_http():
    assert _valid_url('https://opa.example.com/v1')
    assert _valid_url('https://opa.example.com:8443/v1?policy=main')
    assert _valid_url('http://localhost:8181/v1')
    assert _valid_url('http://127.0.0.1:8181')


def test_valid_url_rejects_unsafe_schemes_userinfo_and_malformed():
    for value in (
        'http://remote.example/v1',
        'file:///etc/passwd',
        'ftp://opa.example/v1',
        'ws://localhost/v1',
        'https://user:pass@opa.example/v1',
        'http://user@localhost/v1',
        'https://',
        'not a url',
        None,
        123,
        'http://[::1',
    ):
        assert _valid_url(value) is False


def test_safe_endpoint_never_includes_userinfo_query_or_fragment():
    endpoint = 'https://user:pass@opa.example.com/v1?token=abc#fragment'
    record = Engine('eng', 'opa', endpoint, created_at=1.0).to_dict()

    assert record['safe_endpoint'] == 'https://opa.example.com/v1'
    assert record['endpoint'] == record['safe_endpoint']
    assert record['valid'] is False
    assert set(record) == {
        'name', 'kind', 'endpoint', 'safe_endpoint', 'valid',
        'enabled', 'description', 'created_at',
    }
    dumped = json.dumps(record)
    assert 'user:pass' not in dumped
    assert 'token=abc' not in dumped
    assert 'fragment' not in dumped
    assert _safe_url('https://u:p@e.example/a?x=1') == 'https://e.example/a'


def test_env_entries_are_loaded_lazily():
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(ENGINES_ENV, json.dumps([
        {'name': 'env-opa', 'kind': 'opa', 'endpoint': 'https://env.example/v1',
         'enabled': True, 'description': 'from env'},
    ]))
    try:
        records = list_engines()
        assert [record['name'] for record in records] == ['env-opa']
        assert records[0]['enabled'] is True
        assert records[0]['kind'] == 'opa'
        assert load_errors() == []
    finally:
        monkeypatch.undo()


def test_env_entry_requires_explicit_enabled_true():
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(ENGINES_ENV, json.dumps([
        {'name': 'idle', 'kind': 'cedar', 'endpoint': 'https://cedar.example/v1'},
    ]))
    try:
        assert list_engines()[0]['enabled'] is False
        with pytest.raises(EngineError) as exc:
            evaluate(TENANT, 'idle', resources=[])
        assert exc.value.status == 403
    finally:
        monkeypatch.undo()


def test_env_invalid_json_is_recorded_without_raising():
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(ENGINES_ENV, '{not json')
    try:
        assert list_engines() == []
        assert any(ENGINES_ENV in message for message in load_errors())
    finally:
        monkeypatch.undo()


def test_env_non_list_is_recorded_without_raising():
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(ENGINES_ENV, '{"name": "not-a-list"}')
    try:
        assert list_engines() == []
        assert any('JSON list' in message for message in load_errors())
    finally:
        monkeypatch.undo()


def test_env_invalid_entries_are_skipped_and_recorded():
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(ENGINES_ENV, json.dumps([
        {'name': 'good', 'kind': 'opa', 'endpoint': 'https://good.example/v1',
         'enabled': True},
        {'name': 'bad-kind', 'kind': 'reggie', 'endpoint': 'https://x.example'},
        {'name': 'bad-url', 'kind': 'opa', 'endpoint': 'file:///etc/passwd'},
        {'name': 'bad-enabled', 'kind': 'opa', 'endpoint': 'https://x.example',
         'enabled': 'true'},
        'not-a-dict',
    ]))
    try:
        assert [record['name'] for record in list_engines()] == ['good']
        errors = load_errors()
        assert len(errors) == 4
        assert any('engines[1]' in message for message in errors)
        assert any('engines[3]' in message for message in errors)
    finally:
        monkeypatch.undo()


def test_env_duplicate_name_is_recorded():
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(ENGINES_ENV, json.dumps([
        {'name': 'dup', 'kind': 'opa', 'endpoint': 'https://a.example'},
        {'name': 'dup', 'kind': 'cedar', 'endpoint': 'https://b.example',
         'enabled': True},
    ]))
    try:
        assert len(list_engines()) == 1
        assert any('duplicate' in message for message in load_errors())
    finally:
        monkeypatch.undo()


def test_reset_allows_env_config_to_be_reloaded(monkeypatch):
    first = [{'name': 'first', 'kind': 'opa', 'endpoint': 'https://a.example'}]
    second = [{'name': 'second', 'kind': 'cedar', 'endpoint': 'https://b.example'}]
    monkeypatch.setenv(ENGINES_ENV, json.dumps(first))
    assert [record['name'] for record in list_engines()] == ['first']

    reset()
    monkeypatch.setenv(ENGINES_ENV, json.dumps(second))
    assert [record['name'] for record in list_engines()] == ['second']


def test_register_engine_defaults_to_disabled():
    record = _register(description=' External OPA ')
    assert record['enabled'] is False
    assert record['description'] == 'External OPA'
    assert record['valid'] is True
    assert isinstance(record['created_at'], float)


def test_register_engine_validation_errors():
    for bad_name in ('', 'a b', 'a/b', 'x' * 65, None):
        with pytest.raises(EngineError) as exc:
            register_engine(bad_name, 'opa', 'https://x.example')
        assert exc.value.status == 400
    with pytest.raises(EngineError) as exc:
        _register(name='bad-kind', kind='reggie')
    assert exc.value.status == 400
    for endpoint in ('http://remote.example/v1', 'file:///etc/passwd',
                     'https://u:p@x.example', 'https://'):
        with pytest.raises(EngineError) as exc:
            _register(name='bad-endpoint', endpoint=endpoint)
        assert exc.value.status == 400
    assert list_engines() == []


def test_register_engine_duplicate_raises_409():
    _register()
    with pytest.raises(EngineError) as exc:
        _register(endpoint='https://other.example/v1')
    assert exc.value.status == 409
    assert len(list_engines()) == 1


def test_list_get_and_delete_return_detached_records():
    _register('z-engine')
    _register('a-engine')
    assert [record['name'] for record in list_engines()] == ['a-engine', 'z-engine']

    records = list_engines()
    records[0]['enabled'] = True
    assert get_engine('a-engine').enabled is False

    engine = get_engine('a-engine')
    engine.enabled = True
    assert get_engine('a-engine').enabled is False

    assert delete_engine('a-engine') is True
    assert delete_engine('a-engine') is False
    assert get_engine('a-engine') is None


def test_set_enabled_toggles_and_rejects_unknown():
    _register('opa-main', enabled=False)
    assert set_enabled('opa-main', True)['enabled'] is True
    assert get_engine('opa-main').enabled is True
    assert set_enabled('opa-main', False)['enabled'] is False
    with pytest.raises(EngineError) as exc:
        set_enabled('missing', True)
    assert exc.value.status == 404


def test_registry_is_global_but_evaluation_is_tenant_scoped():
    seen = []

    def adapter(engine, tenant, resources):
        seen.append((tenant, engine.name, resources))
        return {'findings': []}

    register_adapter('opa', adapter)
    _register(enabled=True)
    for tenant in ('tenant-a', 'tenant-b'):
        result = evaluate(tenant, 'opa-main', resources=[{'id': 'r1', 'tenant': tenant}])
        assert result['tenant'] == tenant

    assert [item[0] for item in seen] == ['tenant-a', 'tenant-b']
    assert [item[2][0]['tenant'] for item in seen] == ['tenant-a', 'tenant-b']
    assert len(list_engines()) == 1


def test_register_adapter_validation_and_override():
    with pytest.raises(EngineError) as exc:
        register_adapter('unknown', lambda *_: {})
    assert exc.value.status == 400
    with pytest.raises(EngineError) as exc:
        register_adapter('opa', 'not-callable')
    assert exc.value.status == 400

    register_adapter('cedar', lambda *_: {'findings': [
        {'message': 'override used', 'severity': 'medium'},
    ]})
    _register('cedar-main', kind='cedar', endpoint='https://cedar.example', enabled=True)
    result = evaluate(TENANT, 'cedar-main', resources=[])
    assert result['kind'] == 'cedar'
    assert result['findings'][0]['message'] == 'override used'


def test_evaluate_unknown_engine_is_404():
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'missing', resources=[])
    assert exc.value.status == 404


def test_evaluate_disabled_engine_is_403():
    _register('opa-main', enabled=False)
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'opa-main', resources=[])
    assert exc.value.status == 403
    assert 'engine is disabled; enable it explicitly' in str(exc.value)
    assert 'opa-main' in str(exc.value)


def test_evaluate_requires_nonempty_tenant():
    for tenant in ('', '   ', None, 42):
        with pytest.raises(EngineError) as exc:
            evaluate(tenant, 'opa-main', resources=[])
        assert exc.value.status == 400


def test_evaluate_adapter_error_is_502():
    register_adapter('cedar', lambda *_: {'error': 'upstream timeout'})
    _register('cedar-main', kind='cedar', endpoint='https://cedar.example', enabled=True)
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'cedar-main', resources=[])
    assert exc.value.status == 502
    assert 'upstream timeout' in str(exc.value)


def test_evaluate_adapter_exception_is_502():
    def broken(engine, tenant, resources):
        raise RuntimeError('adapter exploded')

    register_adapter('cedar', broken)
    _register('cedar-main', kind='cedar', endpoint='https://cedar.example', enabled=True)
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'cedar-main', resources=[])
    assert exc.value.status == 502
    assert 'RuntimeError' in str(exc.value)


def test_evaluate_defaults_resources_from_inventory(monkeypatch):
    resources = [{'id': 'r1', 'tenant': TENANT, 'name': 'vm'}]
    monkeypatch.setattr(inventory, 'resource_dicts', lambda tenant: resources)
    seen = {}

    def adapter(engine, tenant, supplied):
        seen['resources'] = supplied
        return {'findings': [{'message': 'm', 'severity': 'low'}]}

    register_adapter('opa', adapter)
    _register(enabled=True)
    result = evaluate(TENANT, 'opa-main')
    assert seen['resources'] == resources
    assert result['count'] == 1


def test_evaluate_validates_resources_and_skips_non_dicts():
    _register(enabled=True)
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'opa-main', resources='not-a-list')
    assert exc.value.status == 400

    seen = {}

    def adapter(engine, tenant, resources):
        seen['resources'] = resources
        return {'findings': []}

    register_adapter('opa', adapter)
    evaluate(TENANT, 'opa-main', resources=[{'id': 'r1'}, 'skip', None])
    assert seen['resources'] == [{'id': 'r1'}]


def test_http_adapter_sends_canonical_body_header_and_accepts_list(monkeypatch):
    calls = []

    def fake_post(url, body, timeout):
        calls.append((url, body, timeout))
        return b'[{"message":"deny all","severity":"HIGH","rule":"r1"}]'

    monkeypatch.setattr(engines, '_post', fake_post)
    _register(enabled=True)
    resources = [{'id': 'vm-1', 'name': 'web'}]
    result = evaluate(TENANT, 'opa-main', resources=resources)

    expected = json.dumps(
        {'tenant': TENANT, 'resources': resources, 'kind': 'opa'},
        sort_keys=True, separators=(',', ':'),
    )
    assert calls == [('https://opa.example/v1', expected.encode('utf-8'), TIMEOUT_SECONDS)]
    assert engines._REQUEST_HEADERS['X-PeaCloud-Engine'] == 'opa-main'
    assert result['engine'] == 'opa-main'
    assert result['count'] == 1
    assert result['findings'][0]['severity'] == 'high'
    assert result['findings'][0]['rule'] == 'r1'
    assert result['read_only'] is True
    assert result['external'] is True
    assert result['error'] == ''


def test_http_adapter_accepts_dict_response_and_sanitizes_resources(monkeypatch):
    captured = {}

    def fake_post(url, body, timeout):
        captured['body'] = json.loads(body)
        return json.dumps({'findings': [{'message': 'm', 'severity': 'info'}]}).encode()

    monkeypatch.setattr(engines, '_post', fake_post)
    _register(enabled=True)
    resources = [{
        'id': 'vm-1',
        'api_key': 'do-not-send',
        'tags': {'secret_token': 'hidden', 'owner': 'ops'},
    }]
    result = evaluate(TENANT, 'opa-main', resources=resources)

    assert captured['body']['tenant'] == TENANT
    assert captured['body']['resources'] == [{'id': 'vm-1', 'tags': {'owner': 'ops'}}]
    assert 'do-not-send' not in json.dumps(captured['body'])
    assert result['count'] == 1


def test_http_adapter_oversized_response_is_502(monkeypatch):
    monkeypatch.setattr(engines, '_post', _post_returning(b'x' * (MAX_RESPONSE_BYTES + 1)))
    _register(enabled=True)
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'opa-main', resources=[])
    assert exc.value.status == 502
    assert 'exceeds' in str(exc.value)


def test_http_adapter_invalid_json_response_is_502(monkeypatch):
    monkeypatch.setattr(engines, '_post', _post_returning(b'{not json'))
    _register(enabled=True)
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'opa-main', resources=[])
    assert exc.value.status == 502
    assert 'invalid engine response JSON' in str(exc.value)


def test_http_adapter_transport_failure_is_502(monkeypatch):
    def failing_post(url, body, timeout):
        raise OSError('connection refused')

    monkeypatch.setattr(engines, '_post', failing_post)
    _register(enabled=True)
    with pytest.raises(EngineError) as exc:
        evaluate(TENANT, 'opa-main', resources=[])
    assert exc.value.status == 502
    assert 'connection refused' in str(exc.value)


def test_normalise_drops_malformed_and_normalizes_severity():
    raw = [
        None,
        'text',
        {},
        {'message': '', 'severity': 'high'},
        {'message': 123, 'severity': 'high'},
        {'message': 'bad severity', 'severity': 'NOT-A-SEVERITY'},
        {'message': '  Upper case message  ', 'severity': 'CRITICAL'},
        {'message': 'lowercase', 'severity': 'Low'},
    ]
    findings = _normalise_findings(raw, TENANT, 'opa-main')
    assert len(findings) == 2
    assert [item['severity'] for item in findings] == ['critical', 'low']
    assert findings[0]['message'] == 'Upper case message'


def test_normalise_ids_are_deterministic_and_prefixed():
    raw = [{'message': 'm', 'severity': 'low', 'rule': 'r'}]
    first = _normalise_findings(raw, TENANT, 'opa-main')
    second = _normalise_findings(raw, TENANT, 'opa-main')
    digest = hashlib.sha256(f'{TENANT}:opa-main:0:m'.encode('utf-8')).hexdigest()[:16]

    assert first[0]['id'] == second[0]['id'] == f'engine:opa-main:{digest}'
    assert _normalise_findings(raw, 'other-tenant', 'opa-main')[0]['id'] != first[0]['id']
    changed = [{'message': 'other', 'severity': 'low', 'rule': 'r'}]
    assert _normalise_findings(changed, TENANT, 'opa-main')[0]['id'] != first[0]['id']


def test_normalise_evidence_is_sanitized_and_detached():
    evidence = {
        'api_key': 'x',
        'nested': [{'password': 'p'}],
        'owner': 'ops',
        'apiKey': 'y',
    }
    findings = _normalise_findings(
        [{'message': 'm', 'severity': 'info', 'evidence': evidence}], TENANT, 'opa-main'
    )
    assert findings[0]['evidence'] == {'nested': [{}], 'owner': 'ops'}
    assert evidence['api_key'] == 'x'
    findings[0]['evidence']['owner'] = 'changed'
    assert evidence['owner'] == 'ops'


def test_normalise_caps_findings():
    raw = [
        {'message': f'm{index}', 'severity': 'info', 'rule': f'r{index:04d}'}
        for index in range(MAX_FINDINGS + 10)
    ]
    assert len(_normalise_findings(raw, TENANT, 'opa-main')) == MAX_FINDINGS


def test_normalise_sorts_findings_deterministically():
    raw = [
        {'message': 'c', 'severity': 'info', 'rule': 'z'},
        {'message': 'a', 'severity': 'low', 'rule': 'b'},
        {'message': 'b', 'severity': 'critical', 'rule': 'a'},
        {'message': 'd', 'severity': 'high', 'rule': 'a'},
    ]
    findings = _normalise_findings(raw, TENANT, 'opa-main')
    assert [(item['severity'], item['rule']) for item in findings] == [
        ('critical', 'a'), ('high', 'a'), ('low', 'b'), ('info', 'z'),
    ]


def test_findings_shape_is_read_only_and_store_is_untouched(monkeypatch):
    before = policy.finding_store.for_tenant(TENANT)

    def forbidden(*args, **kwargs):
        pytest.fail('external findings must never be written to the finding store')

    monkeypatch.setattr(policy.finding_store, 'add_many', forbidden)
    register_adapter('opa', lambda *_: {'findings': [{'message': 'm', 'severity': 'low'}]})
    _register(enabled=True)
    result = evaluate(TENANT, 'opa-main', resources=[])

    finding = result['findings'][0]
    assert set(finding) == {
        'id', 'tenant', 'rule', 'severity', 'resource_id', 'resource_name',
        'message', 'proposed_action', 'evidence', 'created_at', 'read_only',
    }
    assert finding['tenant'] == TENANT
    assert finding['rule'] == 'opa-main'
    assert finding['resource_id'] == ''
    assert finding['resource_name'] == ''
    assert finding['proposed_action'] is None
    assert finding['read_only'] is True
    assert policy.finding_store.for_tenant(TENANT) == before


def test_evaluation_plan_is_read_only_and_contacts_nothing(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('evaluation plan must not contact an engine')

    monkeypatch.setattr(engines, '_post', forbidden)
    _register(enabled=True)
    _register('cedar-x', kind='cedar', endpoint='https://cedar.example', enabled=False)

    plan = evaluation_plan(TENANT)
    assert plan['tenant'] == TENANT
    assert plan['note'] == 'No engine is contacted by this plan.'
    assert plan['read_only'] is True
    assert [item['name'] for item in plan['engines']] == ['cedar-x', 'opa-main']
    assert plan['engines'][0]['enabled'] is False
    assert plan['engines'][1]['enabled'] is True
    assert plan['engines'][1]['valid'] is True
    assert plan['engines'][1]['safe_endpoint'] == 'https://opa.example/v1'


def test_reset_clears_registry_adapters_and_errors(monkeypatch):
    monkeypatch.setenv(ENGINES_ENV, json.dumps([
        {'name': 'env-engine', 'kind': 'opa', 'endpoint': 'https://env.example'},
    ]))
    register_adapter('opa', lambda *_: {'findings': []})
    _register('local-engine', enabled=True)
    assert len(list_engines()) == 2

    reset()
    assert engines.ADAPTERS == {}
    assert engines._LOADED is False
    monkeypatch.delenv(ENGINES_ENV, raising=False)
    assert list_engines() == []
    assert load_errors() == []
