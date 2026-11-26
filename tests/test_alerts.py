"""Tests for severity-filtered, deduplicated alert delivery."""

import hashlib
import hmac
import json
import logging

import pytest

from app import alerts
from app.alerts import (
    ALERT_FILE_ENV,
    SUPPRESSION_ENV,
    WEBHOOKS_ENV,
    AlertError,
    SINKS,
    _canonical,
    _post,
    _rank,
    dispatch_alert,
    recent_alerts,
    reset,
)

TENANT = 'alert-tenant'
OTHER_TENANT = 'alert-other'


def make_event(**overrides):
    event = {
        'severity': 'high',
        'title': 'Disk pressure',
        'kind': 'drift',
        'summary': 'node-1 above threshold',
    }
    event.update(overrides)
    return event


def sign(body, secret):
    return hmac.new(secret.encode('utf-8'), body.encode('utf-8'), hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def isolated_alerts(monkeypatch):
    """Isolate env-driven sinks and in-memory alert state for every test."""

    for name in (
        ALERT_FILE_ENV,
        WEBHOOKS_ENV,
        SUPPRESSION_ENV,
        alerts.APPROVAL_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    reset()
    yield
    reset()


def test_constants_and_severity_ranking():
    assert ALERT_FILE_ENV == 'PEACLOUD_ALERT_FILE'
    assert WEBHOOKS_ENV == 'PEACLOUD_ALERT_WEBHOOKS'
    assert SUPPRESSION_ENV == 'PEACLOUD_ALERT_SUPPRESSION_SECONDS'
    assert alerts.APPROVAL_ENV == 'PEACLOUD_APPROVAL_SECRET'
    assert SINKS == ('log', 'file', 'webhook')
    assert [_rank(name) for name in ('critical', 'high', 'medium', 'low', 'info')] == [
        0, 1, 2, 3, 4
    ]
    assert _rank('unknown') == 5
    assert issubclass(AlertError, Exception)
    assert _canonical({'b': 1, 'a': 2}) == '{"a":2,"b":1}'


def test_threshold_filters_below_severity():
    allowed = dispatch_alert(make_event(), TENANT, sinks=['log'], threshold='high')
    filtered = dispatch_alert(
        make_event(severity='low'), TENANT, sinks=['log'], threshold='medium'
    )

    assert allowed['suppressed'] is False
    assert allowed['delivered'] == ['log']
    assert [item['ok'] for item in allowed['results']] == [True]
    assert filtered == {
        'tenant': TENANT,
        'suppressed': False,
        'delivered': [],
        'results': [],
        'dedupe_key': None,
    }
    assert [item['title'] for item in recent_alerts(TENANT)] == ['Disk pressure']

    critical = dispatch_alert(
        make_event(severity='critical', title='Outage'), TENANT,
        sinks=[], threshold='critical',
    )
    assert critical['suppressed'] is False
    assert dispatch_alert(
        make_event(severity='high', title='Warn'), TENANT,
        sinks=[], threshold='critical',
    )['delivered'] == []


def test_dedupe_suppression_window(monkeypatch):
    monkeypatch.setenv(SUPPRESSION_ENV, '60')
    clock = {'now': 1000.0}
    monkeypatch.setattr(alerts.time, 'time', lambda: clock['now'])

    first = dispatch_alert(make_event(), TENANT, sinks=[])
    clock['now'] = 1059.0
    suppressed = dispatch_alert(make_event(), TENANT, sinks=[])
    clock['now'] = 1060.0
    expired = dispatch_alert(make_event(), TENANT, sinks=[])

    assert first['suppressed'] is False
    assert len(first['dedupe_key']) == 64
    assert suppressed == {
        'tenant': TENANT,
        'suppressed': True,
        'delivered': [],
        'results': [],
        'dedupe_key': first['dedupe_key'],
    }
    assert expired['suppressed'] is False
    assert expired['dedupe_key'] == first['dedupe_key']
    assert len(recent_alerts()) == 2  # suppressed events are not buffered


def test_zero_suppression_disables_dedupe(monkeypatch):
    monkeypatch.setenv(SUPPRESSION_ENV, '0')
    first = dispatch_alert(make_event(), TENANT, sinks=[])
    second = dispatch_alert(make_event(), TENANT, sinks=[])

    assert first['suppressed'] is False
    assert second['suppressed'] is False
    assert len(recent_alerts()) == 2


def test_distinct_events_and_tenants_are_not_suppressed():
    variants = [
        make_event(title='A'),
        make_event(title='B'),
        make_event(title='A', kind='cost'),
        make_event(title='A', summary='different'),
    ]
    results = [dispatch_alert(item, TENANT, sinks=[]) for item in variants]
    other_tenant = dispatch_alert(variants[0], OTHER_TENANT, sinks=[])

    assert len({item['dedupe_key'] for item in results}) == 4
    assert all(not item['suppressed'] for item in results)
    assert other_tenant['suppressed'] is False
    assert other_tenant['dedupe_key'] != results[0]['dedupe_key']
    assert len(recent_alerts()) == 5


def test_log_sink_warns_with_compact_summary_and_no_secrets(caplog):
    with caplog.at_level(logging.WARNING, logger=alerts.logger.name):
        result = dispatch_alert(
            make_event(token='TOKEN-VALUE', details={'api_key': 'KEY-VALUE'}),
            TENANT,
            sinks=['log'],
        )

    assert result['delivered'] == ['log']
    assert result['results'][0] == {
        'sink': 'log', 'ok': True, 'detail': 'logged warning',
    }
    assert 'PeaCloud alert [high] alert-tenant: Disk pressure' in caplog.text
    assert 'node-1 above threshold' in caplog.text
    assert 'TOKEN-VALUE' not in caplog.text
    assert 'KEY-VALUE' not in caplog.text
    assert 'api_key' not in caplog.text


def test_file_sink_appends_jsonl_and_creates_parents(monkeypatch, tmp_path):
    path = tmp_path / 'nested' / 'alerts.jsonl'
    monkeypatch.setenv(ALERT_FILE_ENV, str(path))

    first = dispatch_alert(make_event(token='TOKEN-VALUE'), TENANT, sinks=['file'])
    second = dispatch_alert(make_event(title='Second alert'), TENANT, sinks=['file'])

    assert [item['ok'] for item in first['results']] == [True]
    assert first['delivered'] == ['file']
    lines = path.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 2
    records = [json.loads(line) for line in lines]
    assert records[0]['tenant'] == TENANT
    assert records[0]['title'] == 'Disk pressure'
    assert records[0]['dedupe_key'] == first['dedupe_key']
    assert 'token' not in records[0]
    assert 'TOKEN-VALUE' not in lines[0]
    assert records[1]['title'] == 'Second alert'


def test_file_sink_without_path_or_unwritable_path_reports_failure(tmp_path):
    unset = dispatch_alert(make_event(), TENANT, sinks=['file'])
    assert unset['delivered'] == []
    assert unset['results'][0]['ok'] is False
    assert ALERT_FILE_ENV in unset['results'][0]['detail']


def test_file_sink_write_failure_is_captured(monkeypatch, tmp_path):
    # A directory cannot be opened as a JSONL file.
    monkeypatch.setenv(ALERT_FILE_ENV, str(tmp_path))
    result = dispatch_alert(make_event(), TENANT, sinks=['file'])

    assert result['delivered'] == []
    assert result['results'][0]['sink'] == 'file'
    assert result['results'][0]['ok'] is False
    assert result['results'][0]['detail']


def test_webhook_signature_url_validation_and_canonical_body(monkeypatch):
    secret = 'approval-secret-value'
    monkeypatch.setenv(alerts.APPROVAL_ENV, secret)
    monkeypatch.setenv(WEBHOOKS_ENV, json.dumps([
        'https://hooks.example.com/alerts',
        'http://evil.example.com/hook',  # rejected: not loopback
        'http://localhost:8080/hook',
        'http://127.0.0.1/hook',
        'ftp://hooks.example.com/hook',  # rejected: wrong scheme
    ]))
    calls = []
    monkeypatch.setattr(alerts, '_post', lambda url, body, signature: calls.append(
        (url, body, signature)
    ))

    result = dispatch_alert(make_event(), TENANT, sinks=['webhook'])

    assert [item[0] for item in calls] == [
        'https://hooks.example.com/alerts',
        'http://localhost:8080/hook',
        'http://127.0.0.1/hook',
    ]
    body = calls[0][1]
    assert body == _canonical({
        'severity': 'high',
        'title': 'Disk pressure',
        'kind': 'drift',
        'summary': 'node-1 above threshold',
        'tenant': TENANT,
    })
    assert json.loads(body)['tenant'] == TENANT
    expected_signature = sign(body, secret)
    assert all(item[2] == expected_signature for item in calls)
    assert calls[0][2] == expected_signature
    assert result['delivered'] == ['webhook']
    assert result['results'][0]['ok'] is True
    assert 'rejected' in result['results'][0]['detail']


def test_webhook_uses_fallback_secret_when_unconfigured(monkeypatch):
    monkeypatch.setenv(WEBHOOKS_ENV, json.dumps(['https://hooks.example.com/a']))
    calls = []
    monkeypatch.setattr(alerts, '_post', lambda url, body, signature: calls.append(
        (url, body, signature)
    ))

    dispatch_alert(make_event(), TENANT, sinks=['webhook'])

    body = calls[0][1]
    assert calls[0][2] == hmac.new(
        alerts._secret(), body.encode('utf-8'), hashlib.sha256
    ).hexdigest()


def test_post_uses_urllib_with_timeout_and_signature_header(monkeypatch):
    seen = {}

    class FakeResponse:
        def close(self):
            seen['closed'] = True

    def fake_urlopen(request, timeout=None):
        seen['request'] = request
        seen['timeout'] = timeout
        return FakeResponse()

    monkeypatch.setattr(alerts.urllib.request, 'urlopen', fake_urlopen)
    _post('https://hooks.example.com/a', '{"x":1}', 'SIGNATURE')

    request = seen['request']
    assert request.full_url == 'https://hooks.example.com/a'
    assert request.get_method() == 'POST'
    assert request.data == b'{"x":1}'
    assert dict(request.header_items())['X-peacloud-signature'] == 'SIGNATURE'
    assert seen['timeout'] == 5
    assert seen['closed'] is True


def test_webhook_without_configured_urls_refuses(monkeypatch):
    calls = []
    monkeypatch.setattr(alerts, '_post', lambda *args, **kwargs: calls.append(args))

    result = dispatch_alert(make_event(), TENANT, sinks=['webhook'])

    assert result['delivered'] == []
    assert result['results'][0]['ok'] is False
    assert WEBHOOKS_ENV in result['results'][0]['detail']
    assert calls == []


@pytest.mark.parametrize('configured', ['', '[]', 'null', '{}', '{not json}'])
def test_webhook_empty_or_malformed_configuration_refuses(monkeypatch, configured):
    monkeypatch.setenv(WEBHOOKS_ENV, configured)
    calls = []
    monkeypatch.setattr(alerts, '_post', lambda *args, **kwargs: calls.append(args))

    result = dispatch_alert(make_event(), TENANT, sinks=['webhook'])

    assert result['delivered'] == []
    assert result['results'][0]['ok'] is False
    assert calls == []


def test_secret_fields_are_stripped_from_every_sink_payload(monkeypatch, caplog, tmp_path):
    path = tmp_path / 'alerts.jsonl'
    monkeypatch.setenv(ALERT_FILE_ENV, str(path))
    monkeypatch.setenv(WEBHOOKS_ENV, json.dumps(['https://hooks.example.com/a']))
    calls = []
    monkeypatch.setattr(alerts, '_post', lambda url, body, signature: calls.append(
        (url, body, signature)
    ))

    event = make_event(
        token='TOKEN-SECRET',
        secret='SECRET-SECRET',
        password='PASSWORD-SECRET',
        key='KEY-SECRET',
        api_key='API-KEY-SECRET',
        nested={'access_token': 'NESTED-SECRET', 'safe': 'visible-value'},
        items=[{'password': 'LIST-SECRET', 'name': 'vm-1'}],
    )
    with caplog.at_level(logging.WARNING, logger=alerts.logger.name):
        result = dispatch_alert(event, TENANT, sinks=list(SINKS))

    assert result['delivered'] == list(SINKS)
    file_line = path.read_text(encoding='utf-8').strip()
    file_record = json.loads(file_line)
    webhook_payload = json.loads(calls[0][1])
    all_text = caplog.text + file_line + calls[0][1]

    for forbidden in (
        'TOKEN-SECRET', 'SECRET-SECRET', 'PASSWORD-SECRET', 'KEY-SECRET',
        'API-KEY-SECRET', 'NESTED-SECRET', 'LIST-SECRET',
    ):
        assert forbidden not in all_text
    for key in ('token', 'secret', 'password', 'key', 'api_key', 'access_token'):
        assert key not in file_record
        assert key not in webhook_payload
    assert file_record['nested'] == {'safe': 'visible-value'}
    assert webhook_payload['items'] == [{'name': 'vm-1'}]
    assert 'visible-value' in all_text


def test_recent_alerts_are_newest_first_tenant_filtered_and_detached():
    dispatch_alert(make_event(title='first'), TENANT, sinks=[])
    dispatch_alert(make_event(title='other'), OTHER_TENANT, sinks=[])
    dispatch_alert(make_event(title='last'), TENANT, sinks=[])

    assert [item['title'] for item in recent_alerts(TENANT)] == ['last', 'first']
    assert [item['title'] for item in recent_alerts(OTHER_TENANT)] == ['other']
    assert [item['title'] for item in recent_alerts()] == ['last', 'other', 'first']

    detached = recent_alerts(TENANT)
    detached[0]['title'] = 'mutated'
    assert [item['title'] for item in recent_alerts(TENANT)] == ['last', 'first']


def test_recent_alerts_is_capped_at_500():
    for index in range(505):
        dispatch_alert(make_event(title=f'alert-{index}'), TENANT, sinks=[])

    items = recent_alerts(TENANT)
    assert len(items) == 500
    assert items[0]['title'] == 'alert-504'
    assert items[-1]['title'] == 'alert-5'


@pytest.mark.parametrize('bad_event', [
    None,
    [],
    'alert',
    {'title': 'no severity'},
    make_event(severity='urgent'),
    make_event(severity=None),
    make_event(title=''),
    make_event(title=None),
    make_event(title=42),
])
def test_malformed_event_is_rejected(bad_event):
    with pytest.raises(AlertError):
        dispatch_alert(bad_event, TENANT)


@pytest.mark.parametrize('kwargs', [
    {'tenant': ''},
    {'tenant': None},
    {'tenant': 7},
    {'threshold': 'urgent'},
    {'threshold': None},
    {'sinks': ['log', 'carrier-pigeon']},
    {'sinks': 42},
])
def test_malformed_dispatch_arguments_are_rejected(kwargs):
    arguments = {'event': make_event(), 'tenant': TENANT}
    arguments.update(kwargs)
    with pytest.raises(AlertError):
        dispatch_alert(**arguments)


@pytest.mark.parametrize('configured', ['-1', 'not-a-number'])
def test_invalid_suppression_configuration_is_rejected(monkeypatch, configured):
    monkeypatch.setenv(SUPPRESSION_ENV, configured)
    with pytest.raises(AlertError):
        dispatch_alert(make_event(), TENANT, sinks=[])


def test_sink_failures_are_captured_without_raising(monkeypatch, tmp_path):
    monkeypatch.setenv(ALERT_FILE_ENV, str(tmp_path))  # directory, not a file
    monkeypatch.setenv(WEBHOOKS_ENV, json.dumps(['https://hooks.example.com/a']))

    def boom(url, body, signature):
        raise RuntimeError('network down')

    monkeypatch.setattr(alerts, '_post', boom)
    result = dispatch_alert(make_event(), TENANT, sinks=['file', 'webhook'])

    assert result['suppressed'] is False
    assert result['delivered'] == []
    assert [item['sink'] for item in result['results']] == ['file', 'webhook']
    assert all(item['ok'] is False for item in result['results'])
    assert all(item['detail'] for item in result['results'])
    assert 'network down' in result['results'][1]['detail']
    assert len(recent_alerts()) == 1  # buffered even when sinks fail


def test_reset_clears_buffer_and_dedupe_cache():
    first = dispatch_alert(make_event(), TENANT, sinks=[])
    suppressed = dispatch_alert(make_event(), TENANT, sinks=[])
    assert suppressed['suppressed'] is True
    assert len(recent_alerts()) == 1

    reset()
    assert recent_alerts() == []

    after_reset = dispatch_alert(make_event(), TENANT, sinks=[])
    assert after_reset['suppressed'] is False
    assert after_reset['dedupe_key'] == first['dedupe_key']
    assert len(recent_alerts()) == 1
