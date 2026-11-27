"""Phase 15 identity federation and directory mapping.

This module converts *operator-configured* identity claims into PeaCloud
principals. It supports OIDC-style JWTs, SAML assertion tokens exchanged into a
signed JWT by the operator's IdP/gateway, and SCIM-like user/group provisioning
payloads. It does not fetch discovery documents, parse raw SAML XML, contact an
IdP, or invent credentials. Dev-header auth remains opt-in in ``app.auth``.

Group-to-role and tenant mapping are explicit configuration, never guessed.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import time
from typing import Any, Optional

import jwt

from app import persistence

logger = logging.getLogger(__name__)

FORMAT = 'peacloud-identity-v1'
PROVIDERS_ENV = 'PEACLOUD_IDENTITY_PROVIDERS'
STORE_ENV = 'PEACLOUD_IDENTITY_FILE'
KINDS = ('oidc', 'saml', 'scim')
ROLES = ('viewer', 'operator', 'auditor', 'admin')
ROLE_RANK = {role: index for index, role in enumerate(ROLES)}
_SENSITIVE = ('password', 'secret', 'token', 'credential', 'private_key')
_REDACTED = '[redacted]'

store = persistence.JsonStore(STORE_ENV, 'identity')


class IdentityError(Exception):
    """Invalid identity configuration, token, claim mapping, or SCIM record."""

    def __init__(self, message: Any, status: int = 400):
        super().__init__(str(message))
        self.status = int(status)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _REDACTED if any(word in str(key).lower() for word in _SENSITIVE)
            else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _public_key(provider: dict) -> str:
    return str(provider.get('public_key') or provider.get('public_key_pem') or '')


def _config() -> list[dict]:
    raw = str(os.getenv(PROVIDERS_ENV) or '').strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise IdentityError(f'{PROVIDERS_ENV} must be valid JSON') from exc
    if not isinstance(parsed, list):
        raise IdentityError(f'{PROVIDERS_ENV} must be a JSON list')
    providers: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise IdentityError(f'provider {index} must be a mapping')
        name = str(item.get('name') or '').strip()
        kind = str(item.get('kind') or '').strip().lower()
        if not name or name in seen:
            raise IdentityError(f'provider {index} has a missing or duplicate name')
        if kind not in KINDS:
            raise IdentityError(f'provider {name} has unsupported kind {kind!r}')
        if kind in {'oidc', 'saml'}:
            algorithm = str(item.get('algorithm') or 'HS256').strip().upper()
            if algorithm.startswith('HS') and not str(item.get('secret') or ''):
                raise IdentityError(f'provider {name} requires a symmetric secret')
            if algorithm.startswith('RS') and not _public_key(item):
                raise IdentityError(f'provider {name} requires a public key')
        group_map = item.get('group_role_map') or {}
        tenant_map = item.get('tenant_map') or {}
        if not isinstance(group_map, dict) or not isinstance(tenant_map, dict):
            raise IdentityError(f'provider {name} maps must be mappings')
        for group, role in group_map.items():
            if str(role).strip().lower() not in ROLES:
                raise IdentityError(f'provider {name} maps {group!r} to an unknown role')
        default_role = str(item.get('default_role') or '').strip().lower()
        if default_role and default_role not in ROLES:
            raise IdentityError(f'provider {name} has an unknown default_role')
        seen.add(name)
        providers.append(copy.deepcopy(item))
    return providers


def _provider(name: Any, kinds: Optional[tuple[str, ...]] = None) -> dict:
    wanted = str(name or '').strip()
    for item in _config():
        if item['name'] == wanted:
            if kinds and str(item['kind']).lower() not in kinds:
                raise IdentityError(
                    f'provider {wanted} does not support this operation', 403,
                )
            return item
    raise IdentityError(f'identity provider not found: {wanted or "<missing>"}', 404)


def provider_plan() -> dict:
    """Describe configured providers without exposing keys or secrets."""

    providers = []
    for item in _config():
        providers.append({
            'name': item['name'],
            'kind': item['kind'],
            'algorithm': str(item.get('algorithm') or 'HS256').upper(),
            'has_secret': bool(str(item.get('secret') or '')),
            'has_public_key': bool(_public_key(item)),
            'issuer': str(item.get('issuer') or ''),
            'audience': str(item.get('audience') or ''),
            'tenant_claim': str(item.get('tenant_claim') or 'tenant'),
            'group_claim': str(item.get('group_claim') or 'groups'),
            'group_role_map': copy.deepcopy(item.get('group_role_map') or {}),
            'tenant_map': copy.deepcopy(item.get('tenant_map') or {}),
            'default_role': str(item.get('default_role') or ''),
        })
    return {
        'format': FORMAT,
        'providers': providers,
        'read_only': True,
        'note': (
            'Group/tenant mappings are explicit. Raw SAML XML is not parsed; '
            'the IdP or gateway must exchange assertions for signed JWTs.'
        ),
    }


def _claim_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [item.strip() for item in value.split(',') if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def map_claims(provider: dict, claims: dict) -> dict:
    """Map verified claims to a subject, tenant and role using explicit config."""

    if not isinstance(claims, dict):
        raise IdentityError('claims must be a mapping')
    subject = str(claims.get('sub') or claims.get('userName') or '').strip()
    if not subject:
        raise IdentityError('token is missing a subject claim', 401)

    tenant_claim = str(provider.get('tenant_claim') or 'tenant')
    raw_tenant = claims.get(tenant_claim, claims.get('tenant'))
    tenant_map = provider.get('tenant_map') or {}
    tenant = str(tenant_map.get(str(raw_tenant), raw_tenant or '')).strip()
    if not tenant:
        raise IdentityError('token is missing a tenant claim', 403)

    group_claim = str(provider.get('group_claim') or 'groups')
    groups = _claim_list(claims.get(group_claim, claims.get('groups')))
    group_map = provider.get('group_role_map') or {}
    roles = [
        str(group_map[group]).strip().lower()
        for group in groups if group in group_map
    ]
    role = max(roles, key=lambda item: ROLE_RANK[item]) if roles else ''
    if not role:
        role = str(provider.get('default_role') or '').strip().lower()
    if role not in ROLES:
        raise IdentityError('no mapped role for the supplied identity', 403)

    return {
        'subject': subject,
        'tenant': tenant,
        'role': role,
        'groups': sorted(groups),
        'provider': provider['name'],
        'mapped_from_groups': sorted(set(roles)),
    }


def verify_token(provider_name: str, token: str) -> dict:
    """Verify an OIDC/SAML assertion token and return its mapped identity."""

    provider = _provider(provider_name, ('oidc', 'saml'))
    raw_token = str(token or '').strip()
    if not raw_token:
        raise IdentityError('token is required', 401)
    algorithm = str(provider.get('algorithm') or 'HS256').strip().upper()
    key = _public_key(provider) if algorithm.startswith('RS') else provider.get('secret')
    try:
        claims = jwt.decode(
            raw_token,
            key,
            algorithms=[algorithm],
            audience=provider.get('audience'),
            issuer=provider.get('issuer'),
            options={'require': ['sub', 'exp']},
        )
    except jwt.ExpiredSignatureError as exc:
        raise IdentityError('identity token expired', 401) from exc
    except jwt.InvalidTokenError as exc:
        raise IdentityError('invalid identity token', 401) from exc
    return map_claims(provider, claims)


def federation_principal(token: str) -> Optional[dict]:
    """Return a mapped identity for a federated token, if one is configured."""

    try:
        unverified = jwt.decode(token, options={'verify_signature': False})
    except jwt.InvalidTokenError:
        return None
    provider_name = unverified.get('idp')
    if not provider_name:
        return None
    try:
        provider = _provider(provider_name, ('oidc', 'saml'))
    except IdentityError as exc:
        raise IdentityError(str(exc), 401) from exc
    mapped = verify_token(provider_name, token)
    mapped['permissions'] = sorted(_permissions(mapped['role']))
    return mapped


def _permissions(role: str) -> frozenset[str]:
    # Imported lazily to avoid a module-level cycle with app.auth.
    from app import auth
    return auth.ROLE_PERMISSIONS.get(role, frozenset())


def provision_scim(provider_name: str, resource: Any, tenant: Optional[str] = None) -> dict:
    """Normalize an operator-supplied SCIM-like user/group record into identity state."""

    provider = _provider(provider_name, ('scim',))
    if not isinstance(resource, dict):
        raise IdentityError('SCIM resource must be a mapping')
    schemas = _claim_list(resource.get('schemas'))
    resource_type = str(resource.get('scimType') or resource.get('objectType') or '').lower()
    if not any('user' in item.lower() for item in schemas + [resource_type]) and not resource.get('userName'):
        raise IdentityError('SCIM payload must describe a User')
    subject = str(resource.get('userName') or resource.get('id') or '').strip()
    if not subject:
        raise IdentityError('SCIM user requires userName or id')

    group_values: list[str] = []
    for item in resource.get('groups') or []:
        if isinstance(item, dict):
            value = str(item.get('value') or item.get('display') or '').strip()
        else:
            value = str(item).strip()
        if value:
            group_values.append(value)

    tenant_map = provider.get('tenant_map') or {}
    raw_tenant = tenant or resource.get('tenant') or ''
    mapped_tenant = str(tenant_map.get(str(raw_tenant), raw_tenant)).strip()
    if not mapped_tenant:
        raise IdentityError('SCIM record has no tenant or tenant mapping', 403)
    claims = {
        'sub': subject,
        'tenant': mapped_tenant,
        'groups': group_values,
    }
    mapped = map_claims(provider, claims)
    record = {
        'id': f"{provider['name']}:{mapped_tenant}:{subject}".lower(),
        'format': FORMAT,
        'tenant': mapped_tenant,
        'provider': provider['name'],
        'subject': subject,
        'display_name': str(resource.get('displayName') or subject),
        'groups': sorted(set(group_values)),
        'role': mapped['role'],
        'active': bool(resource.get('active', True)),
        'source': 'operator-supplied-scim',
        'raw': _redact(copy.deepcopy(resource)),
        'updated_at': time.time(),
    }
    users = store.read(mapped_tenant, 'users') or []
    replaced = False
    for index, existing in enumerate(users):
        if existing.get('id') == record['id']:
            users[index] = record
            replaced = True
            break
    if not replaced:
        users.append(record)
    store.write(mapped_tenant, 'users', users)
    return copy.deepcopy(record)


def users(tenant: Any) -> list[dict]:
    name = str(tenant or '').strip()
    if not name:
        raise IdentityError('tenant is required')
    return copy.deepcopy(store.read(name, 'users') or [])


def purge(tenant: str) -> None:
    store.delete(tenant, 'users')


def export(tenant: str) -> dict:
    document = {
        'format': FORMAT,
        'tenant': tenant,
        'providers': provider_plan()['providers'],
        'users': users(tenant),
    }
    return {
        **document,
        'content_hash': hashlib.sha256(_canonical(document).encode('utf-8')).hexdigest(),
        'read_only': True,
    }


def reset() -> None:
    store.reset()
