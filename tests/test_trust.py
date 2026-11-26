"""Tests for public-key (Ed25519) bundle signatures and trust tiers."""

import copy
import hashlib
import json
import os
import socket

import pytest

import app.attestation as attestation
import app.policy_bundles as policy_bundles
import app.trust as trust

BUNDLE = 'signed-bundle'
KEY_ID = 'test-key-1'


@pytest.fixture(autouse=True)
def isolated_trust():
    """Reset trust/attestation, isolate env vars, and provide a real keypair."""

    env_names = (
        trust.KEYS_ENV,
        trust.AUTHORITY_ENV,
        attestation.APPROVAL_ENV,
        attestation.REQUIRE_ENV,
    )
    original = {name: os.environ.get(name) for name in env_names}
    trust.reset()
    attestation.reset()
    policy_bundles.reset()
    for name in env_names:
        os.environ.pop(name, None)
    keypair = trust.generate_keypair(KEY_ID)
    try:
        yield keypair
    finally:
        trust.reset()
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


def _spec(name=BUNDLE, *, rules=None, version='1.0.0'):
    return {
        'name': name,
        'version': version,
        'description': 'A declarative bundle for signature tests.',
        'author': 'Test Author',
        'rules': copy.deepcopy(_rules() if rules is None else rules),
        'checksum': 'a' * 64,
    }


def _register_bundle(name=BUNDLE, **overrides):
    return policy_bundles.register_bundle(_spec(name, **overrides))


def _publish(keypair, **overrides):
    return trust.register_key(
        overrides.get('kid', keypair['kid']),
        overrides.get('public_key_pem', keypair['public_key_pem']),
        status=overrides.get('status', 'active'),
        source=overrides.get('source', 'local'),
        checksum=overrides.get('checksum'),
    )


def _sign(name=BUNDLE, keypair=None, kid=KEY_ID):
    return trust.sign_bundle(name, kid, keypair['private_key_pem'])


def _env_keys(entries):
    os.environ[trust.KEYS_ENV] = json.dumps(entries)


def _collect_strings(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _collect_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _collect_strings(item)
    elif isinstance(value, str):
        yield value


# -- module guardrails and key generation ---------------------------------


def test_module_scope_is_bundle_signatures_only():
    doc = trust.__doc__.lower()
    assert trust.FORMAT == 'peacloud-bundle-signature-v1'
    assert trust.TIERS == ('community', 'attested', 'signed')
    assert trust.KEY_STATUSES == ('active', 'revoked')
    assert trust.TIER_RANK == {'community': 0, 'attested': 1, 'signed': 2}
    assert trust.KEYS_ENV == 'PEACLOUD_TRUST_KEYS'
    assert trust.AUTHORITY_ENV == 'PEACLOUD_TRUST_AUTHORITY_URL'
    for phrase in (
        'bundle signatures only', 'not a signed software release',
        'no ca', 'no network', 'never stores a private key', 'optional',
    ):
        assert phrase in doc


def test_generate_keypair_returns_material_to_caller_only(isolated_trust):
    keypair = isolated_trust
    assert set(keypair) == {'kid', 'private_key_pem', 'public_key_pem'}
    assert keypair['kid'] == KEY_ID
    assert 'BEGIN PRIVATE KEY' in keypair['private_key_pem']
    assert 'BEGIN PUBLIC KEY' in keypair['public_key_pem']
    assert trust.list_keys() == []
    assert trust.get_key(KEY_ID) is None
    assert trust.SIGNED == {}
    assert trust.load_errors() == []


@pytest.mark.parametrize('kid', ['', '   ', 'has space', 'bad/slash', 'x' * 65, None])
def test_generate_keypair_rejects_bad_kids(kid):
    with pytest.raises(trust.TrustError) as exc_info:
        trust.generate_keypair(kid)
    assert exc_info.value.status == 400


# -- key registration, validation and lifecycle ---------------------------


def test_register_key_returns_safe_dict_with_checksum_and_fingerprint(isolated_trust):
    keypair = isolated_trust
    entry = _publish(keypair)

    expected = hashlib.sha256(json.dumps(
        {'kid': KEY_ID, 'public_key_pem': keypair['public_key_pem']},
        sort_keys=True, separators=(',', ':'),
    ).encode('utf-8')).hexdigest()
    fingerprint = hashlib.sha256(json.dumps(
        keypair['public_key_pem'].strip(),
        sort_keys=True, separators=(',', ':'),
    ).encode('utf-8')).hexdigest()[:16]
    assert entry == {
        'kid': KEY_ID,
        'status': 'active',
        'source': 'local',
        'checksum': expected,
        'created_at': entry['created_at'],
        'fingerprint': fingerprint,
    }
    assert len(entry['fingerprint']) == 16
    assert 'public_key_pem' not in entry
    assert 'private_key_pem' not in entry
    stored = trust.get_key(KEY_ID)
    assert stored.public_key_pem == keypair['public_key_pem']


@pytest.mark.parametrize('overrides', [
    {'kid': 'bad kid'},
    {'kid': 'x' * 65},
    {'status': 'expired'},
    {'source': 'unknown'},
    {'public_key_pem': 'not-a-pem'},
])
def test_register_key_rejects_invalid_entries(isolated_trust, overrides):
    keypair = isolated_trust
    with pytest.raises(trust.TrustError) as exc_info:
        _publish(keypair, **overrides)
    assert exc_info.value.status == 400
    assert trust.list_keys() == []


def test_register_key_duplicate_is_409(isolated_trust):
    keypair = isolated_trust
    _publish(keypair)
    with pytest.raises(trust.TrustError) as exc_info:
        _publish(keypair, source='authority')
    assert exc_info.value.status == 409
    assert len(trust.list_keys()) == 1


def test_register_honors_supplied_checksum_without_authority(isolated_trust):
    keypair = isolated_trust
    entry = _publish(keypair, checksum='f' * 64)
    assert entry['checksum'] == 'f' * 64
    with pytest.raises(trust.TrustError):
        _publish(keypair, kid='other-key', checksum='not-hex')


def test_list_keys_is_sorted_detached_and_key_material_free(isolated_trust):
    keypair = isolated_trust
    _publish(keypair)
    _publish(dict(keypair, kid='aaa-key'), source='authority')

    listings = trust.list_keys()
    assert [entry['kid'] for entry in listings] == ['aaa-key', KEY_ID]
    listings[0]['status'] = 'tampered'
    assert trust.get_key('aaa-key').status == 'active'
    for entry in listings:
        assert 'public_key_pem' not in entry
        assert 'private_key_pem' not in entry


def test_revoke_key_is_terminal_with_conflict(isolated_trust):
    keypair = isolated_trust
    _publish(keypair)
    assert trust.revoke_key(KEY_ID)['status'] == 'revoked'
    assert trust.get_key(KEY_ID).status == 'revoked'  # no hard delete
    with pytest.raises(trust.TrustError) as exc_info:
        trust.revoke_key(KEY_ID)
    assert exc_info.value.status == 403
    with pytest.raises(trust.TrustError) as exc_info:
        trust.revoke_key('missing-key')
    assert exc_info.value.status == 404


def test_rotation_uses_new_key_after_revoking_old(isolated_trust):
    keypair = isolated_trust
    _publish(keypair)
    trust.revoke_key(KEY_ID)
    rotated = trust.generate_keypair('rotated-key')
    _publish(rotated)
    assert [entry['kid'] for entry in trust.list_keys()] == ['rotated-key', KEY_ID]
    assert trust.get_key(KEY_ID).status == 'revoked'
    assert trust.get_key('rotated-key').status == 'active'


# -- environment loading and checksum pinning -----------------------------


def test_env_loading_registers_multiple_keys(isolated_trust):
    keypair = isolated_trust
    second = trust.generate_keypair('env-key-2')
    _env_keys([
        {'kid': KEY_ID, 'public_key_pem': keypair['public_key_pem'],
         'status': 'active', 'source': 'local'},
        {'kid': 'env-key-2', 'public_key_pem': second['public_key_pem'],
         'status': 'active', 'source': 'authority'},
    ])
    assert [entry['kid'] for entry in trust.list_keys()] == ['env-key-2', KEY_ID]
    assert trust.load_errors() == []
    assert trust.get_key('env-key-2').source == 'authority'


def test_malformed_env_json_is_non_fatal(isolated_trust):
    os.environ[trust.KEYS_ENV] = '{not-json'
    assert trust.list_keys() == []
    assert trust.load_errors() and 'not valid JSON' in trust.load_errors()[0]


@pytest.mark.parametrize('value', ['{}', '"text"', '42'])
def test_env_must_be_a_json_list(isolated_trust, value):
    os.environ[trust.KEYS_ENV] = value
    assert trust.list_keys() == []
    assert trust.load_errors()


def test_bad_env_entries_are_skipped_individually(isolated_trust):
    keypair = isolated_trust
    _env_keys([
        'not-an-object',
        {'kid': 'bad kid', 'public_key_pem': keypair['public_key_pem']},
        {'kid': 'bad-pem', 'public_key_pem': 'not-a-pem'},
        {'kid': 'bad-status', 'public_key_pem': keypair['public_key_pem'],
         'status': 'unknown'},
        {'kid': KEY_ID, 'public_key_pem': keypair['public_key_pem']},
        {'kid': KEY_ID, 'public_key_pem': keypair['public_key_pem']},
        {'kid': 'good-key', 'public_key_pem': keypair['public_key_pem'],
         'source': 'authority', 'checksum': '0' * 64},
    ])
    errors = trust.load_errors()
    assert len(errors) >= 5
    assert [entry['kid'] for entry in trust.list_keys()] == ['good-key', KEY_ID]
    assert trust.get_key('good-key').checksum == '0' * 64


def test_authority_checksum_mismatch_in_env_is_rejected(isolated_trust):
    keypair = isolated_trust
    os.environ[trust.AUTHORITY_ENV] = 'https://authority.example/keys'
    _env_keys([{
        'kid': KEY_ID, 'public_key_pem': keypair['public_key_pem'],
        'source': 'authority', 'checksum': '0' * 64,
    }])
    assert trust.list_keys() == []
    assert any('checksum mismatch' in error for error in trust.load_errors())


def test_authority_checksum_pinning_on_register(isolated_trust):
    keypair = isolated_trust
    os.environ[trust.AUTHORITY_ENV] = 'https://authority.example/keys'
    with pytest.raises(trust.TrustError) as exc_info:
        _publish(keypair, source='authority', checksum='0' * 64)
    assert exc_info.value.status == 400
    actual = hashlib.sha256(json.dumps(
        {'kid': KEY_ID, 'public_key_pem': keypair['public_key_pem']},
        sort_keys=True, separators=(',', ':'),
    ).encode('utf-8')).hexdigest()
    assert _publish(keypair, source='authority', checksum=actual)['checksum'] == actual


# -- signing ---------------------------------------------------------------


def test_sign_bundle_returns_token_without_private_key(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)

    assert set(token) == {
        'format', 'bundle', 'content_hash', 'kid', 'signature', 'signed_at',
    }
    assert token['format'] == trust.FORMAT
    assert token['bundle'] == BUNDLE
    assert token['content_hash'] == attestation.content_hash(BUNDLE)
    assert token['kid'] == KEY_ID
    assert isinstance(token['signed_at'], float)
    assert token['signature'] and '=' not in token['signature']
    assert 'private' not in json.dumps(token).lower()
    assert trust.SIGNED == {}  # signing is stateless


def test_sign_unknown_bundle_is_404(isolated_trust):
    keypair = isolated_trust
    _publish(keypair)
    with pytest.raises(trust.TrustError) as exc_info:
        _sign('no-such-bundle', keypair)
    assert exc_info.value.status == 404


def test_sign_empty_name_is_400(isolated_trust):
    keypair = isolated_trust
    _publish(keypair)
    with pytest.raises(trust.TrustError) as exc_info:
        _sign('   ', keypair)
    assert exc_info.value.status == 400


def test_sign_unknown_key_is_404(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    with pytest.raises(trust.TrustError) as exc_info:
        _sign(keypair=keypair)
    assert exc_info.value.status == 404


def test_sign_revoked_key_is_400(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    trust.revoke_key(KEY_ID)
    with pytest.raises(trust.TrustError) as exc_info:
        _sign(keypair=keypair)
    assert exc_info.value.status == 400


def test_sign_private_key_mismatch_is_400(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    other = trust.generate_keypair('other-key')
    with pytest.raises(trust.TrustError, match='does not match'):
        trust.sign_bundle(BUNDLE, KEY_ID, other['private_key_pem'])


@pytest.mark.parametrize('private_pem', ['', 'not-a-pem', None, 42])
def test_sign_bad_private_pem_is_400(isolated_trust, private_pem):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    with pytest.raises(trust.TrustError) as exc_info:
        trust.sign_bundle(BUNDLE, KEY_ID, private_pem)
    assert exc_info.value.status == 400


# -- verification ----------------------------------------------------------


def test_valid_signature_passes_all_checks(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    result = trust.verify_bundle_signature(BUNDLE, token)

    assert result == {
        'valid': True,
        'tier': 'signed',
        'checks': {
            'format': True, 'key': True, 'signature': True,
            'revoked': True, 'content_hash': True,
        },
        'reason': '',
        'kid': KEY_ID,
    }


def test_explicit_content_hash_allows_verification_without_bundle(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    policy_bundles.delete_bundle(BUNDLE)
    result = trust.verify_bundle_signature(
        BUNDLE, token, content_hash=token['content_hash'],
    )
    assert result['valid'] is True


def test_tampered_bundle_name_fails(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _register_bundle('other-bundle')
    _publish(keypair)
    token = _sign(keypair=keypair)
    result = trust.verify_bundle_signature('other-bundle', token)
    assert result['valid'] is False
    assert 'bundle' in result['reason']


def test_changed_bundle_content_fails_hash_check(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    extra_rule = {
        'name': 'stopped', 'description': 'Flags stopped resources.',
        'severity': 'medium', 'field': 'state', 'operator': 'eq',
        'value': 'stopped',
    }
    policy_bundles.register_bundle(_spec(rules=_rules() + [extra_rule]), replace=True)
    result = trust.verify_bundle_signature(BUNDLE, token)
    assert result['valid'] is False
    assert result['checks']['content_hash'] is False
    assert 'content hash' in result['reason']


@pytest.mark.parametrize('field_name,replacement', [
    ('signature', 'A' + 'B' * 42),
    ('content_hash', '1' * 64),
    ('signed_at', 'not-a-time'),
    ('format', 'peacloud-bundle-signature-v2'),
])
def test_tampered_token_fields_fail(isolated_trust, field_name, replacement):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = dict(_sign(keypair=keypair), **{field_name: replacement})
    result = trust.verify_bundle_signature(BUNDLE, token)
    assert result['valid'] is False
    assert result['reason']


def test_tampered_signature_fails_signature_check(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    last = token['signature'][-1]
    token['signature'] = token['signature'][:-1] + ('A' if last != 'A' else 'B')
    result = trust.verify_bundle_signature(BUNDLE, token)
    assert result['valid'] is False
    assert result['checks']['signature'] is False
    assert result['checks']['key'] is True
    assert result['checks']['revoked'] is True


def test_unknown_and_other_registered_key_ids_fail(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)

    unknown = dict(token, kid='missing-key')
    unknown_result = trust.verify_bundle_signature(BUNDLE, unknown)
    assert unknown_result['valid'] is False
    assert unknown_result['kid'] == 'missing-key'
    assert unknown_result['checks']['key'] is False

    other = trust.generate_keypair('other-key')
    _publish(other)
    mismatched = dict(token, kid='other-key')
    mismatched_result = trust.verify_bundle_signature(BUNDLE, mismatched)
    assert mismatched_result['valid'] is False
    assert mismatched_result['checks']['signature'] is False


def test_revoked_key_fails_verification(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    trust.revoke_key(KEY_ID)
    result = trust.verify_bundle_signature(BUNDLE, token)
    assert result['valid'] is False
    assert result['checks']['revoked'] is False
    assert 'revoked' in result['reason']


@pytest.mark.parametrize('token', [
    None, 'not-a-token', 42, [], {}, {'format': trust.FORMAT},
    {'format': trust.FORMAT, 'bundle': BUNDLE, 'kid': KEY_ID,
     'signature': 'x', 'content_hash': 'a' * 64, 'signed_at': 'now'},
    {'format': trust.FORMAT, 'bundle': BUNDLE, 'kid': KEY_ID,
     'signature': 'x', 'content_hash': 'short', 'signed_at': 1.0},
    {'format': trust.FORMAT, 'bundle': BUNDLE, 'kid': KEY_ID,
     'signature': '%%%', 'content_hash': 'a' * 64, 'signed_at': 1.0},
])
def test_malformed_tokens_never_raise(isolated_trust, token):
    _register_bundle()
    result = trust.verify_bundle_signature(BUNDLE, token)
    assert result['valid'] is False
    assert result['tier'] == 'community'
    assert result['reason']
    assert set(result['checks']) == {
        'format', 'key', 'signature', 'revoked', 'content_hash',
    }


def test_noncanonical_base64_signature_is_rejected(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    padded = dict(token, signature=token['signature'] + '=')
    result = trust.verify_bundle_signature(BUNDLE, padded)
    assert result['valid'] is False
    assert 'canonical' in result['reason']


# -- applying signatures and effective tiers ------------------------------


def test_apply_signature_stores_detached_token(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    assert trust.apply_signature(BUNDLE, token) == {
        'bundle': BUNDLE, 'applied': True, 'tier': 'signed', 'kid': KEY_ID,
    }
    assert trust.signed_bundles() == [BUNDLE]
    stored = trust.SIGNED[BUNDLE]
    assert stored['kid'] == KEY_ID
    assert stored['content_hash'] == token['content_hash']
    assert stored['token'] == token
    assert stored['token'] is not token
    token['signature'] = 'tampered-after-apply'
    assert trust.SIGNED[BUNDLE]['token']['signature'] != token['signature']


def test_apply_invalid_signature_raises_without_state_change(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    token = _sign(keypair=keypair)
    with pytest.raises(trust.TrustError) as exc_info:
        trust.apply_signature(BUNDLE, dict(token, kid='missing-key'))
    assert exc_info.value.status == 400
    assert trust.signed_bundles() == []
    assert trust.SIGNED == {}


@pytest.mark.parametrize('token', [None, {}, 'nope'])
def test_apply_malformed_token_raises_400(isolated_trust, token):
    _register_bundle()
    with pytest.raises(trust.TrustError) as exc_info:
        trust.apply_signature(BUNDLE, token)
    assert exc_info.value.status == 400
    assert trust.SIGNED == {}


def test_effective_tier_signed(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    trust.apply_signature(BUNDLE, _sign(keypair=keypair))
    tier = trust.effective_tier(BUNDLE)
    assert tier == {
        'bundle': BUNDLE, 'tier': 'signed', 'signed': True,
        'attested': False, 'read_only': True,
    }


@pytest.mark.parametrize('attested,expected', [(False, 'community'), (True, 'attested')])
def test_effective_tier_without_signature(isolated_trust, attested, expected):
    _register_bundle()
    tier = trust.effective_tier(BUNDLE, attested=attested)
    assert tier == {
        'bundle': BUNDLE, 'tier': expected, 'signed': False,
        'attested': attested, 'read_only': True,
    }


def test_stale_signature_downgrades_tier(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    trust.apply_signature(BUNDLE, _sign(keypair=keypair))
    assert trust.effective_tier(BUNDLE)['tier'] == 'signed'

    extra_rule = {
        'name': 'stopped', 'description': 'Flags stopped resources.',
        'severity': 'medium', 'field': 'state', 'operator': 'eq',
        'value': 'stopped',
    }
    policy_bundles.register_bundle(_spec(rules=_rules() + [extra_rule]), replace=True)
    stale = trust.effective_tier(BUNDLE, attested=True)
    assert stale['tier'] == 'attested'
    assert stale['signed'] is False
    assert stale['signature_stale'] is True
    assert trust.signed_bundles() == [BUNDLE]  # application is process-local


def test_revoked_key_downgrades_tier_without_staleness(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair)
    trust.apply_signature(BUNDLE, _sign(keypair=keypair))
    trust.revoke_key(KEY_ID)
    tier = trust.effective_tier(BUNDLE, attested=True)
    assert tier['tier'] == 'attested'
    assert tier['signed'] is False
    assert 'signature_stale' not in tier


def test_require_tier_gating_and_invalid_minimum(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    assert trust.require_tier(BUNDLE, 'community') is None
    assert trust.require_tier(BUNDLE, 'attested', attested=True) is None
    with pytest.raises(trust.TrustError) as exc_info:
        trust.require_tier(BUNDLE, 'signed', attested=True)
    assert exc_info.value.status == 403
    with pytest.raises(trust.TrustError) as exc_info:
        trust.require_tier(BUNDLE, 'bogus')
    assert exc_info.value.status == 400
    _publish(keypair)
    trust.apply_signature(BUNDLE, _sign(keypair=keypair))
    assert trust.require_tier(BUNDLE, 'signed') is None


# -- authority plan --------------------------------------------------------


def test_authority_plan_unconfigured_describes_local_authority_keys(isolated_trust):
    keypair = isolated_trust
    _publish(keypair, source='authority')
    plan = trust.authority_plan(BUNDLE)
    assert plan == {
        'authority_configured': False,
        'sources': [{
            'name': BUNDLE, 'kid': KEY_ID,
            'checksum': trust.get_key(KEY_ID).checksum,
            'url': '', 'pinned': True,
            'note': 'local authority key; no authority URL configured',
        }],
        'count': 1,
        'read_only': True,
        'note': 'Plan only: no fetch is performed; checksums must be verified offline.',
    }


def test_authority_plan_configured_https_adds_url(isolated_trust):
    keypair = isolated_trust
    url = 'https://authority.example/keys'
    os.environ[trust.AUTHORITY_ENV] = url
    _publish(keypair, source='authority')
    plan = trust.authority_plan()
    assert plan['authority_configured'] is True
    assert plan['count'] == 1
    assert plan['sources'][0] == {
        'name': '*', 'kid': KEY_ID,
        'checksum': trust.get_key(KEY_ID).checksum,
        'url': url, 'pinned': True,
    }
    assert 'note' not in plan['sources'][0]


@pytest.mark.parametrize('url', [
    'http://localhost:8080/keys',
    'http://127.0.0.1:8080/keys',
])
def test_authority_plan_allows_local_http(isolated_trust, url):
    os.environ[trust.AUTHORITY_ENV] = url
    plan = trust.authority_plan()
    assert plan['authority_configured'] is True
    assert plan['sources'] == []


@pytest.mark.parametrize('url', [
    'http://example.com/keys',
    'ftp://authority.example/keys',
    'not-a-url',
    'https://user:pass@authority.example/keys',
])
def test_authority_plan_rejects_invalid_urls(isolated_trust, url):
    os.environ[trust.AUTHORITY_ENV] = url
    plan = trust.authority_plan()
    assert plan['authority_configured'] is True
    assert plan['count'] == 1
    assert plan['sources'][0]['url'] == url
    assert plan['sources'][0]['pinned'] is False
    assert plan['sources'][0]['reason']


def test_authority_plan_performs_no_network(isolated_trust, monkeypatch):
    keypair = isolated_trust
    os.environ[trust.AUTHORITY_ENV] = 'https://authority.example/keys'
    _publish(keypair, source='authority')

    def forbidden(*args, **kwargs):
        raise AssertionError('authority_plan must not use the network')

    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    plan = trust.authority_plan()
    assert plan['read_only'] is True
    assert plan['sources'][0]['url'] == 'https://authority.example/keys'


# -- reset and safety invariants ------------------------------------------


def test_reset_clears_keys_signatures_flags_and_errors(isolated_trust):
    keypair = isolated_trust
    os.environ[trust.KEYS_ENV] = '{bad json'
    os.environ[trust.AUTHORITY_ENV] = 'https://authority.example/keys'
    assert trust.load_errors()
    _register_bundle()
    _publish(keypair)
    trust.apply_signature(BUNDLE, _sign(keypair=keypair))

    os.environ.pop(trust.KEYS_ENV, None)  # otherwise a later load re-reports it
    trust.reset()
    assert trust.list_keys() == []
    assert trust.get_key(KEY_ID) is None
    assert trust.signed_bundles() == []
    assert trust.SIGNED == {}
    assert trust.load_errors() == []
    assert trust.effective_tier(BUNDLE)['tier'] == 'community'


def test_no_public_api_returns_key_material(isolated_trust):
    keypair = isolated_trust
    _register_bundle()
    _publish(keypair, source='authority')
    os.environ[trust.AUTHORITY_ENV] = 'https://authority.example/keys'
    token = _sign(keypair=keypair)
    trust.apply_signature(BUNDLE, token)

    outputs = [
        trust.list_keys(),
        trust.get_key(KEY_ID).to_dict(),
        trust.register_key('extra-key', keypair['public_key_pem']),
        trust.revoke_key('extra-key'),
        token,
        trust.verify_bundle_signature(BUNDLE, token),
        trust.apply_signature('signed-bundle', token),
        trust.effective_tier(BUNDLE),
        trust.authority_plan(BUNDLE),
    ]
    for output in outputs:
        assert 'private_key_pem' not in output
        assert 'public_key_pem' not in output
        assert not any(
            'PRIVATE KEY' in text for text in _collect_strings(output)
        )
