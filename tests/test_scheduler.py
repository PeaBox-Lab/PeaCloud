"""Tests for the explicit, opt-in, read-only scheduler."""

import json
import threading

import pytest

from app import cost, drift_rules, inventory, scheduler
from app.cost import CostRecord
from app.policy import SEVERITIES

TENANT = 'acme'
OTHER = 'beta'
NOW = 2_000_000_000.0


@pytest.fixture(autouse=True)
def isolated_scheduler(monkeypatch):
    """Reset scheduler state, isolate both env vars, and always stop the loop."""

    scheduler.stop()
    scheduler.reset()
    monkeypatch.delenv(scheduler.SCHEDULE_ENV, raising=False)
    monkeypatch.delenv(scheduler.ENABLE_ENV, raising=False)
    runners = dict(scheduler.RUNNERS)
    dispatcher = scheduler.ALERT_DISPATCHER
    yield
    scheduler.stop()
    scheduler.reset()
    scheduler.RUNNERS.clear()
    scheduler.RUNNERS.update(runners)
    scheduler.ALERT_DISPATCHER = dispatcher


def make_runner(summary=None, severity='info', calls=None):
    def runner(tenant):
        if calls is not None:
            calls.append(tenant)
        return dict(summary or {}), severity

    return runner


def no_alerts(*_args):
    return []


def test_module_constants_and_no_background_thread_at_import():
    assert scheduler.SCHEDULE_ENV == 'PEACLOUD_SCHEDULE_FILE'
    assert scheduler.ENABLE_ENV == 'PEACLOUD_SCHEDULER_ENABLED'
    assert scheduler.KINDS == ('drift_check', 'inventory_refresh', 'cost_scan')
    assert set(scheduler.RUNNERS) == set(scheduler.KINDS)
    assert not [thread for thread in threading.enumerate()
                if thread.name == 'peacloud-scheduler']
    assert scheduler.is_running() is False


@pytest.mark.parametrize('tenant', ['', '   ', None, 42])
def test_invalid_tenant(tenant):
    with pytest.raises(scheduler.SchedulerError):
        scheduler.create_schedule(tenant, 'drift_check', 60)
    with pytest.raises(scheduler.SchedulerError):
        scheduler.list_schedules(tenant)
    with pytest.raises(scheduler.SchedulerError):
        scheduler.get_schedule('sch-1', tenant)
    if tenant is not None:  # None means "all tenants" for process_due().
        with pytest.raises(scheduler.SchedulerError):
            scheduler.process_due(tenant, now=NOW)


@pytest.mark.parametrize('kind', ['', None, 'nope', 'DRIFT_CHECK'])
def test_invalid_kind(kind):
    with pytest.raises(scheduler.SchedulerError):
        scheduler.create_schedule(TENANT, kind, 60)


@pytest.mark.parametrize('interval', [
    0, -1, 86401, float('inf'), float('nan'), '60', None, True,
])
def test_invalid_interval(interval):
    with pytest.raises(scheduler.SchedulerError):
        scheduler.create_schedule(TENANT, 'drift_check', interval)


@pytest.mark.parametrize('severity', ['', None, 'urgent', 'INFO'])
def test_invalid_severity_threshold(severity):
    with pytest.raises(scheduler.SchedulerError):
        scheduler.create_schedule(TENANT, 'drift_check', 60, severity_threshold=severity)


@pytest.mark.parametrize('sinks', [[], 'log', ['smtp'], ['log', 3], {'log': True}])
def test_invalid_sinks(sinks):
    with pytest.raises(scheduler.SchedulerError):
        scheduler.create_schedule(TENANT, 'drift_check', 60, sinks=sinks)


def test_unknown_ids_return_none_or_false_and_raise_where_required():
    assert scheduler.get_schedule('sch-missing', TENANT) is None
    assert scheduler.get_run('run-missing', TENANT) is None
    assert scheduler.delete_schedule('sch-missing', TENANT) is False
    with pytest.raises(scheduler.SchedulerError):
        scheduler.set_enabled('sch-missing', TENANT, False)
    with pytest.raises(scheduler.SchedulerError):
        scheduler.replay_run('run-missing', TENANT)


def test_create_list_get_delete_and_set_enabled_are_tenant_scoped():
    first = scheduler.create_schedule(
        TENANT, 'drift_check', 60, sinks=['log', 'file'],
        severity_threshold='high', description='first',
    )
    second = scheduler.create_schedule(OTHER, 'cost_scan', 30)
    assert first.tenant == TENANT and first.enabled is True
    assert first.severity_threshold == 'high' and first.sinks == ['log', 'file']
    assert first.description == 'first' and first.failures == 0
    assert first.last_run_at is None and first.next_run_at == first.created_at

    assert [item['id'] for item in scheduler.list_schedules(TENANT)] == [first.id]
    assert [item['id'] for item in scheduler.list_schedules(OTHER)] == [second.id]
    assert scheduler.get_schedule(first.id, OTHER) is None

    disabled = scheduler.set_enabled(first.id, TENANT, False)
    assert disabled.enabled is False
    assert scheduler.get_schedule(first.id, TENANT).enabled is False
    with pytest.raises(scheduler.SchedulerError):
        scheduler.set_enabled(first.id, OTHER, True)

    assert scheduler.delete_schedule(first.id, OTHER) is False
    assert scheduler.delete_schedule(first.id, TENANT) is True
    assert scheduler.get_schedule(first.id, TENANT) is None
    assert scheduler.get_schedule(second.id, OTHER).kind == 'cost_scan'


def test_to_dict_returns_detached_copies():
    schedule = scheduler.create_schedule(TENANT, 'drift_check', 60)
    payload = schedule.to_dict()
    assert set(payload) == {
        'id', 'tenant', 'kind', 'interval_seconds', 'enabled',
        'severity_threshold', 'sinks', 'description', 'created_at',
        'last_run_at', 'next_run_at', 'failures',
    }
    payload['sinks'].append('webhook')
    assert scheduler.get_schedule(schedule.id, TENANT).sinks == ['log']

    scheduler.RUNNERS['drift_check'] = make_runner({'findings': 1}, 'low')
    scheduler.ALERT_DISPATCHER = no_alerts
    run = scheduler.process_due(TENANT, now=NOW)[0]
    run['summary']['findings'] = 99
    assert scheduler.replay_run(run['id'], TENANT)['summary'] == {'findings': 1}


def test_file_persistence_across_store_instances(tmp_path, monkeypatch):
    path = tmp_path / 'nested' / 'schedules.json'
    monkeypatch.setenv(scheduler.SCHEDULE_ENV, str(path))

    created = scheduler.create_schedule(TENANT, 'drift_check', 60)
    assert path.exists()

    other = scheduler.ScheduleStore()
    assert [item['id'] for item in other.list(TENANT)] == [created.id]
    explicit = scheduler.ScheduleStore(str(path))
    assert explicit.get(created.id, TENANT).to_dict() == created.to_dict()

    scheduler.RUNNERS['drift_check'] = make_runner({'findings': 0}, 'info')
    scheduler.ALERT_DISPATCHER = no_alerts
    run = scheduler.process_due(TENANT, now=NOW)[0]
    assert [item['id'] for item in explicit.list_runs(TENANT)] == [run['id']]
    assert other.get_run(run['id'], TENANT).to_dict() == run

    second = scheduler.create_schedule(TENANT, 'cost_scan', 30)
    assert [item['id'] for item in other.list(TENANT)] == [created.id, second.id]
    stored = json.loads(path.read_text(encoding='utf-8'))
    assert stored['version'] == 1
    assert len(stored['schedules']) == 2 and len(stored['runs']) == 1


def test_missing_and_corrupt_files_are_tolerated(tmp_path, monkeypatch):
    missing = tmp_path / 'missing' / 'schedules.json'
    monkeypatch.setenv(scheduler.SCHEDULE_ENV, str(missing))
    assert scheduler.list_schedules(TENANT) == []
    created = scheduler.create_schedule(TENANT, 'drift_check', 60)
    assert missing.exists()

    corrupt = tmp_path / 'corrupt.json'
    corrupt.write_text('{not valid json', encoding='utf-8')
    monkeypatch.setenv(scheduler.SCHEDULE_ENV, str(corrupt))
    scheduler.reset()  # point the module store at the new path
    assert scheduler.list_schedules(TENANT) == []
    created = scheduler.create_schedule(TENANT, 'cost_scan', 30)
    assert [item['id'] for item in scheduler.list_schedules(TENANT)] == [created.id]
    assert json.loads(corrupt.read_text(encoding='utf-8'))['schedules']


def test_process_due_success_dispatches_and_advances():
    dispatched = []

    def dispatcher(event, tenant, sinks, threshold):
        dispatched.append((event, tenant, list(sinks), threshold))
        return [{'sink': name} for name in sinks]

    scheduler.RUNNERS['drift_check'] = make_runner({'findings': 2}, 'high')
    scheduler.ALERT_DISPATCHER = dispatcher
    schedule = scheduler.create_schedule(
        TENANT, 'drift_check', 60, sinks=['log', 'webhook'], severity_threshold='high'
    )

    runs = scheduler.process_due(TENANT, now=NOW)
    assert len(runs) == 1
    run = runs[0]
    assert set(run) == {
        'id', 'schedule_id', 'tenant', 'started_at', 'finished_at',
        'status', 'duration_ms', 'summary', 'error', 'alerts_sent',
    }
    assert run['status'] == 'success' and run['error'] == ''
    assert run['summary'] == {'findings': 2} and run['alerts_sent'] == 2
    assert run['tenant'] == TENANT and run['schedule_id'] == schedule.id
    assert run['duration_ms'] >= 0 and run['finished_at'] >= run['started_at']
    assert dispatched == [(
        {
            'kind': 'drift_check',
            'severity': 'high',
            'title': 'drift_check scheduled check',
            'summary': {'findings': 2},
            'schedule_id': schedule.id,
            'tenant': TENANT,
        },
        TENANT,
        ['log', 'webhook'],
        'high',
    )]

    stored = scheduler.get_schedule(schedule.id, TENANT)
    assert stored.failures == 0 and stored.last_run_at == NOW
    assert stored.next_run_at == NOW + 60
    assert [item['id'] for item in scheduler.list_runs(TENANT)] == [run['id']]
    assert scheduler.process_due(TENANT, now=NOW + 59) == []
    assert len(scheduler.process_due(TENANT, now=NOW + 60)) == 1


def test_process_due_failure_uses_backoff_and_never_raises():
    calls = []

    def failing(tenant):
        calls.append(tenant)
        raise RuntimeError('boom')

    scheduler.RUNNERS['drift_check'] = failing
    scheduler.ALERT_DISPATCHER = no_alerts
    schedule = scheduler.create_schedule(TENANT, 'drift_check', 60)

    first = scheduler.process_due(TENANT, now=NOW)[0]
    assert first['status'] == 'failed' and 'boom' in first['error']
    assert first['summary'] == {} and first['alerts_sent'] == 0
    assert scheduler.get_schedule(schedule.id, TENANT).failures == 1
    assert scheduler.get_schedule(schedule.id, TENANT).next_run_at == (
        NOW + scheduler.backoff(60, 1)
    )

    assert scheduler.process_due(TENANT, now=NOW + 119) == []
    second = scheduler.process_due(TENANT, now=NOW + 120)[0]
    assert second['status'] == 'failed'
    stored = scheduler.get_schedule(schedule.id, TENANT)
    assert stored.failures == 2
    assert stored.next_run_at == NOW + 120 + scheduler.backoff(60, 2)
    assert calls == [TENANT, TENANT]
    assert len(scheduler.list_runs(TENANT, schedule_id=schedule.id)) == 2


def test_dispatcher_failure_is_recorded_without_raising():
    scheduler.RUNNERS['drift_check'] = make_runner({}, 'info')

    def broken_dispatcher(*_args):
        raise ValueError('sink down')

    scheduler.ALERT_DISPATCHER = broken_dispatcher
    scheduler.create_schedule(TENANT, 'drift_check', 60)
    run = scheduler.process_due(TENANT, now=NOW)[0]
    assert run['status'] == 'failed' and 'sink down' in run['error']


def test_concurrent_attempt_records_skipped_run():
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_runner(tenant):
        calls.append(tenant)
        started.set()
        assert release.wait(3)
        return {'findings': 0}, 'info'

    scheduler.RUNNERS['drift_check'] = slow_runner
    scheduler.ALERT_DISPATCHER = no_alerts
    schedule = scheduler.create_schedule(TENANT, 'drift_check', 60)
    holder = {}
    thread = threading.Thread(
        target=lambda: holder.update(runs=scheduler.process_due(TENANT, now=NOW)),
        name='test-first-run',
    )
    thread.start()
    assert started.wait(3)
    try:
        skipped_runs = scheduler.process_due(TENANT, now=NOW)
    finally:
        release.set()
        thread.join(timeout=3)
    assert not thread.is_alive()

    assert holder['runs'][0]['status'] == 'success'
    assert len(skipped_runs) == 1
    assert skipped_runs[0]['status'] == 'skipped'
    assert skipped_runs[0]['schedule_id'] == schedule.id
    assert skipped_runs[0]['alerts_sent'] == 0
    assert sorted(item['status'] for item in scheduler.list_runs(TENANT)) == [
        'skipped', 'success',
    ]
    assert calls == [TENANT]


def test_replay_run_returns_record_without_executing():
    calls = []
    scheduler.RUNNERS['drift_check'] = make_runner({'findings': 1}, 'medium', calls)
    scheduler.ALERT_DISPATCHER = no_alerts
    scheduler.create_schedule(TENANT, 'drift_check', 60)

    run = scheduler.process_due(TENANT, now=NOW)[0]
    assert calls == [TENANT]
    replayed = scheduler.replay_run(run['id'], TENANT)
    assert replayed == run
    assert calls == [TENANT]

    replayed['summary']['findings'] = 99
    assert scheduler.replay_run(run['id'], TENANT)['summary'] == {'findings': 1}
    with pytest.raises(scheduler.SchedulerError):
        scheduler.replay_run(run['id'], OTHER)


@pytest.mark.parametrize(('failures', 'expected'), [
    (0, 10.0), (1, 20.0), (3, 80.0), (5, 320.0), (20, 320.0),
])
def test_backoff_is_exponential_and_capped(failures, expected):
    assert scheduler.backoff(10, failures) == expected
    assert scheduler.backoff(1000, 5) == 3600.0


def test_status_reports_env_loop_and_counts(monkeypatch):
    assert scheduler.status() == {
        'enabled_env': False,
        'running': False,
        'schedule_count': 0,
        'run_count': 0,
    }
    scheduler.RUNNERS['drift_check'] = make_runner({}, 'info')
    scheduler.ALERT_DISPATCHER = no_alerts
    scheduler.create_schedule(TENANT, 'drift_check', 60)
    scheduler.process_due(TENANT, now=NOW)
    assert scheduler.status() == {
        'enabled_env': False,
        'running': False,
        'schedule_count': 1,
        'run_count': 1,
    }
    monkeypatch.setenv(scheduler.ENABLE_ENV, 'yes')
    assert scheduler.status()['enabled_env'] is True


def test_start_requires_opt_in_and_is_idempotent(monkeypatch):
    with pytest.raises(scheduler.SchedulerError):
        scheduler.start(poll_seconds=0.01)
    for value in ('false', '', 'maybe'):
        monkeypatch.setenv(scheduler.ENABLE_ENV, value)
        with pytest.raises(scheduler.SchedulerError):
            scheduler.start(poll_seconds=0.01)

    monkeypatch.setenv(scheduler.ENABLE_ENV, 'ON')
    thread = scheduler.start(poll_seconds=0.01)
    assert thread.daemon is True
    assert scheduler.is_running() is True
    assert scheduler.start(poll_seconds=0.01) is thread
    assert len([item for item in threading.enumerate()
                if item.name == 'peacloud-scheduler']) == 1
    assert scheduler.stop() is True
    assert scheduler.is_running() is False


def test_background_loop_calls_process_due(monkeypatch):
    monkeypatch.setenv(scheduler.ENABLE_ENV, 'true')
    called = threading.Event()

    def fake_process_due(tenant=None, now=None):
        called.set()
        return []

    monkeypatch.setattr(scheduler, 'process_due', fake_process_due)
    scheduler.start(poll_seconds=0.01)
    assert called.wait(3)
    assert scheduler.stop() is True


def test_reset_clears_memory_and_removes_file(tmp_path, monkeypatch):
    path = tmp_path / 'state.json'
    monkeypatch.setenv(scheduler.SCHEDULE_ENV, str(path))
    scheduler.RUNNERS['drift_check'] = make_runner({}, 'info')
    scheduler.ALERT_DISPATCHER = no_alerts
    scheduler.create_schedule(TENANT, 'drift_check', 60)
    scheduler.process_due(TENANT, now=NOW)
    assert path.exists()
    assert scheduler.status()['schedule_count'] == 1
    assert scheduler.status()['run_count'] == 1

    scheduler.reset()
    assert not path.exists()
    assert scheduler.status() == {
        'enabled_env': False,
        'running': False,
        'schedule_count': 0,
        'run_count': 0,
    }


def test_default_runners_summarize_read_only_state(monkeypatch):
    monkeypatch.setattr(drift_rules, 'run_drift_check', lambda tenant: {
        'summary': {'findings': 2},
        'findings': [{'severity': 'low'}, {'severity': 'high'}],
    })
    summary, severity = scheduler.RUNNERS['drift_check'](TENANT)
    assert summary == {'findings': 2} and severity == 'high'

    monkeypatch.setattr(drift_rules, 'run_drift_check', lambda tenant: {
        'summary': {'findings': 0}, 'findings': [],
    })
    assert scheduler.RUNNERS['drift_check'](TENANT) == ({'findings': 0}, 'info')

    monkeypatch.setattr(inventory, 'refresh', lambda tenant: ['r1', 'r2'])
    monkeypatch.setattr(inventory, 'last_errors', lambda tenant: [])
    assert scheduler.RUNNERS['inventory_refresh'](TENANT) == (
        {'resources': 2, 'errors': 0}, 'info',
    )
    monkeypatch.setattr(inventory, 'last_errors', lambda tenant: [{'error': 'x'}])
    assert scheduler.RUNNERS['inventory_refresh'](TENANT) == (
        {'resources': 2, 'errors': 1}, 'high',
    )

    monkeypatch.setattr(cost, 'costs_for', lambda tenant: [
        CostRecord(tenant=tenant, effective_cost=1.5),
        CostRecord(tenant=tenant, effective_cost=2.25),
    ])
    assert scheduler.RUNNERS['cost_scan'](TENANT) == (
        {'rows': 2, 'total_effective': 3.75}, 'info',
    )


def test_severities_are_shared_with_policy():
    assert set(SEVERITIES) == {
        'critical', 'high', 'medium', 'low', 'info',
    }
