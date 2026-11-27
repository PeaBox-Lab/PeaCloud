"""Unit tests for the opt-in Phase 15 JSON persistence layer."""

import json

import pytest

from app import persistence


@pytest.fixture(autouse=True)
def reset_store(monkeypatch):
    monkeypatch.delenv('PEACLOUD_TEST_PERSISTENCE_FILE', raising=False)
    yield


def test_default_is_process_memory_only(monkeypatch):
    store = persistence.JsonStore('PEACLOUD_TEST_PERSISTENCE_FILE', 'unit')
    monkeypatch.delenv('PEACLOUD_TEST_PERSISTENCE_FILE', raising=False)
    store.write('acme', 'value', {'n': 1})
    assert store.read('acme', 'value') == {'n': 1}
    assert store.path is None


def test_tenant_scoped_write_read_export_and_reset(monkeypatch, tmp_path):
    path = tmp_path / 'state.json'
    monkeypatch.setenv('PEACLOUD_TEST_PERSISTENCE_FILE', str(path))
    store = persistence.JsonStore('PEACLOUD_TEST_PERSISTENCE_FILE', 'unit')
    store.write('acme', 'value', 1)
    store.write('bravo', 'value', 2)
    assert store.read('acme') == {'value': 1}
    assert store.read('bravo') == {'value': 2}
    exported = store.export('acme')
    assert exported['data'] == {'value': 1}
    assert exported['read_only'] is True
    assert len(exported['content_hash']) == 64
    store.delete('acme', 'value')
    assert store.read('acme') == {}
    store.reset()
    assert not path.exists()
    assert store.tenants() == []


def test_file_persists_across_instances_and_is_atomic(monkeypatch, tmp_path):
    path = tmp_path / 'nested' / 'state.json'
    monkeypatch.setenv('PEACLOUD_TEST_PERSISTENCE_FILE', str(path))
    first = persistence.JsonStore('PEACLOUD_TEST_PERSISTENCE_FILE', 'unit')
    first.write('acme', 'value', ['a', 'b'])
    document = json.loads(path.read_text(encoding='utf-8'))
    assert document['format'] == persistence.FORMAT
    assert document['namespace'] == 'unit'
    second = persistence.JsonStore('PEACLOUD_TEST_PERSISTENCE_FILE', 'unit')
    assert second.read('acme', 'value') == ['a', 'b']
    assert not list(path.parent.glob('*.tmp'))


def test_corrupt_and_incompatible_files_start_empty(monkeypatch, tmp_path):
    path = tmp_path / 'state.json'
    monkeypatch.setenv('PEACLOUD_TEST_PERSISTENCE_FILE', str(path))
    store = persistence.JsonStore('PEACLOUD_TEST_PERSISTENCE_FILE', 'unit')
    path.write_text('{not json', encoding='utf-8')
    assert store.read('acme') == {}
    path.write_text(json.dumps({'format': 'other', 'namespace': 'unit', 'data': {}}), encoding='utf-8')
    assert store.tenants() == []


def test_status_reports_paths_without_values(monkeypatch, tmp_path):
    path = tmp_path / 'state.json'
    monkeypatch.setenv('PEACLOUD_TEST_PERSISTENCE_FILE', str(path))
    store = persistence.JsonStore('PEACLOUD_TEST_PERSISTENCE_FILE', 'unit')
    status = persistence.status({'unit': store})
    assert status['stores']['unit']['durable'] is True
    assert status['stores']['unit']['env'] == 'PEACLOUD_TEST_PERSISTENCE_FILE'
    assert status['read_only'] is True
