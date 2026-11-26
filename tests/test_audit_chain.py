"""Tests for the tenant-scoped, hash-chained audit log."""

import json

import pytest

from app import audit_chain
from app.audit_chain import (
    CHAIN_ENV,
    GENESIS_HASH,
    AuditChain,
    AuditChainError,
    ChainEntry,
    ChainVerificationError,
    _canonical,
    append_event,
    compute_hash,
    export_chain,
    reset,
    verify_chain,
)


@pytest.fixture(autouse=True)
def isolated_chain(monkeypatch):
    monkeypatch.delenv(CHAIN_ENV, raising=False)
    reset()
    yield
    monkeypatch.delenv(CHAIN_ENV, raising=False)
    reset()


# ---------------------------------------------------------------------------
# Hashing
# ---------------------------------------------------------------------------

def test_constants_and_error_hierarchy():
    assert CHAIN_ENV == 'PEACLOUD_AUDIT_CHAIN_FILE'
    assert GENESIS_HASH == '0' * 64
    assert len(GENESIS_HASH) == 64
    assert issubclass(AuditChainError, Exception)
    assert issubclass(ChainVerificationError, AuditChainError)


def test_canonical_json_is_sorted_compact_and_detached_from_types():
    assert _canonical({'b': 1, 'a': {'d': 2, 'c': 3}}) == '{"a":{"c":3,"d":2},"b":1}'

    class Opaque:
        def __str__(self):
            return 'opaque'

    assert _canonical({'x': Opaque()}) == '{"x":"opaque"}'


def test_compute_hash_is_deterministic_and_sensitive_to_every_input():
    event = {'action': 'login', 'tenant': 'acme'}
    digest = compute_hash(0, event, GENESIS_HASH)

    assert digest == compute_hash(0, dict(event), GENESIS_HASH)
    assert len(digest) == 64
    assert set(digest) <= set('0123456789abcdef')
    assert digest != compute_hash(1, event, GENESIS_HASH)
    assert digest != compute_hash(0, {'action': 'logout', 'tenant': 'acme'}, GENESIS_HASH)
    assert digest != compute_hash(0, event, '1' * 64)


# ---------------------------------------------------------------------------
# Append, entries and tenant scoping
# ---------------------------------------------------------------------------

def test_append_builds_ordered_linked_entries():
    chain = AuditChain()
    first = chain.append({'action': 'create'}, 'acme')
    second = chain.append({'action': 'update'}, 'bravo')
    third = chain.append({'action': 'delete'}, 'acme')

    assert isinstance(first, ChainEntry)
    assert [entry.index for entry in (first, second, third)] == [0, 1, 2]
    assert first.previous_hash == GENESIS_HASH
    assert second.previous_hash == first.hash
    assert third.previous_hash == second.hash
    for entry in (first, second, third):
        assert entry.hash == compute_hash(entry.index, entry.event, entry.previous_hash)
        assert isinstance(entry.appended_at, float)
    assert [item['event']['action'] for item in chain.entries()] == [
        'create', 'update', 'delete'
    ]
    assert first.event['tenant'] == 'acme'
    assert second.event['tenant'] == 'bravo'


def test_entries_are_tenant_filtered_and_detached():
    chain = AuditChain()
    chain.append({'action': 'a'}, 'acme')
    chain.append({'action': 'b'}, 'bravo')
    chain.append({'action': 'c'}, 'acme')

    assert [item['event']['action'] for item in chain.entries('acme')] == ['a', 'c']
    assert [item['event']['action'] for item in chain.entries('bravo')] == ['b']
    assert chain.entries('missing') == []
    assert len(chain.entries()) == 3


def test_events_and_entries_are_stored_as_copies():
    details = {'ids': [1]}
    event = {'action': 'read', 'details': details}
    chain = AuditChain()
    entry = chain.append(event, 'acme')

    details['ids'].append(2)
    event['action'] = 'changed'
    assert entry.event['action'] == 'read'
    assert entry.event['details'] == {'ids': [1]}

    detached = chain.entries()[0]
    detached['event']['details']['ids'].append(3)
    assert chain.entries()[0]['event']['details'] == {'ids': [1]}

    as_dict = entry.to_dict()
    as_dict['event']['details']['ids'].append(4)
    assert chain.entries()[0]['event']['details'] == {'ids': [1]}


def test_existing_event_tenant_is_not_overwritten():
    chain = AuditChain()
    entry = chain.append({'action': 'x', 'tenant': 'original'}, 'acme')
    assert entry.event['tenant'] == 'original'
    assert entry.tenant == 'acme'


def test_append_rejects_invalid_events_and_tenants():
    chain = AuditChain()
    for bad_event in (None, 'event', [], 1):
        with pytest.raises(AuditChainError):
            chain.append(bad_event, 'acme')
    for bad_tenant in (None, '', '   ', 3):
        with pytest.raises(AuditChainError):
            chain.append({'action': 'x'}, bad_tenant)
    assert chain.entries() == []


@pytest.mark.parametrize('key', [
    'token', 'Token', 'access_token', 'secret', 'SECRET', 'api_secret',
    'password', 'PASSWORD', 'authorization', 'Authorization',
])
def test_append_rejects_secret_like_keys(key):
    chain = AuditChain()
    with pytest.raises(AuditChainError):
        chain.append({key: 'value', 'action': 'read'}, 'acme')
    assert chain.entries() == []


def test_append_rejects_nested_secret_like_keys():
    chain = AuditChain()
    with pytest.raises(AuditChainError):
        chain.append({'details': {'items': [{'client_secret': 'value'}]}}, 'acme')
    assert chain.entries() == []


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def test_verify_clean_and_empty_chains():
    chain = AuditChain()
    assert chain.verify() == {
        'valid': True,
        'count': 0,
        'errors': [],
        'head': GENESIS_HASH,
        'algorithm': 'sha256',
    }

    chain.append({'action': 'a'}, 'acme')
    second = chain.append({'action': 'b'}, 'bravo')
    result = chain.verify()
    assert result['valid'] is True
    assert result['count'] == 2
    assert result['errors'] == []
    assert result['head'] == second.hash
    assert result['algorithm'] == 'sha256'


def test_verify_detects_event_and_hash_tampering():
    chain = AuditChain()
    chain.append({'action': 'a'}, 'acme')
    chain.append({'action': 'b'}, 'bravo')

    chain._entries[0].event['action'] = 'changed'
    result = chain.verify()
    assert result['valid'] is False
    assert result['errors']

    chain._entries[0].event['action'] = 'a'
    assert chain.verify()['valid'] is True

    chain._entries[1].hash = 'f' * 64
    result = chain.verify()
    assert result['valid'] is False
    assert result['errors']


def test_verify_detects_broken_linkage():
    chain = AuditChain()
    chain.append({'action': 'a'}, 'acme')
    chain.append({'action': 'b'}, 'acme')

    chain._entries[1].previous_hash = GENESIS_HASH
    result = chain.verify()
    assert result['valid'] is False
    assert any('linkage' in error for error in result['errors'])


def test_filtered_verify_still_checks_the_full_store():
    chain = AuditChain()
    chain.append({'action': 'a'}, 'acme')
    chain.append({'action': 'b'}, 'bravo')
    chain.append({'action': 'c'}, 'acme')

    assert chain.verify('acme')['valid'] is True
    assert chain.verify('acme')['count'] == 2

    chain._entries[1].event['action'] = 'tampered'
    result = chain.verify('acme')
    assert result['valid'] is False
    assert result['errors']
    assert result['count'] == 2


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def test_persistence_across_instances_and_clear(tmp_path):
    path = tmp_path / 'nested' / 'chain.json'
    writer = AuditChain(str(path))
    assert writer.entries() == []

    writer.append({'action': 'a'}, 'acme')
    writer.append({'action': 'b'}, 'bravo')
    assert path.exists()
    payload = json.loads(path.read_text(encoding='utf-8'))
    assert payload['version'] == 1
    assert len(payload['entries']) == 2
    assert set(payload['entries'][0]) == {
        'index', 'event', 'previous_hash', 'hash', 'tenant', 'appended_at'
    }

    reader = AuditChain(str(path))
    assert reader.entries() == writer.entries()
    assert reader.verify()['valid'] is True

    third = reader.append({'action': 'c'}, 'acme')
    assert third.index == 2
    assert third.previous_hash == writer.entries()[1]['hash']
    assert reader.verify()['valid'] is True
    assert len(reader.entries()) == 3

    reloaded = AuditChain(str(path))
    assert [item['event']['action'] for item in reloaded.entries()] == ['a', 'b', 'c']
    assert reloaded.verify()['valid'] is True

    reloaded.clear()
    assert not path.exists()
    assert reloaded.entries() == []
    assert reloaded.verify() == {
        'valid': True,
        'count': 0,
        'errors': [],
        'head': GENESIS_HASH,
        'algorithm': 'sha256',
    }


@pytest.mark.parametrize('content', ['', 'not json', '[]', '{}', '{"entries": {"bad": true}}'])
def test_unreadable_persistence_files_start_fresh(tmp_path, content):
    path = tmp_path / 'chain.json'
    path.write_text(content, encoding='utf-8')
    chain = AuditChain(str(path))
    assert chain.entries() == []
    assert chain.verify()['valid'] is True
    assert chain.verify()['count'] == 0


def test_unusable_persisted_entries_are_skipped(tmp_path):
    path = tmp_path / 'chain.json'
    event = {'action': 'ok', 'tenant': 'acme'}
    payload = {
        'version': 1,
        'entries': [
            {
                'index': 0,
                'event': event,
                'previous_hash': GENESIS_HASH,
                'hash': compute_hash(0, event, GENESIS_HASH),
                'tenant': 'acme',
                'appended_at': 1.0,
            },
            {'not': 'an entry'},
        ],
    }
    path.write_text(json.dumps(payload), encoding='utf-8')
    chain = AuditChain(str(path))
    assert [item['event']['action'] for item in chain.entries()] == ['ok']
    assert chain.verify()['valid'] is True


# ---------------------------------------------------------------------------
# Export and module-level helpers
# ---------------------------------------------------------------------------

def test_export_shape_and_entry_determinism():
    chain = AuditChain()
    chain.append({'action': 'a'}, 'acme')
    chain.append({'action': 'b'}, 'bravo')

    exported = chain.export()
    assert set(exported) == {
        'version', 'algorithm', 'entries', 'verification', 'tenant', 'generated_at'
    }
    assert exported['version'] == 1
    assert exported['algorithm'] == 'sha256'
    assert 'bomFormat' not in exported
    assert exported['tenant'] is None
    assert exported['entries'] == chain.entries()
    assert exported['verification'] == chain.verify()
    assert isinstance(exported['generated_at'], float)
    json.dumps(exported)

    again = chain.export()
    assert again['entries'] == exported['entries']
    assert again['verification'] == exported['verification']

    filtered = chain.export('bravo')
    assert filtered['tenant'] == 'bravo'
    assert [item['event']['action'] for item in filtered['entries']] == ['b']
    assert filtered['verification']['count'] == 1


def test_module_helpers_and_reset(tmp_path, monkeypatch):
    path = tmp_path / 'module.json'
    monkeypatch.setenv(CHAIN_ENV, str(path))

    # reset() deliberately ignores CHAIN_ENV: module state stays memory-only.
    reset()
    assert audit_chain.chain.path is None

    entry = append_event({'action': 'a'}, 'acme')
    assert isinstance(entry, ChainEntry)
    assert not path.exists()
    assert verify_chain()['valid'] is True
    assert verify_chain()['count'] == 1
    assert verify_chain('acme')['count'] == 1
    assert verify_chain('bravo')['count'] == 0

    exported = export_chain('acme')
    assert exported['entries'] == [entry.to_dict()]
    assert exported['tenant'] == 'acme'
    assert exported['verification']['count'] == 1

    # A freshly constructed instance does honour the configured path.
    file_chain = AuditChain()
    assert file_chain.path == str(path)
    file_chain.append({'action': 'file'}, 'acme')
    assert path.exists()
    assert file_chain.verify()['valid'] is True

    previous = audit_chain.chain
    reset()
    assert audit_chain.chain is not previous
    assert audit_chain.chain.path is None
    assert audit_chain.chain.entries() == []

    append_event({'action': 'memory-only'}, 'acme')
    assert verify_chain()['count'] == 1
    assert len(json.loads(path.read_text(encoding='utf-8'))['entries']) == 1
