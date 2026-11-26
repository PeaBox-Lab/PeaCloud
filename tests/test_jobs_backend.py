"""Backend behaviour tests for the in-memory job queue.

These tests explicitly construct Redis-disabled queues so their results do not
depend on a Redis server being present in the test environment.
"""

import time as real_time
from types import SimpleNamespace

import pytest

import app.jobs as jobs_module
from app.jobs import Queue
from app.observability import active_jobs, job_failed


def _counter_value(counter, kind):
    return counter.labels(kind=kind)._value.get()


def test_backoff_delay_enforced(monkeypatch):
    q = Queue(use_redis=False)
    j = q.enqueue('diagnostic', {'tenant': 't'})
    claimed = q.claim()
    assert claimed['id'] == j['id']

    failed = q.fail(claimed['id'], RuntimeError('boom'))
    assert failed['status'] == 'queued'
    base = real_time.time()

    # Still inside the retry backoff window.
    assert q.claim() is None

    monkeypatch.setattr(jobs_module, 'time', SimpleNamespace(time=lambda: base + 10))
    retry_claim = q.claim()
    assert retry_claim is not None
    assert retry_claim['id'] == j['id']
    assert retry_claim['attempts'] == 2


def test_priority_ordering():
    q = Queue(use_redis=False)
    low = q.enqueue('diagnostic', {'tenant': 't'}, priority='low')
    normal = q.enqueue('diagnostic', {'tenant': 't'}, priority='normal')
    high = q.enqueue('diagnostic', {'tenant': 't'}, priority='high')

    assert [q.claim()['id'] for _ in range(3)] == [high['id'], normal['id'], low['id']]


def test_availability_takes_precedence_over_priority(monkeypatch):
    q = Queue(use_redis=False)
    base = real_time.time()

    delayed_high = q.enqueue('diagnostic', {'tenant': 't'}, priority='high')
    delayed_high['available_at'] = base + 60
    available_low = q.enqueue('diagnostic', {'tenant': 't'}, priority='low')

    assert q.claim()['id'] == available_low['id']
    assert q.claim() is None

    monkeypatch.setattr(jobs_module, 'time', SimpleNamespace(time=lambda: base + 61))
    assert q.claim()['id'] == delayed_high['id']


def test_idempotency_active_job_then_terminal_reuse():
    q = Queue(use_redis=False)
    a = q.enqueue('diagnostic', {'tenant': 't'}, key='idem-key')
    b = q.enqueue('diagnostic', {'tenant': 't'}, key='idem-key')
    assert a['id'] == b['id']

    claimed = q.claim()
    assert claimed['id'] == a['id']
    q.complete(claimed['id'], 'done')

    c = q.enqueue('diagnostic', {'tenant': 't'}, key='idem-key')
    assert c['id'] != a['id']
    assert c['status'] == 'queued'


def test_cancel_semantics_and_metrics():
    q = Queue(use_redis=False)
    failed_before = _counter_value(job_failed, 'diagnostic')
    active_before = active_jobs._value.get()

    queued = q.enqueue('diagnostic', {'tenant': 't'})
    cancelled = q.cancel(queued['id'])
    assert cancelled['status'] == 'cancelled'
    assert cancelled['cancel_requested'] is True
    assert queued['id'] not in q.ready
    assert q.claim() is None
    assert active_jobs._value.get() == active_before  # cancel() never decrements

    running = q.enqueue('diagnostic', {'tenant': 't'})
    claimed = q.claim()
    assert claimed['id'] == running['id']
    assert active_jobs._value.get() == active_before + 1

    q.cancel(claimed['id'])
    assert running['status'] == 'running'
    assert running['cancel_requested'] is True
    assert active_jobs._value.get() == active_before + 1

    finished = q.complete(claimed['id'], None)
    assert finished['status'] == 'cancelled'
    assert _counter_value(job_failed, 'diagnostic') == failed_before
    assert active_jobs._value.get() == active_before


def test_retry_from_dead_letter():
    q = Queue(use_redis=False)
    j = q.enqueue('test-fail', {'tenant': 't'}, max_attempts=1)
    claimed = q.claim()
    assert q.fail(claimed['id'], RuntimeError('boom'))['status'] == 'dead_letter'
    assert q.claim() is None

    live = q.enqueue('diagnostic', {'tenant': 't'})
    with pytest.raises(ValueError):
        q.retry(live['id'])
    q.cancel(live['id'])

    retried = q.retry(j['id'])
    assert retried['status'] == 'queued'
    assert retried['attempts'] == 0
    assert q.claim()['id'] == j['id']


def test_in_memory_only_queue_with_redis_disabled():
    q = Queue(use_redis=False)
    assert q._using_redis is False
    assert q.redis_client is None

    j = q.enqueue('discovery', {'tenant': 't'})
    assert q.get(j['id'])['id'] == j['id']
    assert j['id'] in q.ready
    assert q.claim()['id'] == j['id']


def test_unreachable_redis_falls_back_to_memory():
    q = Queue(redis_url='redis://127.0.0.1:6399/0')
    j = q.enqueue('diagnostic', {'tenant': 't'})
    assert q.claim()['id'] == j['id']
