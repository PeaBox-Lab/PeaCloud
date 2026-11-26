"""Durable-ish job queue with an in-memory fallback and an optional Redis backend.

The public surface of this module is intentionally small (see ``Queue`` below)
because the API and worker modules depend on it.  Redis is optional: importing
this module never requires a running Redis server, and every operation falls
back to the local dictionary/list when Redis is unavailable.
"""

import json
import os
import time
from threading import RLock
from typing import Any, Dict, List, Optional
from uuid import uuid4

try:  # Redis is a runtime dependency, but importing the app must not fail without it.
    import redis
except ImportError:  # pragma: no cover - exercised only in minimal environments
    redis = None

from app.observability import (
    job_created,
    job_succeeded,
    job_failed,
    job_duration,
    active_jobs,
    log_event,
)

TERMINAL = {'succeeded', 'failed', 'cancelled', 'dead_letter'}

# Priority ordering (higher number = higher priority)
PRIORITY_MAP = {'high': 3, 'normal': 2, 'low': 1}
PRIORITIES = ('high', 'normal', 'low')
DEFAULT_REDIS_URL = 'redis://localhost:6379/0'

# Atomically pop the highest-priority job whose backoff has elapsed.  Doing
# this in Lua is what makes multiple worker processes safe: the ZREM and the
# status/attempt update happen in one Redis round trip.
_CLAIM_SCRIPT = """
local now = tonumber(ARGV[1])
local priorities = {'high', 'normal', 'low'}
for i = 1, #priorities do
  local key = 'ready:' .. priorities[i]
  while true do
    local ids = redis.call('ZRANGEBYSCORE', key, '-inf', now, 'LIMIT', 0, 1)
    if not ids[1] then break end
    local id = ids[1]
    -- A job may be in more than one ready set if an old writer used the
    -- previous (set-based) schema, so remove it everywhere.
    redis.call('ZREM', 'ready:high', id)
    redis.call('ZREM', 'ready:normal', id)
    redis.call('ZREM', 'ready:low', id)
    local raw = redis.call('GET', 'job:' .. id)
    if raw then
      local job = cjson.decode(raw)
      if job.status == 'queued' then
        job.status = 'running'
        job.attempts = (job.attempts or 0) + 1
        redis.call('SET', 'job:' .. id, cjson.encode(job))
        return cjson.encode(job)
      end
    end
  end
end
return nil
"""


class Queue:
    """Job queue backed by Redis when available, otherwise by local memory.

    ``jobs``, ``ready`` and ``lock`` are kept as plain attributes so that the
    worker status endpoint and existing callers continue to work unchanged.
    """

    def __init__(
        self,
        redis_url: Optional[str] = None,
        fallback_to_memory: bool = True,
        use_redis: bool = True,
        redis_enabled: Optional[bool] = None,
    ):
        self.jobs: Dict[str, Dict[str, Any]] = {}
        self.ready: List[str] = []  # job ids eligible for claim (subject to available_at)
        self.lock = RLock()  # reentrant lock for thread safety
        self.fallback_to_memory = fallback_to_memory

        if redis_enabled is not None:
            use_redis = redis_enabled
        url = redis_url if redis_url is not None else os.getenv('PEACLOUD_REDIS_URL', DEFAULT_REDIS_URL)
        # Convenience for tests/callers that want a strictly local queue.
        self._use_redis = bool(use_redis) and redis is not None and str(url).lower() not in {'', 'none', 'memory'}
        self._redis_url = url
        self.redis_client = None
        self._using_redis = False
        self._redis_checked = False

    # ------------------------------------------------------------------
    # Redis plumbing
    # ------------------------------------------------------------------
    def _client(self):
        """Lazily create/ping the Redis client.  Returns None in memory mode."""
        if not self._use_redis:
            return None
        with self.lock:
            if self._redis_checked:
                return self.redis_client if self._using_redis else None
            self._redis_checked = True
            try:
                client = redis.from_url(
                    self._redis_url,
                    socket_connect_timeout=0.2,
                    socket_timeout=0.5,
                )
                client.ping()
                self.redis_client = client
                self._using_redis = True
            except Exception:
                self.redis_client = None
                self._using_redis = False
            return self.redis_client if self._using_redis else None

    def _disable_redis(self) -> None:
        self._using_redis = False
        self._redis_checked = True
        self.redis_client = None

    @staticmethod
    def _decode(raw: Any) -> Optional[str]:
        if raw is None:
            return None
        return raw.decode('utf-8') if isinstance(raw, bytes) else str(raw)

    @staticmethod
    def _normalize_priority(priority: Any) -> str:
        return priority if priority in PRIORITY_MAP else 'normal'

    @staticmethod
    def _decode_job(raw: Any) -> Optional[Dict[str, Any]]:
        if raw is None:
            return None
        try:
            if isinstance(raw, bytes):
                raw = raw.decode('utf-8')
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def _save_job(self, j: Dict[str, Any]) -> None:
        """Persist a job and keep the local cache coherent."""
        jid = j['id']
        self.jobs[jid] = j
        r = self._client()
        if r is None:
            return
        try:
            pipe = r.pipeline()
            pipe.set(f'job:{jid}', json.dumps(j))
            pipe.sadd('jobs', jid)
            pipe.execute()
        except Exception:
            self._disable_redis()

    def _load_job(self, jid: str) -> Optional[Dict[str, Any]]:
        r = self._client()
        if r is not None:
            try:
                j = self._decode_job(r.get(f'job:{jid}'))
                if j is not None:
                    self.jobs[jid] = j
                    return j
            except Exception:
                self._disable_redis()
        return self.jobs.get(jid)

    def _sync_from_redis(self) -> None:
        """Refresh local caches from Redis (used by get/list)."""
        r = self._client()
        if r is None:
            return
        try:
            loaded: Dict[str, Dict[str, Any]] = {}
            for raw_id in r.smembers('jobs'):
                jid = self._decode(raw_id)
                if jid:
                    j = self._decode_job(r.get(f'job:{jid}'))
                    if j is not None:
                        loaded[jid] = j
            ready: List[str] = []
            for priority in PRIORITIES:
                for raw_id in r.zrange(f'ready:{priority}', 0, -1):
                    jid = self._decode(raw_id)
                    if jid and jid not in ready:
                        ready.append(jid)
            # Mutate in place: workers hold a reference to these containers.
            self.jobs.clear()
            self.jobs.update(loaded)
            self.ready[:] = ready
        except Exception:
            self._disable_redis()

    def _memory_add_ready(self, jid: str) -> None:
        if jid not in self.ready:
            self.ready.append(jid)

    def _memory_remove_ready(self, jid: str) -> None:
        if jid in self.ready:
            self.ready.remove(jid)

    def _mark_ready(self, j: Dict[str, Any], ready: bool = True) -> None:
        """Add/remove a job from the priority ready queues (Redis + local)."""
        jid = j['id']
        priority = self._normalize_priority(j.get('priority'))
        eligible = ready and j.get('status') == 'queued'

        r = self._client()
        if r is not None:
            try:
                pipe = r.pipeline()
                for p in PRIORITIES:
                    pipe.zrem(f'ready:{p}', jid)
                if eligible:
                    pipe.zadd(
                        f'ready:{priority}',
                        {jid: float(j.get('available_at', time.time()))},
                    )
                pipe.execute()
            except Exception:
                self._disable_redis()

        if eligible:
            self._memory_add_ready(jid)
        else:
            self._memory_remove_ready(jid)

    def _find_active_by_key(self, key: str) -> Optional[Dict[str, Any]]:
        for j in self.jobs.values():
            if j.get('key') == key and j.get('status') not in TERMINAL:
                return j
        return None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------
    def enqueue(
        self,
        kind: str,
        payload: Dict[str, Any],
        max_attempts: int = 3,
        key: Optional[str] = None,
        priority: str = 'normal',
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        with self.lock:
            priority = self._normalize_priority(priority)
            jid = str(uuid4())
            r = self._client()

            if key:
                if r is not None:
                    try:
                        if not r.hsetnx('idempotency', key, jid):
                            existing_id = self._decode(r.hget('idempotency', key))
                            existing = self._load_job(existing_id) if existing_id else None
                            if existing is not None and existing.get('status') not in TERMINAL:
                                return existing
                            # The previous job is terminal: the key is reusable.
                            r.hset('idempotency', key, jid)
                    except Exception:
                        self._disable_redis()
                        r = None
                if r is None:
                    existing = self._find_active_by_key(key)
                    if existing is not None:
                        return existing

            now = time.time()
            j: Dict[str, Any] = {
                'id': jid,
                'kind': kind,
                'payload': payload,
                'status': 'queued',
                'attempts': 0,
                'max_attempts': max_attempts,
                'key': key,
                'created_at': now,
                'available_at': now,
                'last_error': None,
                'cancel_requested': False,
                'priority': priority,
                'metadata': metadata or {},
            }
            self._save_job(j)
            self._mark_ready(j)
            job_created.labels(kind=kind).inc()
            return j

    def claim(self) -> Optional[Dict[str, Any]]:
        with self.lock:
            r = self._client()
            if r is not None:
                try:
                    raw = r.eval(_CLAIM_SCRIPT, 0, time.time())
                    if raw is None:
                        return None
                    j = self._decode_job(raw)
                    if j is None:
                        return None
                    self.jobs[j['id']] = j
                    self._memory_remove_ready(j['id'])
                    active_jobs.inc()
                    return j
                except Exception:
                    self._disable_redis()

            # In-memory fallback.  Delayed jobs stay in ``ready`` but are not
            # eligible until their backoff has elapsed.
            now = time.time()
            candidates: List[Dict[str, Any]] = []
            for jid in self.ready:
                j = self.jobs.get(jid)
                if not j or j.get('status') != 'queued':
                    continue
                if float(j.get('available_at', 0)) > now:
                    continue
                candidates.append(j)
            if not candidates:
                return None

            candidates.sort(
                key=lambda j: (
                    -PRIORITY_MAP[self._normalize_priority(j.get('priority'))],
                    float(j.get('available_at', 0)),
                    float(j.get('created_at', 0)),
                    j['id'],
                )
            )
            j = candidates[0]
            self._memory_remove_ready(j['id'])
            j['status'] = 'running'
            j['attempts'] = int(j.get('attempts', 0)) + 1
            active_jobs.inc()
            return j

    def complete(self, job_id: str, result: Any) -> Dict[str, Any]:
        with self.lock:
            j = self._load_job(job_id)
            if j is None:
                raise KeyError(job_id)
            cancelled = bool(j.get('cancel_requested'))
            j['status'] = 'cancelled' if cancelled else 'succeeded'
            j['result'] = result
            j['completed_at'] = time.time()
            j['duration'] = j['completed_at'] - j['created_at']
            if not cancelled:
                job_succeeded.labels(kind=j['kind']).inc()
            # A cancelled job is not a failure: do not increment job_failed.
            job_duration.labels(kind=j['kind']).observe(j['duration'])
            active_jobs.dec()
            self._save_job(j)
            self._mark_ready(j, ready=False)
            return j

    def fail(self, job_id: str, exception: Exception, base: int = 2) -> Dict[str, Any]:
        with self.lock:
            j = self._load_job(job_id)
            if j is None:
                raise KeyError(job_id)
            j['last_error'] = str(exception)

            if j.get('cancel_requested'):
                # A worker that observes cancellation should not record a failure.
                j['status'] = 'cancelled'
                j['completed_at'] = time.time()
                j['duration'] = j['completed_at'] - j['created_at']
                active_jobs.dec()
                self._save_job(j)
                self._mark_ready(j, ready=False)
                return j

            attempts = int(j.get('attempts', 0))
            if attempts >= int(j.get('max_attempts', 3)):
                j['status'] = 'dead_letter'
                job_failed.labels(kind=j['kind']).inc()
                requeue = False
            else:
                j['status'] = 'queued'
                j['available_at'] = time.time() + base * (2 ** max(0, attempts - 1))
                requeue = True
            active_jobs.dec()
            self._save_job(j)
            self._mark_ready(j, ready=requeue)
            return j

    def cancel(self, job_id: str) -> Dict[str, Any]:
        with self.lock:
            j = self._load_job(job_id)
            if j is None:
                raise KeyError(job_id)
            j['cancel_requested'] = True
            was_queued = j.get('status') == 'queued'
            if was_queued:
                j['status'] = 'cancelled'
            self._save_job(j)
            if was_queued:
                self._mark_ready(j, ready=False)
            # No active_jobs.dec(): the worker will decrement when it finishes
            # a cancelled job via complete().
            return j

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            r = self._client()
            if r is not None:
                self._sync_from_redis()
            return self.jobs.get(job_id)

    def list(self, tenant: str) -> List[Dict[str, Any]]:
        with self.lock:
            r = self._client()
            if r is not None:
                self._sync_from_redis()
            jobs = [
                j for j in self.jobs.values()
                if (j.get('payload') or {}).get('tenant') == tenant
            ]
            jobs.sort(key=lambda j: (float(j.get('created_at', 0)), j['id']))
            return jobs

    def retry(self, job_id: str) -> Dict[str, Any]:
        with self.lock:
            j = self._load_job(job_id)
            if j is None:
                raise KeyError(job_id)
            if j.get('status') != 'dead_letter':
                raise ValueError('Job not in dead_letter state')
            j['status'] = 'queued'
            j['attempts'] = 0
            j['available_at'] = time.time()
            self._save_job(j)
            self._mark_ready(j)
            return j


queue = Queue()
