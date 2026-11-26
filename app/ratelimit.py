import os
import time
from collections import defaultdict, deque
from threading import Lock
from typing import Optional

import jwt
from fastapi import Request
from fastapi.responses import JSONResponse

from app.observability import get_client_ip

rate_limit_buckets = defaultdict(deque)
lock = Lock()

RATE_LIMIT_ENV = 'PEACLOUD_RATE_LIMIT_PER_MINUTE'
LEGACY_RATE_LIMIT_ENV = 'RATE_LIMIT_PER_MINUTE'
DEFAULT_RATE_LIMIT = 100


def get_rate_limit_per_minute() -> int:
    raw = os.getenv(RATE_LIMIT_ENV) or os.getenv(LEGACY_RATE_LIMIT_ENV)
    if raw is None:
        return DEFAULT_RATE_LIMIT
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_RATE_LIMIT


def check_rate_limit(key: str, limit_per_minute: Optional[int] = None) -> bool:
    """Return True if the request is allowed, False if rate limit exceeded."""
    if limit_per_minute is None:
        limit_per_minute = get_rate_limit_per_minute()
    now = time.time()
    with lock:
        bucket = rate_limit_buckets[key]
        while bucket and bucket[0] < now - 60:
            bucket.popleft()
        if len(bucket) >= limit_per_minute:
            return False
        bucket.append(now)
        return True


def _tenant_from_unverified_token(token: str) -> Optional[str]:
    """Read the tenant claim for rate-limit keying only; never trust it for auth."""
    try:
        claims = jwt.decode(token, options={'verify_signature': False})
    except jwt.InvalidTokenError:
        return None
    if not isinstance(claims, dict):
        return None
    tenant = claims.get('tenant')
    return tenant if isinstance(tenant, str) and tenant else None


def get_rate_limit_key(request: Request) -> str:
    tenant = request.headers.get('X-Tenant')
    if tenant:
        return f'tenant:{tenant}'

    authorization = request.headers.get('Authorization', '')
    scheme, _, token = authorization.partition(' ')
    if scheme.lower() == 'bearer' and token.strip():
        tenant = _tenant_from_unverified_token(token.strip())
        if tenant:
            return f'tenant:{tenant}'

    return f'ip:{get_client_ip(request)}'


async def rate_limit_middleware(request: Request, call_next):
    """FastAPI middleware that enforces per-tenant rate limits."""
    if request.url.path != '/api/health':
        key = get_rate_limit_key(request)
        if not check_rate_limit(key):
            return JSONResponse(status_code=429, content={'detail': 'Rate limit exceeded'})
    return await call_next(request)
