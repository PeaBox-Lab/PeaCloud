"""Tests for deployment-local HMAC attestation of policy bundles."""

import copy
import hashlib
import json
import os

import pytest

import app.attestation as attestation
import app.mcp as mcp
import app.policy_bundles as policy_bundles

BUNDLE = 'attest-bundle'


@pytest.fixture(autouse=True)
def isolated_attestation():
    """Isolate both env vars and restore the original approval secret."""

    env_names = (attestation.APPROVAL_ENV, attestation.REQUIRE_ENV)
    original = {name: os.environ.get(name) for name in env_names}
    attestation.reset()
    policy_bundles.reset()
    for name in env_names:
        os.environ.pop(name, None)
    try:
        yield
    finally:
        attestation.reset()
        policy_bundles.reset()
        for name, value in original.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _rules():
    return [{
        'name': 'owner-required',
        'description': 'Flags resources with an owner tag.',
        'severity': 'low',
        'field': 'tags.owner',
        'operator': 'exists',
    }]


def _spec(name=BUNDLE, *, rules=None, version='1.0.0', checksum='a' * 64):
    return {
        'name': name,
        'version': version,
        'description': 'A declarative bundle for attestation tests.',
        'author': 'Test Author',
        'rules': copy.deepcopy(_rules() if rules is None else rules),
        'checksum': checksum,
    }


def _register(name=BUNDLE, **overrides):
    return policy_bundles.register_bundle(_spec(name, **overrides))


def test_content_hash_is_deterministic_and_changes_with_rules():
    bundle = _register()
    digest = attestation.content_hash(bundle.name)

    assert len(digest) == 64
    assert digest == attestation.content_hash(bundle.name)
    payload = {
        'name': bundle.name,
        'version': bundle.version,
        'checksum': bundle.checksum,
        'rules': bundle.rules,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'))
    assert digest == hashlib.sha256(canonical.encode('utf-8')).hexdigest()

    extra_rule = {
        'name': 'stopped',
        'description': 'Flags stopped resources.',
        'severity': 'medium',
        'field': 'state',
        'operator': 'eq',
        'value': 'stopped',
    }
    policy_bundles.register_bundle(
        _spec(rules=_rules() + [extra_rule]), replace=True
    )
    assert attestation.content_hash(bundle.name) != digest


def test_issue_and_verify_valid_token_is_stateless():
    bundle = _register()
    token = attestation.attest_bundle(bundle.name)

    assert set(token) == {
        'bundle', 'version', 'checksum', 'content_hash', 'issuer',
        'issued_at', 'expires_at', 'tier', 'signature',
    }
    assert token['bundle'] == bundle.name
    assert token['version'] == bundle.version
    assert token['checksum'] == bundle.checksum
    assert token['content_hash'] == attestation.content_hash(bundle.name)
    assert token['issuer'] == 'local-admin'
    assert isinstance(token['issued_at'], float)
    assert token['expires_at'] > token['issued_at']
    assert token['tier'] == 'attested'
    assert len(token['signature']) == 64

    result = attestation.verify_bundle_attestation(bundle.name, token)
    assert result == {
        'valid': True,
        'bundle': bundle.name,
        'tier': 'attested',
        'content_hash': token['content_hash'],
        'reason': '',
    }
    assert attestation.attested_bundles() == []
    assert policy_bundles.get_bundle(bundle.name).trust == 'community'


def test_missing_bundle_rejected_by_issue_hash_and_verify():
    with pytest.raises(attestation.AttestationError, match='unknown bundle'):
        attestation.content_hash('no-such-bundle')
    with pytest.raises(attestation.AttestationError, match='unknown bundle'):
        attestation.attest_bundle('no-such-bundle')

    result = attestation.verify_bundle_attestation(
        'no-such-bundle', {'bundle': 'no-such-bundle'}
    )
    assert result == {
        'valid': False,
        'bundle': 'no-such-bundle',
        'tier': 'community',
        'content_hash': '',
        'reason': 'unknown bundle: no-such-bundle',
    }


@pytest.mark.parametrize('token', [
    None,
    'not-a-token',
    42,
    [],
    {},
    {'bundle': BUNDLE, 'signature': None},
    {'bundle': BUNDLE, 'expires_at': 'sometime'},
])
def test_malformed_tokens_never_raise(token):
    bundle = _register()
    result = attestation.verify_bundle_attestation(bundle.name, token)

    assert result['valid'] is False
    assert result['bundle'] == bundle.name
    assert result['tier'] == 'community'
    assert result['reason']


def test_tampered_signature_is_rejected():
    _register()
    token = attestation.attest_bundle(BUNDLE)
    last = token['signature'][-1]
    tampered = dict(token, signature=token['signature'][:-1] + (
        '0' if last != '0' else '1'
    ))

    result = attestation.verify_bundle_attestation(BUNDLE, tampered)
    assert result['valid'] is False
    assert 'signature' in result['reason']

    tampered_issuer = dict(token, issuer='someone-else')
    assert attestation.verify_bundle_attestation(BUNDLE, tampered_issuer)['valid'] is False


def test_token_is_bound_to_bundle_name():
    _register('first-bundle')
    _register('second-bundle')
    token = attestation.attest_bundle('first-bundle')

    result = attestation.verify_bundle_attestation('second-bundle', token)
    assert result['valid'] is False
    assert result['bundle'] == 'second-bundle'
    assert 'bundle' in result['reason']


def test_expired_token_is_rejected(monkeypatch):
    _register()
    now = attestation._now()
    token = attestation.attest_bundle(BUNDLE, ttl_seconds=10)
    monkeypatch.setattr(attestation, '_now', lambda: now + 60)

    result = attestation.verify_bundle_attestation(BUNDLE, token)
    assert result['valid'] is False
    assert 'expired' in result['reason']


def test_non_expiring_tokens_have_no_expiry():
    _register()
    zero_ttl = attestation.attest_bundle(BUNDLE, ttl_seconds=0)
    negative_ttl = attestation.attest_bundle(BUNDLE, ttl_seconds=-5)

    assert zero_ttl['expires_at'] is None
    assert negative_ttl['expires_at'] is None
    assert attestation.verify_bundle_attestation(BUNDLE, zero_ttl)['valid'] is True
    assert attestation.verify_bundle_attestation(BUNDLE, negative_ttl)['valid'] is True


def test_issuer_must_be_non_empty():
    _register()
    with pytest.raises(attestation.AttestationError, match='issuer'):
        attestation.attest_bundle(BUNDLE, issuer='   ')


def test_changed_rules_invalidate_token():
    _register()
    token = attestation.attest_bundle(BUNDLE)
    extra_rule = {
        'name': 'stopped',
        'description': 'Flags stopped resources.',
        'severity': 'low',
        'field': 'state',
        'operator': 'eq',
        'value': 'stopped',
    }
    policy_bundles.register_bundle(_spec(rules=_rules() + [extra_rule]), replace=True)

    result = attestation.verify_bundle_attestation(BUNDLE, token)
    assert result['valid'] is False
    assert 'content' in result['reason']


def test_apply_upgrades_trust_and_lists_attested_bundles():
    first = _register(BUNDLE)
    _register('second-bundle')
    first_token = attestation.attest_bundle(BUNDLE)
    second_token = attestation.attest_bundle('second-bundle')

    assert attestation.apply_attestation(BUNDLE, first_token) is True
    assert attestation.apply_attestation('second-bundle', second_token) is True
    assert attestation.attested_bundles() == sorted([BUNDLE, 'second-bundle'])
    assert policy_bundles.bundles[BUNDLE].trust == 'attested'
    assert policy_bundles.get_bundle(BUNDLE).trust == 'attested'
    assert attestation.ATTESTED[BUNDLE]['signature'] == first_token['signature']
    assert first.trust == 'community'  # registration returned a detached copy

    with pytest.raises(attestation.AttestationError) as exc_info:
        attestation.apply_attestation(BUNDLE, {})
    assert exc_info.value.args[0]


@pytest.mark.parametrize('value', ['true', '1', 'yes', 'on', 'TRUE', ' On '])
def test_require_attested_fails_until_applied_with_truthy_env(value):
    _register()
    attestation.require_attested(BUNDLE)  # default off
    os.environ[attestation.REQUIRE_ENV] = value

    with pytest.raises(
        attestation.AttestationError,
        match='attested policy bundle required: ' + BUNDLE,
    ):
        attestation.require_attested(BUNDLE)

    attestation.apply_attestation(BUNDLE, attestation.attest_bundle(BUNDLE))
    assert attestation.require_attested(BUNDLE) is None


@pytest.mark.parametrize('value', ['false', '0', 'no', 'off', '', 'maybe'])
def test_require_attested_is_off_for_falsy_env(value):
    _register()
    os.environ[attestation.REQUIRE_ENV] = value
    assert attestation.require_attested(BUNDLE) is None


def test_secret_is_the_phase5_approval_secret_and_change_invalidates_token():
    _register()
    assert attestation.APPROVAL_ENV == 'PEACLOUD_APPROVAL_SECRET'
    os.environ[attestation.APPROVAL_ENV] = 'deployment-secret-one'
    assert attestation._secret() == mcp._secret()

    token = attestation.attest_bundle(BUNDLE)
    assert attestation.verify_bundle_attestation(BUNDLE, token)['valid'] is True

    os.environ[attestation.APPROVAL_ENV] = 'deployment-secret-two'
    result = attestation.verify_bundle_attestation(BUNDLE, token)
    assert result['valid'] is False
    assert 'signature' in result['reason']


def test_reset_clears_attestations_and_restores_community_trust():
    _register()
    token = attestation.attest_bundle(BUNDLE)
    attestation.apply_attestation(BUNDLE, token)
    assert attestation.attested_bundles() == [BUNDLE]

    attestation.reset()
    assert attestation.attested_bundles() == []
    assert policy_bundles.get_bundle(BUNDLE).trust == 'community'
    assert policy_bundles.bundles[BUNDLE].trust == 'community'
    # Verification remains stateless and cryptographic, but the gate re-closes.
    assert attestation.verify_bundle_attestation(BUNDLE, token)['valid'] is True
    os.environ[attestation.REQUIRE_ENV] = 'true'
    with pytest.raises(attestation.AttestationError):
        attestation.require_attested(BUNDLE)
