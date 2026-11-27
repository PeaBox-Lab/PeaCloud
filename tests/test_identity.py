"""Unit tests for explicit identity federation and SCIM-like provisioning."""

import json
import time

import jwt
import pytest

from app import auth, identity


SECRET = 'phase15-identity-test-secret-0123456789abcdef'


def providers(kind='oidc'):
    if kind == 'oidc':
        return [{
            'name': 'acme-idp',
            'kind': 'oidc',
            'algorithm': 'HS256',
            'secret': SECRET,
            'iss': 'https://idp.example.internal/',
            'audience': 'peacloud',
            'tenant_claim': 'tenant',
            'group_claim': 'groups',
            'tenant_map': {'acme-prod': 'acme'},
            'group_role_map': {'readers': 'viewer', 'operators': 'operator', 'admins': 'admin'},
            'default_role': 'viewer',
        }]
    return [{
        'name': 'acme-scim',
        'kind': 'scim',
        'tenant_map': {'acme-prod': 'acme'},
        'group_role_map': {'readers': 'viewer', 'operators': 'operator'},
        'default_role': 'viewer',
    }]


def token(**overrides):
    claims = {
        'sub': 'alice',
        'tenant': 'acme-prod',
        'groups': ['readers'],
        'iss': 'https://idp.example.internal/',
        'aud': 'peacloud',
        'idp': 'acme-idp',
        'iat': int(time.time()),
        'exp': int(time.time()) + 300,
    }
    claims.update(overrides)
    return jwt.encode(claims, SECRET, algorithm='HS256')


@pytest.fixture
def identity_env(monkeypatch, tmp_path):
    monkeypatch.setenv(identity.PROVIDERS_ENV, json.dumps(providers('oidc')))
    monkeypatch.setenv(identity.STORE_ENV, str(tmp_path / 'identity.json'))
    identity.reset()
    yield
    identity.reset()
    monkeypatch.delenv(identity.PROVIDERS_ENV, raising=False)
    monkeypatch.delenv(identity.STORE_ENV, raising=False)


def test_provider_plan_hides_secrets(identity_env):
    plan = identity.provider_plan()
    assert plan['providers'][0]['name'] == 'acme-idp'
    assert plan['providers'][0]['has_secret'] is True
    assert SECRET not in json.dumps(plan)
    assert 'secret' not in plan['providers'][0]
    assert plan['read_only'] is True


def test_map_claims_uses_explicit_tenant_and_highest_mapped_role(identity_env):
    provider = identity._provider('acme-idp')
    mapped = identity.map_claims(provider, {
        'sub': 'alice', 'tenant': 'acme-prod',
        'groups': ['readers', 'operators', 'unmapped'],
    })
    assert mapped['tenant'] == 'acme'
    assert mapped['role'] == 'operator'
    assert mapped['mapped_from_groups'] == ['operator', 'viewer']
    assert 'unmapped' in mapped['groups']


def test_map_claims_rejects_unmapped_role_and_missing_tenant(identity_env):
    provider = identity._provider('acme-idp')
    with pytest.raises(identity.IdentityError) as missing:
        identity.map_claims(provider, {'sub': 'alice', 'groups': ['readers']})
    assert missing.value.status == 403
    with pytest.raises(identity.IdentityError) as denied:
        identity.map_claims(dict(provider, default_role=''), {
            'sub': 'alice', 'tenant': 'acme-prod', 'groups': ['unknown'],
        })
    assert denied.value.status == 403


def test_verify_token_checks_signature_issuer_audience_and_expiry(identity_env):
    mapped = identity.verify_token('acme-idp', token(groups=['admins']))
    assert mapped['role'] == 'admin'
    assert mapped['tenant'] == 'acme'
    with pytest.raises(identity.IdentityError):
        identity.verify_token('acme-idp', jwt.encode(
            {'sub': 'alice', 'tenant': 'acme-prod', 'groups': ['readers'],
             'aud': 'peacloud', 'issuer': 'https://idp.example.internal/',
             'exp': int(time.time()) + 60},
            'wrong-secret-long-enough-for-hs256-0123456789', algorithm='HS256',
        ))
    with pytest.raises(identity.IdentityError):
        identity.verify_token('acme-idp', token(aud='another-service'))
    with pytest.raises(identity.IdentityError):
        identity.verify_token('acme-idp', token(exp=int(time.time()) - 10))


def test_federation_principal_returns_role_permissions(identity_env):
    mapped = identity.federation_principal(token(groups=['operators']))
    assert mapped['tenant'] == 'acme'
    assert 'job:create' in mapped['permissions']
    assert identity.federation_principal(jwt.encode(
        {'sub': 'local', 'role': 'viewer', 'tenant': 'demo',
         'exp': int(time.time()) + 60}, SECRET, algorithm='HS256',
    )) is None
    with pytest.raises(identity.IdentityError):
        identity.federation_principal(token(idp='missing-idp'))


def test_scim_provision_is_tenant_scoped_and_durable(identity_env, monkeypatch):
    monkeypatch.setenv(identity.PROVIDERS_ENV, json.dumps(providers('scim')))
    record = identity.provision_scim('acme-scim', {
        'schemas': ['urn:ietf:params:scim:schemas:core:2.0:User'],
        'userName': 'alice',
        'displayName': 'Alice',
        'tenant': 'acme-prod',
        'groups': [{'value': 'readers'}, {'display': 'operators'}],
        'password': 'must-not-be-stored',
        'active': True,
    })
    assert record['tenant'] == 'acme'
    assert record['role'] == 'operator'
    assert 'must-not-be-stored' not in json.dumps(record)
    assert [user['subject'] for user in identity.users('acme')] == ['alice']
    assert identity.users('other') == []
    exported = identity.export('acme')
    assert exported['tenant'] == 'acme'
    assert exported['content_hash']

    identity.purge('acme')
    assert identity.users('acme') == []


def test_config_validation_rejects_bad_mappings(monkeypatch, identity_env):
    monkeypatch.setenv(identity.PROVIDERS_ENV, json.dumps([{
        'name': 'bad', 'kind': 'oidc', 'algorithm': 'HS256', 'secret': SECRET,
        'group_role_map': {'ops': 'superuser'},
    }]))
    with pytest.raises(identity.IdentityError):
        identity.provider_plan()
    monkeypatch.setenv(identity.PROVIDERS_ENV, '{')
    with pytest.raises(identity.IdentityError):
        identity.provider_plan()
    assert auth.ROLE_PERMISSIONS['admin']
