"""Explicit authentication and permission-based authorization for PeaCloud.

Production uses signed JWTs.  A deliberately opt-in development mode accepts
explicit ``X-Role``/``X-Tenant`` headers so local development and tests do not
need a token issuer; there are no implicit role or tenant defaults.
"""

import os
from dataclasses import dataclass
from typing import FrozenSet, Optional

import jwt
from fastapi import Depends, HTTPException, Request

DEV_MODE_ENV = 'PEACLOUD_DEV_MODE'
JWT_SECRET_ENV = 'PEACLOUD_JWT_SECRET'
JWT_ALGORITHM_ENV = 'PEACLOUD_JWT_ALGORITHM'

_TRUE_VALUES = {'1', 'true', 'yes', 'on'}


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    tenant: str
    permissions: FrozenSet[str]


VIEWER_PERMISSIONS: FrozenSet[str] = frozenset({
    'job:read',
    'resources:read',
    'metrics:read',
})
OPERATOR_PERMISSIONS: FrozenSet[str] = VIEWER_PERMISSIONS | frozenset({
    'job:create',
    'job:cancel',
    'job:retry',
    'worker:status',
})
AUDITOR_PERMISSIONS: FrozenSet[str] = frozenset({
    'job:read',
    'audit:read',
    'metrics:read',
})
ADMIN_PERMISSIONS: FrozenSet[str] = (
    OPERATOR_PERMISSIONS
    | AUDITOR_PERMISSIONS
    | frozenset({'audit:read', 'worker:control', 'tenant:read'})
)

ROLE_PERMISSIONS = {
    'viewer': VIEWER_PERMISSIONS,
    'operator': OPERATOR_PERMISSIONS,
    'auditor': AUDITOR_PERMISSIONS,
    'admin': ADMIN_PERMISSIONS,
}


def dev_mode_enabled() -> bool:
    return os.getenv(DEV_MODE_ENV, 'false').strip().lower() in _TRUE_VALUES


def jwt_secret() -> Optional[str]:
    return os.getenv(JWT_SECRET_ENV) or None


def jwt_algorithm() -> str:
    return os.getenv(JWT_ALGORITHM_ENV, 'HS256').strip() or 'HS256'


def get_principal(request: Request) -> Principal:
    """Authenticate a request and return the authenticated principal."""

    principal: Principal
    if dev_mode_enabled():
        role = request.headers.get('X-Role')
        tenant = request.headers.get('X-Tenant')
        if not role or not tenant:
            raise HTTPException(
                status_code=401,
                detail='X-Role and X-Tenant headers are required in dev mode',
            )
        if role not in ROLE_PERMISSIONS:
            raise HTTPException(status_code=403, detail=f'Unknown role: {role}')
        subject = request.headers.get('X-Subject') or f'dev:{role}@{tenant}'
        principal = Principal(
            subject=subject,
            role=role,
            tenant=tenant,
            permissions=ROLE_PERMISSIONS[role],
        )
    else:
        authorization = request.headers.get('Authorization', '')
        scheme, _, token = authorization.partition(' ')
        if scheme.lower() != 'bearer' or not token.strip():
            raise HTTPException(status_code=401, detail='Bearer token required')
        token = token.strip()

        # Federated tokens carry an explicit IdP name and are mapped through
        # operator-configured group/tenant rules. Local JWTs remain unchanged.
        from app import identity

        try:
            mapped = identity.federation_principal(token)
        except identity.IdentityError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc))
        if mapped is not None:
            principal = Principal(
                subject=mapped['subject'],
                role=mapped['role'],
                tenant=mapped['tenant'],
                permissions=frozenset(mapped['permissions']),
            )
        else:
            secret = jwt_secret()
            if not secret:
                raise HTTPException(status_code=401, detail='JWT secret not configured')
            try:
                claims = jwt.decode(
                    token,
                    secret,
                    algorithms=[jwt_algorithm()],
                    options={'require': ['sub', 'role', 'tenant', 'exp']},
                )
            except jwt.ExpiredSignatureError:
                raise HTTPException(status_code=401, detail='Token expired')
            except jwt.InvalidTokenError:
                raise HTTPException(status_code=401, detail='Invalid token')

            subject, role, tenant = claims.get('sub'), claims.get('role'), claims.get('tenant')
            if not all(isinstance(value, str) and value for value in (subject, role, tenant)):
                raise HTTPException(status_code=401, detail='Token is missing required claims')
            if role not in ROLE_PERMISSIONS:
                raise HTTPException(status_code=403, detail=f'Unknown role: {role}')
            principal = Principal(
                subject=subject,
                role=role,
                tenant=tenant,
                permissions=ROLE_PERMISSIONS[role],
            )

    from app import tenants
    try:
        tenants.ensure_active(principal.tenant)
    except tenants.TenantError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    return principal


def require_permission(permission: str):
    """FastAPI dependency factory requiring a specific permission."""

    def dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if permission not in principal.permissions:
            raise HTTPException(
                status_code=403,
                detail=f'Permission {permission} required',
            )
        return principal

    return dependency
