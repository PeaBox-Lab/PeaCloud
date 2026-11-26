"""Offline tests for the PeaCloud SDK and CLI using httpx.MockTransport."""

import json

import httpx
import pytest

import pea.cli as cli
from pea import PeaCloudClient, PeaCloudError, __version__

JOB = {
    'id': 'job-123',
    'kind': 'diagnostic',
    'status': 'queued',
    'priority': 'high',
    'attempts': 0,
}
METRICS = (
    '# HELP peacloud_jobs_created_total Total jobs created\n'
    '# TYPE peacloud_jobs_created_total counter\n'
    'peacloud_jobs_created_total{kind="diagnostic"} 2.0\n'
)

# method name, positional args, expected HTTP method, expected path, response body
METHOD_CASES = [
    ('health', (), 'GET', '/api/health', {'status': 'ok', 'version': '0.18.0'}),
    ('resources', (), 'GET', '/api/resources', [{'id': 'vm-01'}]),
    ('jobs', (), 'GET', '/api/jobs', [JOB]),
    ('job', ('job-123',), 'GET', '/api/jobs/job-123', JOB),
    ('worker_status', (), 'GET', '/api/worker/status', {'queued': 1}),
    ('run_one', (), 'POST', '/api/worker/run-one', {'status': 'idle'}),
    ('cancel', ('job-123',), 'POST', '/api/jobs/job-123/cancel', JOB),
    ('retry', ('job-123',), 'POST', '/api/jobs/job-123/retry', JOB),
    ('audit', (), 'GET', '/api/audit', [{'action': 'job_enqueue'}]),
]
ALL_METHODS = [(name, args) for name, args, _, _, _ in METHOD_CASES] + [
    ('enqueue', ('diagnostic',)),
    ('metrics', ()),
]


def make_client(handler, **kwargs):
    """Inject a MockTransport-backed client into PeaCloudClient."""
    transport = httpx.MockTransport(handler)
    return PeaCloudClient(client=httpx.Client(transport=transport), **kwargs)


def json_handler(seen, payload, status=200):
    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=payload)
    return handler


# ---------------------------------------------------------------------------
# SDK
# ---------------------------------------------------------------------------

def test_package_exports():
    assert __version__ == '0.19.0'
    assert PeaCloudClient and PeaCloudError


def test_token_auth_headers():
    seen = []
    with make_client(json_handler(seen, {'status': 'ok'}), token='jwt-token') as client:
        assert client.health() == {'status': 'ok'}
    headers = seen[0].headers
    assert headers['authorization'] == 'Bearer jwt-token'
    assert 'x-role' not in headers
    assert 'x-tenant' not in headers


def test_dev_mode_auth_headers():
    seen = []
    with make_client(
        json_handler(seen, {'status': 'ok'}), role='operator', tenant='demo'
    ) as client:
        client.health()
    headers = seen[0].headers
    assert headers['x-role'] == 'operator'
    assert headers['x-tenant'] == 'demo'
    assert 'authorization' not in headers


def test_no_fabricated_credentials():
    seen = []
    with make_client(json_handler(seen, {'status': 'ok'})) as client:
        client.health()
    headers = seen[0].headers
    assert 'authorization' not in headers
    assert 'x-role' not in headers
    assert 'x-tenant' not in headers


def test_partial_dev_credentials_are_not_sent():
    seen = []
    with make_client(json_handler(seen, {'status': 'ok'}), role='operator') as client:
        client.health()
    headers = seen[0].headers
    assert 'authorization' not in headers
    assert 'x-role' not in headers
    assert 'x-tenant' not in headers


@pytest.mark.parametrize('name,args,method,path,payload', METHOD_CASES)
def test_sdk_methods(name, args, method, path, payload):
    seen = []
    with make_client(json_handler(seen, payload)) as client:
        assert getattr(client, name)(*args) == payload
    request = seen[0]
    assert request.method == method
    assert request.url.path == path


def test_metrics_returns_raw_text():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            text=METRICS,
            headers={'content-type': 'text/plain; version=0.0.4'},
        )

    with make_client(handler) as client:
        result = client.metrics()
    assert isinstance(result, str)
    assert result == METRICS
    assert seen[0].url.path == '/api/metrics'


@pytest.mark.parametrize('kwargs,expected', [
    ({}, {'max_attempts': '3', 'priority': 'normal'}),
    (
        {
            'max_attempts': 5,
            'idempotency_key': 'idem-1',
            'priority': 'high',
            'metadata': {'region': 'ap-south-1'},
        },
        {
            'max_attempts': '5',
            'priority': 'high',
            'idempotency_key': 'idem-1',
            'metadata': json.dumps({'region': 'ap-south-1'}),
        },
    ),
    (
        {'metadata': ['a', 'b']},
        {'max_attempts': '3', 'priority': 'normal', 'metadata': json.dumps(['a', 'b'])},
    ),
    (
        {'metadata': 'plain'},
        {'max_attempts': '3', 'priority': 'normal', 'metadata': 'plain'},
    ),
])
def test_enqueue_query_params(kwargs, expected):
    seen = []
    with make_client(json_handler(seen, JOB)) as client:
        assert client.enqueue('diagnostic', **kwargs) == JOB
    request = seen[0]
    assert request.method == 'POST'
    assert request.url.path == '/api/jobs/diagnostic'
    assert dict(request.url.params) == expected


@pytest.mark.parametrize('name,args', ALL_METHODS)
def test_sdk_errors_raise_peacloud_error(name, args):
    def handler(request):
        return httpx.Response(403, json={'detail': 'Permission denied'})

    with make_client(handler) as client:
        with pytest.raises(PeaCloudError) as excinfo:
            getattr(client, name)(*args)
    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == 'Permission denied'


def test_error_detail_can_be_structured():
    detail = {'message': 'bad input', 'field': 'metadata'}

    def handler(request):
        return httpx.Response(400, json={'detail': detail})

    with make_client(handler) as client:
        with pytest.raises(PeaCloudError) as excinfo:
            client.enqueue('test-fail', metadata={'bad': True})
    assert excinfo.value.status_code == 400
    assert excinfo.value.detail == detail


def test_error_detail_falls_back_to_raw_text():
    def handler(request):
        return httpx.Response(500, text='upstream exploded')

    with make_client(handler) as client:
        with pytest.raises(PeaCloudError) as excinfo:
            client.health()
    assert excinfo.value.status_code == 500
    assert excinfo.value.detail == 'upstream exploded'


def test_context_manager_closes_client():
    injected = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={'status': 'ok'})
    ))
    with PeaCloudClient(client=injected) as client:
        assert client.health() == {'status': 'ok'}
    assert injected.is_closed


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

CLI_ENV_KEYS = ('PEACLOUD_URL', 'PEACLOUD_TOKEN', 'PEACLOUD_ROLE', 'PEACLOUD_TENANT')


def run_cli(monkeypatch, handler, argv, env=None):
    """Run cli.main() with CLI env cleared and an injected MockTransport."""
    for key in CLI_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)

    seen = []
    constructed = {}
    real_client = PeaCloudClient

    def factory(**kwargs):
        constructed.update(kwargs)
        return real_client(
            client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs
        )

    monkeypatch.setattr(cli, 'PeaCloudClient', factory)
    return cli.main(argv), seen, constructed


def test_cli_health_text(monkeypatch, capsys):
    seen = []
    payload = {'status': 'ok', 'version': '0.18.0'}
    code, _, constructed = run_cli(
        monkeypatch,
        json_handler(seen, payload),
        ['health'],
        env={'PEACLOUD_ROLE': 'operator', 'PEACLOUD_TENANT': 'demo'},
    )
    captured = capsys.readouterr()
    assert code == 0
    out = captured.out
    assert 'status' in out and 'version' in out and '0.18.0' in out
    assert '---' in out  # aligned table separator
    assert not captured.err
    assert seen[0].url.path == '/api/health'
    assert seen[0].headers['x-role'] == 'operator'
    assert constructed['base_url'] == 'http://localhost:8000'


def test_cli_health_json_and_env(monkeypatch, capsys):
    seen = []
    payload = {'status': 'ok', 'version': '0.18.0'}
    code, _, constructed = run_cli(
        monkeypatch,
        json_handler(seen, payload),
        ['--json', 'health'],
        env={
            'PEACLOUD_URL': 'http://pea.test:9000',
            'PEACLOUD_TOKEN': 'env-token',
        },
    )
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == payload
    assert constructed['base_url'] == 'http://pea.test:9000'
    assert seen[0].headers['authorization'] == 'Bearer env-token'


def test_cli_enqueue(monkeypatch, capsys):
    seen = []
    code, _, _ = run_cli(
        monkeypatch,
        json_handler(seen, JOB),
        [
            '--role', 'operator', '--tenant', 'demo',
            'enqueue', 'diagnostic',
            '--priority', 'high', '--attempts', '5', '--key', 'idem-1',
            '--metadata', '{"region":"ap-south-1"}',
        ],
    )
    captured = capsys.readouterr()
    assert code == 0
    assert JOB['id'] in captured.out and 'diagnostic' in captured.out
    request = seen[0]
    assert request.method == 'POST'
    assert request.url.path == '/api/jobs/diagnostic'
    assert dict(request.url.params) == {
        'max_attempts': '5',
        'priority': 'high',
        'idempotency_key': 'idem-1',
        'metadata': json.dumps({'region': 'ap-south-1'}),
    }


def test_cli_jobs_status_filter(monkeypatch, capsys):
    jobs = [
        dict(JOB, id='j-queued', status='queued'),
        dict(JOB, id='j-done', status='succeeded'),
    ]
    seen = []
    code, _, _ = run_cli(
        monkeypatch, json_handler(seen, jobs), ['jobs', '--status', 'queued']
    )
    out = capsys.readouterr().out
    assert code == 0
    assert 'j-queued' in out
    assert 'j-done' not in out

    code, _, _ = run_cli(
        monkeypatch, json_handler(seen, jobs), ['--json', 'jobs', '--status', 'succeeded']
    )
    assert code == 0
    assert [job['id'] for job in json.loads(capsys.readouterr().out)] == ['j-done']


def test_cli_metrics(monkeypatch, capsys):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text=METRICS)

    code, _, _ = run_cli(
        monkeypatch, handler, ['--role', 'viewer', '--tenant', 'demo', 'metrics']
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == METRICS
    assert seen[0].url.path == '/api/metrics'


def test_cli_api_failure_returns_one(monkeypatch, capsys):
    seen = []
    code, _, _ = run_cli(
        monkeypatch,
        json_handler(seen, {'detail': 'Bearer token required'}, status=401),
        ['health'],
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ''
    assert 'Bearer token required' in captured.err
    assert '401' in captured.err


@pytest.mark.parametrize('argv', [
    [],
    ['unknown-command'],
    ['enqueue', 'diagnostic', '--metadata', '{not-json'],
])
def test_cli_usage_errors_return_two(monkeypatch, capsys, argv):
    assert cli.main(argv) == 2
    assert capsys.readouterr().err
