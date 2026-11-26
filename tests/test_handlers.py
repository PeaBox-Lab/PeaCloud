"""Tests for the handler registry, built-in handlers and worker dispatch."""

import base64
import hashlib
import json

import pytest

import app.handlers as handlers
from app.handlers import (
    Handler,
    execute,
    get_handler,
    list_handlers,
    register,
    registry,
    unregister,
)
from app.handlers.builtin import (
    BUILTIN_HANDLERS,
    RATE_CARD,
    register_builtin_handlers,
)

BUILTIN_KINDS = {
    'discovery', 'inventory-refresh', 'diagnostic', 'test-fail',
    'json_validate', 'json_diff', 'jwt_decode', 'hash', 'uuid',
    'cron_parse', 'tag_audit', 'log_redact', 'cost_estimate', 'idle_check',
}


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    """Mutate the shared dict in place so modules holding a reference see it."""

    saved = dict(registry)
    registry.clear()
    monkeypatch.delenv('PEACLOUD_DRY_RUN', raising=False)
    yield
    registry.clear()
    registry.update(saved)


# ---------------------------------------------------------------------------
# Registry behaviour
# ---------------------------------------------------------------------------

def test_list_handlers_includes_all_14_kinds():
    register_builtin_handlers()
    catalog = list_handlers()
    assert len(catalog) == 14
    assert {item['name'] for item in catalog} == BUILTIN_KINDS
    for item in catalog:
        assert set(item) == {'name', 'description', 'read_only', 'example'}
        assert item['description']
        assert item['read_only'] is True
        assert isinstance(item['example'], dict)


@pytest.mark.parametrize('bad_name', [
    '', '1bad', 'Bad', 'Bad-Name', 'bad name', 'bad.name', 'bad/name',
    'bad\nname', 'bad_name!',
])
def test_invalid_handler_names_rejected(bad_name):
    with pytest.raises(ValueError):
        register(Handler(name=bad_name, func=lambda payload: {}, description='bad'))


def test_hyphenated_and_underscore_names_accepted():
    for name in ('inventory-refresh', 'json_validate'):
        register(Handler(name=name, func=lambda payload: {}, description=name))
        assert get_handler(name) is not None


def test_unregister_removes_handler():
    handler = Handler(name='temporary', func=lambda payload: {}, description='temp')
    register(handler)
    assert unregister('temporary') is handler
    assert get_handler('temporary') is None
    assert unregister('temporary') is None


def test_unknown_kind_raises_key_error():
    assert get_handler('does-not-exist') is None
    with pytest.raises(KeyError):
        execute('does-not-exist', {})


def test_payload_must_be_a_dict():
    register(Handler(name='needs_dict', func=lambda payload: {}, description='dict only'))
    with pytest.raises(TypeError):
        execute('needs_dict', ['not', 'a', 'dict'])


@pytest.mark.parametrize('bad_result', ['text', 42, None, {1, 2}])
def test_result_must_be_json_serializable_dict_or_list(bad_result):
    register(Handler(name='bad_result', func=lambda payload: bad_result, description='bad'))
    with pytest.raises(TypeError):
        execute('bad_result', {})


@pytest.mark.parametrize('good_result', [{'ok': True}, [{'ok': True}]])
def test_dict_and_list_results_allowed(good_result):
    register(Handler(name='good_result', func=lambda payload: good_result, description='good'))
    assert execute('good_result', {}) == good_result


def test_dry_run_does_not_invoke_handler_and_uses_example():
    calls = []
    register(Handler(
        name='dry_example',
        func=lambda payload: calls.append(payload) or {'ran': True},
        description='example preview',
        example={'sample': 1},
    ))
    result = execute('dry_example', {'anything': 1}, dry_run=True)
    assert result == {
        'dry_run': True,
        'kind': 'dry_example',
        'preview': {'sample': 1},
    }
    assert calls == []


def test_dry_run_falls_back_to_description_preview():
    calls = []
    register(Handler(
        name='dry_fallback',
        func=lambda payload: calls.append(payload) or {'ran': True},
        description='describes the work',
        read_only=False,
    ))
    result = execute('dry_fallback', {}, dry_run=True)
    assert result == {
        'dry_run': True,
        'kind': 'dry_fallback',
        'preview': {'description': 'describes the work', 'read_only': False},
    }
    assert calls == []


# ---------------------------------------------------------------------------
# Built-in handlers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('kind,message', [
    ('discovery', 'Discovery complete'),
    ('inventory-refresh', 'Inventory refreshed'),
    ('diagnostic', 'Diagnostics complete'),
])
def test_legacy_handlers_preserved(kind, message):
    register_builtin_handlers()
    assert execute(kind, {}) == {'message': message}


def test_test_fail_handler_raises():
    register_builtin_handlers()
    with pytest.raises(RuntimeError, match='Synthetic failure'):
        execute('test-fail', {})


VALID_BUILTIN_CASES = [
    ('json_validate', {'text': '{"a": 1}'}),
    ('json_diff', {'left': {'a': 1}, 'right': {'a': 2}}),
    ('jwt_decode', {'token': 'eyJhbGciOiJub25lIn0.eyJzdWIiOiJkZW1vIn0.'}),
    ('hash', {'text': 'hello', 'algorithm': 'sha256'}),
    ('uuid', {'count': 3}),
    ('cron_parse', {'expression': '*/15 * * * *'}),
    ('tag_audit', {'resources': [], 'required_tags': ['owner']}),
    ('log_redact', {'text': 'mail bob@example.com', 'extra_patterns': []}),
    ('cost_estimate', {'resources': [{'id': 'vm-1', 'type': 'Virtual machine'}]}),
    ('idle_check', {'resources': [{'id': 'vm-1', 'metrics': {'cpu_avg_pct': 50}}]}),
]


@pytest.mark.parametrize('kind,payload', VALID_BUILTIN_CASES)
def test_every_builtin_accepts_valid_and_example_payloads(kind, payload):
    register_builtin_handlers()
    example = next(item.example for item in BUILTIN_HANDLERS if item.name == kind)
    assert isinstance(execute(kind, payload), (dict, list))
    assert isinstance(execute(kind, example), (dict, list))


INVALID_BUILTIN_CASES = [
    ('json_diff', {'left': {'a': 1}}),
    ('jwt_decode', {'token': 'not-a-jwt'}),
    ('hash', {'text': 'hello', 'algorithm': 'shake256'}),
    ('uuid', {'count': 'many'}),
    ('tag_audit', {'resources': {}}),
    ('log_redact', {'text': 'x', 'extra_patterns': ['(']}),
    ('cost_estimate', {'resources': 'vm-1'}),
    ('idle_check', {'resources': [7]}),
    ('discovery', ['bad payload']),
]


@pytest.mark.parametrize('kind,payload', INVALID_BUILTIN_CASES)
def test_builtins_reject_invalid_payloads(kind, payload):
    register_builtin_handlers()
    with pytest.raises((ValueError, TypeError)):
        execute(kind, payload)


@pytest.mark.parametrize('kind,payload', [
    ('json_validate', {'text': '{oops'}),
    ('cron_parse', {'expression': '61 * * * *'}),
])
def test_builtins_report_invalid_input_without_raising(kind, payload):
    register_builtin_handlers()
    result = execute(kind, payload)
    assert result['valid'] is False
    if kind == 'cron_parse':
        assert result['expression'] == payload['expression']
    else:
        assert result['error']


def test_json_validate():
    register_builtin_handlers()
    assert execute('json_validate', {'text': '[1, 2]'}) == {
        'valid': True, 'error': None, 'root_type': 'array',
    }
    assert execute('json_validate', {'text': 'null'})['root_type'] == 'null'
    invalid = execute('json_validate', {'text': '{oops'})
    assert invalid['valid'] is False and isinstance(invalid['error'], str)


def test_json_diff_nested():
    register_builtin_handlers()
    result = execute('json_diff', {
        'left': {'a': 1, 'nested': {'x': [1, 2]}},
        'right': {'a': 2, 'nested': {'x': [1, 3]}, 'extra': True},
    })
    assert result['equal'] is False
    assert [change['path'] for change in result['changes']] == [
        '$.a', '$.nested.x[1]', '$.extra',
    ]
    assert result['changes'][1]['left'] == 2
    assert result['changes'][1]['right'] == 3
    assert execute('json_diff', {'left': {'a': [1]}, 'right': {'a': [1]}}) == {
        'equal': True, 'changes': [],
    }


def test_jwt_decode_ignores_signature():
    register_builtin_handlers()

    def segment(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode('utf-8')).decode('ascii').rstrip('=')

    header = {'alg': 'HS256', 'typ': 'JWT'}
    claims = {'sub': 'demo'}
    token = f'{segment(header)}.{segment(claims)}.signature-must-not-leak'
    result = execute('jwt_decode', {'token': token})
    assert result == {'header': header, 'payload': claims}
    assert 'signature-must-not-leak' not in json.dumps(result)


def test_hash_uses_hashlib_without_new_dependencies():
    register_builtin_handlers()
    assert execute('hash', {'text': 'hello'}) == {
        'algorithm': 'sha256',
        'hexdigest': hashlib.sha256(b'hello').hexdigest(),
    }
    assert execute('hash', {'text': 'hello', 'algorithm': 'sha512'})['hexdigest'] == (
        hashlib.sha512(b'hello').hexdigest()
    )


def test_uuid_count_is_clamped():
    register_builtin_handlers()
    assert len(execute('uuid', {'count': 0})['ids']) == 1
    ids = execute('uuid', {'count': 500})['ids']
    assert len(ids) == 100 and len(set(ids)) == 100
    assert all(isinstance(item, str) for item in ids)


def test_cron_parse_fields_and_description():
    register_builtin_handlers()
    result = execute('cron_parse', {'expression': '*/15 * * * *'})
    assert result['valid'] is True
    assert result['fields'] == {
        'minute': '*/15', 'hour': '*', 'day_of_month': '*',
        'month': '*', 'day_of_week': '*',
    }
    assert result['description'] == 'Every 15 minutes'
    scheduled = execute('cron_parse', {'expression': '0 9 * * 1-5'})
    assert scheduled['description'] == 'At 09:00 on day of week 1-5'
    assert execute('cron_parse', {'expression': '* * * *'})['valid'] is False


def test_tag_audit_findings():
    register_builtin_handlers()
    result = execute('tag_audit', {
        'resources': [
            {'id': 'vm-1', 'tags': {'owner': 'a', 'env': 'prod'}},
            {'id': 'vm-2', 'tags': {'owner': ''}},
            {'name': 'vm-3'},
        ],
        'required_tags': ['owner', 'env'],
    })
    assert result['total'] == 3
    assert result['compliant'] == 1
    assert result['findings'] == [
        {'id': 'vm-2', 'missing': ['owner', 'env']},
        {'id': 'vm-3', 'missing': ['owner', 'env']},
    ]


def test_log_redact_masks_secrets_and_custom_patterns():
    register_builtin_handlers()
    text = (
        'mail bob@example.com from 10.0.0.5 with Bearer abc.def.ghi '
        'and eyJaaaaaaaa.eyJbbbbbbbb.cccccccc plus SECRET-42'
    )
    result = execute('log_redact', {'text': text, 'extra_patterns': [r'SECRET-\d+']})
    assert result['matches'] == 5
    assert result['redacted'].count('[REDACTED]') == 5
    for secret in ('bob@example.com', '10.0.0.5', 'abc.def.ghi', 'SECRET-42'):
        assert secret not in result['redacted']
    with pytest.raises(ValueError, match='Invalid extra pattern'):
        execute('log_redact', {'text': 'x', 'extra_patterns': ['(']})


def test_cost_estimate_uses_static_rate_card():
    register_builtin_handlers()
    result = execute('cost_estimate', {'resources': [
        {'id': 'vm-1', 'type': 'Virtual machine'},
        {'id': 'db-1', 'type': 'Database'},
        {'id': 'disk-1', 'type': 'Storage'},
        {'id': 'other', 'type': 'Mystery'},
    ]})
    assert result['currency'] == 'USD'
    assert result['basis'] == 'static-rate-card-v1'
    assert result['estimated_monthly'] == 190.0
    assert RATE_CARD['virtual machine'] == 100.0
    assert result['items'][-1]['monthly_usd'] == 0.0


def test_idle_check_flags_low_cpu_or_zero_requests():
    register_builtin_handlers()
    result = execute('idle_check', {'resources': [
        {'id': 'vm-1', 'metrics': {'cpu_avg_pct': 2, 'requests_24h': 10}},
        {'id': 'vm-2', 'metrics': {'cpu_avg_pct': 50, 'requests_24h': 0}},
        {'id': 'vm-3', 'metrics': {'cpu_avg_pct': 60, 'requests_24h': 5}},
        {'id': 'vm-4'},
    ]})
    assert result['total'] == 4
    assert result['basis'] == 'provided-metrics-v1'
    assert result['idle'] == [
        {'id': 'vm-1', 'reason': 'cpu_avg_pct < 5'},
        {'id': 'vm-2', 'reason': 'requests_24h == 0'},
    ]


# ---------------------------------------------------------------------------
# Worker dispatch through the registry
# ---------------------------------------------------------------------------

def _job(kind='worker_echo', payload=None, metadata=None, cancel_requested=False):
    return {
        'id': 'job-1',
        'kind': kind,
        'payload': payload if payload is not None else {'x': 1},
        'priority': 'normal',
        'metadata': metadata if metadata is not None else {},
        'cancel_requested': cancel_requested,
    }


def _patch_queue(monkeypatch, worker, job):
    completed, failed, events = [], [], []
    monkeypatch.setattr(worker.queue, 'claim', lambda: job)
    monkeypatch.setattr(
        worker.queue, 'complete',
        lambda jid, result: completed.append((jid, result)) or {'status': 'succeeded'},
    )
    monkeypatch.setattr(
        worker.queue, 'fail',
        lambda jid, exc: failed.append((jid, exc)) or {'status': 'failed'},
    )
    monkeypatch.setattr(worker, 'log_event', lambda **kwargs: events.append(kwargs))
    return completed, failed, events


def test_worker_dispatch_uses_registered_handler(monkeypatch):
    import app.workers.worker as worker

    register(Handler(
        name='worker_echo',
        func=lambda payload: {'echo': payload},
        description='Echo the payload',
    ))
    completed, failed, events = _patch_queue(monkeypatch, worker, _job())

    assert worker.process_one() == {'status': 'succeeded'}
    assert completed == [('job-1', {'echo': {'x': 1}})]
    assert failed == []
    assert events[0]['action'] == 'job_start'
    assert events[0]['details']['kind'] == 'worker_echo'


def test_worker_dispatch_honours_job_dry_run_metadata(monkeypatch):
    import app.workers.worker as worker

    calls = []
    register(Handler(
        name='worker_echo',
        func=lambda payload: calls.append(payload) or {'ran': True},
        description='Echo the payload',
        example={'preview': True},
    ))
    job = _job(metadata={'dry_run': True})
    completed, failed, _ = _patch_queue(monkeypatch, worker, job)

    assert worker.process_one() == {'status': 'succeeded'}
    assert completed == [('job-1', {
        'dry_run': True,
        'kind': 'worker_echo',
        'preview': {'preview': True},
    })]
    assert calls == []
    assert failed == []


def test_worker_dispatch_honours_dry_run_env(monkeypatch):
    import app.workers.worker as worker

    monkeypatch.setenv('PEACLOUD_DRY_RUN', 'yes')
    register(Handler(
        name='worker_echo',
        func=lambda payload: {'ran': True},
        description='Echo the payload',
        example={'preview': True},
    ))
    completed, _, _ = _patch_queue(monkeypatch, worker, _job())

    assert worker.process_one() == {'status': 'succeeded'}
    assert completed[0][1]['dry_run'] is True


def test_worker_unknown_kind_fails_job(monkeypatch):
    import app.workers.worker as worker

    completed, failed, _ = _patch_queue(
        monkeypatch, worker, _job(kind='mystery-job')
    )

    assert worker.process_one() == {'status': 'failed'}
    assert completed == []
    assert len(failed) == 1
    assert isinstance(failed[0][1], ValueError)
    assert 'Unknown job kind: mystery-job' in str(failed[0][1])


def test_worker_cancelled_job_is_completed_without_running(monkeypatch):
    import app.workers.worker as worker

    calls = []
    register(Handler(
        name='worker_echo',
        func=lambda payload: calls.append(payload) or {'ran': True},
        description='Echo the payload',
    ))
    completed, failed, _ = _patch_queue(
        monkeypatch, worker, _job(cancel_requested=True)
    )

    assert worker.process_one() == {'status': 'succeeded'}
    assert completed == [('job-1', None)]
    assert failed == [] and calls == []
