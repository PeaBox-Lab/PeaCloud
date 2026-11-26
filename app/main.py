from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from app.auth import Principal, require_permission
from app.jobs import queue
from app.observability import setup_logging, get_metrics, get_audit_log, log_event
from app.ratelimit import rate_limit_middleware

VERSION = '0.18.0'


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    yield


app = FastAPI(title='PeaCloud', version=VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=['http://localhost:5173'], allow_methods=['*'], allow_headers=['*'])


@app.middleware("http")
async def rate_limit_middleware_wrapper(request: Request, call_next):
    return await rate_limit_middleware(request, call_next)


RES = [
    {'id': 'vm-01', 'name': 'payments-api', 'provider': 'AWS', 'type': 'Virtual machine', 'region': 'ap-south-1', 'state': 'running', 'tenant': 'demo'},
    {'id': 'vm-02', 'name': 'hr-platform', 'provider': 'Azure', 'type': 'Virtual machine', 'region': 'centralindia', 'state': 'stopped', 'tenant': 'demo'},
    {'id': 'db-01', 'name': 'customer-db', 'provider': 'GCP', 'type': 'Database', 'region': 'asia-south1', 'state': 'available', 'tenant': 'demo'},
    {'id': 'obj-01', 'name': 'pea-artifacts', 'provider': 'AWS', 'type': 'Object storage', 'region': 'ap-south-1', 'state': 'available', 'tenant': 'demo'}
]


@app.get('/api/health')
def health():
    return {'status': 'ok', 'version': VERSION}


@app.get('/api/metrics')
def metrics(principal: Principal = Depends(require_permission('metrics:read'))):
    return Response(content=get_metrics(), media_type='text/plain')


@app.get('/api/audit')
def audit(principal: Principal = Depends(require_permission('audit:read'))):
    return get_audit_log(principal.tenant)


@app.get('/api/resources')
def resources(principal: Principal = Depends(require_permission('resources:read'))):
    return [x for x in RES if x['tenant'] == principal.tenant]


@app.get('/api/jobs')
def jobs(principal: Principal = Depends(require_permission('job:read'))):
    return queue.list(principal.tenant)


@app.post('/api/jobs/{kind}')
def enqueue(kind: str, request: Request,
            principal: Principal = Depends(require_permission('job:create')),
            max_attempts: int = 3, idempotency_key: Optional[str] = None,
            priority: str = 'normal', metadata: Optional[dict] = None):
    if max_attempts < 1 or max_attempts > 10:
        raise HTTPException(400, 'max_attempts must be 1..10')
    if kind not in {'discovery', 'inventory-refresh', 'diagnostic', 'test-fail'}:
        raise HTTPException(400, 'Unsupported job type')
    j = queue.enqueue(kind, {'tenant': principal.tenant}, max_attempts, idempotency_key, priority, metadata)
    log_event(
        user=principal.subject,
        action='job_enqueue',
        resource=j['id'],
        details={'kind': kind, 'tenant': principal.tenant, 'priority': priority},
        tenant=principal.tenant,
        request=request,
    )
    return j


@app.get('/api/jobs/{jid}')
def job(jid: str, principal: Principal = Depends(require_permission('job:read'))):
    j = queue.get(jid)
    if not j:
        raise HTTPException(404, 'Job not found')
    if j['payload']['tenant'] != principal.tenant:
        raise HTTPException(403, 'Cross-tenant access denied')
    return j


@app.post('/api/jobs/{jid}/cancel')
def cancel(jid: str, request: Request,
           principal: Principal = Depends(require_permission('job:cancel'))):
    j = queue.get(jid)
    if not j:
        raise HTTPException(404, 'Job not found')
    if j['payload']['tenant'] != principal.tenant:
        raise HTTPException(403, 'Cross-tenant access denied')
    j = queue.cancel(jid)
    log_event(
        user=principal.subject,
        action='job_cancel',
        resource=jid,
        details={'tenant': principal.tenant},
        tenant=principal.tenant,
        request=request,
    )
    return j


@app.post('/api/jobs/{jid}/retry')
def retry(jid: str, request: Request,
          principal: Principal = Depends(require_permission('job:retry'))):
    j = queue.get(jid)
    if not j:
        raise HTTPException(404, 'Job not found')
    if j['payload']['tenant'] != principal.tenant:
        raise HTTPException(403, 'Cross-tenant access denied')
    try:
        j = queue.retry(jid)
    except ValueError:
        raise HTTPException(400, 'Job not in dead_letter state')
    log_event(
        user=principal.subject,
        action='job_retry',
        resource=jid,
        details={'tenant': principal.tenant},
        tenant=principal.tenant,
        request=request,
    )
    return j


@app.post('/api/worker/run-one')
def run_one(principal: Principal = Depends(require_permission('worker:control'))):
    from app.workers.worker import process_one
    return process_one() or {'status': 'idle'}


@app.get('/api/worker/status')
def worker_status(principal: Principal = Depends(require_permission('worker:status'))):
    from app.workers.worker import get_status
    return get_status()
