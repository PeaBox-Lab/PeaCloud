"""Tests for tenant-scoped inventory snapshots and deterministic drift diffs."""

import json
from types import SimpleNamespace

import pytest

from app import inventory, snapshots
from app.snapshots import SnapshotError, SnapshotStore

_FIELDS = ('id', 'name', 'provider', 'type', 'region', 'state', 'tags', 'extra', 'source')


@pytest.fixture(autouse=True)
def _clean_snapshot_state(monkeypatch):
    monkeypatch.delenv(snapshots.SNAPSHOT_ENV, raising=False)
    snapshots.reset()
    yield
    # Keep the env in place so reset() removes any file the test configured.
    snapshots.reset()
    monkeypatch.delenv(snapshots.SNAPSHOT_ENV, raising=False)


def resource(resource_id='vm-1', **overrides):
    data = {
        'id': resource_id,
        'name': f'name-{resource_id}',
        'provider': 'AWS',
        'type': 'Virtual machine',
        'region': 'ap-south-1',
        'state': 'running',
        'tenant': 'should-be-dropped',
        'tags': {'env': 'dev'},
        'extra': {'vcpus': 2},
        'source': 'demo',
        'not-a-known-field': 'drop-me',
    }
    data.update(overrides)
    return data


def expected(resource_id='vm-1', **overrides):
    raw = resource(resource_id, **overrides)
    return {
        key: (dict(raw[key]) if key in ('tags', 'extra') else raw[key])
        for key in _FIELDS
    }


def test_create_normalizes_and_sorts_resources():
    snapshot = snapshots.create_snapshot(
        'acme',
        'baseline',
        resources=[resource('vm-2'), resource('vm-1', name='first')],
        source='manual',
    )

    assert snapshot.tenant == 'acme'
    assert snapshot.name == 'baseline'
    assert snapshot.source == 'manual'
    assert len(snapshot.id) == 32
    assert snapshot.created_at > 0
    assert snapshot.resources == [
        expected('vm-1', name='first'),
        expected('vm-2'),
    ]
    assert all(set(item) == set(_FIELDS) for item in snapshot.resources)

    stored = snapshots.get_snapshot(snapshot.id, 'acme')
    assert stored is not None
    assert stored.to_dict() == snapshot.to_dict()
    assert stored.to_dict()['resource_count'] == 2


def test_to_dict_is_detached_from_the_snapshot():
    snapshot = snapshots.create_snapshot('acme', resources=[resource()])
    payload = snapshot.to_dict()
    payload['resources'][0]['tags']['env'] = 'mutated'
    payload['resources'].append({'id': 'injected'})

    assert snapshot.resources == [expected()]
    assert snapshots.get_snapshot(snapshot.id, 'acme').resources == [expected()]


def test_create_reads_inventory_when_resources_omitted(monkeypatch):
    calls = []

    def fake_resource_dicts(tenant):
        calls.append(tenant)
        return [resource('db-1'), resource('vm-1')]

    monkeypatch.setattr(inventory, 'resource_dicts', fake_resource_dicts)

    snapshot = snapshots.create_snapshot('acme')

    assert calls == ['acme']
    assert [item['id'] for item in snapshot.resources] == ['db-1', 'vm-1']


def test_create_validates_inputs():
    with pytest.raises(SnapshotError):
        snapshots.create_snapshot('', resources=[resource()])
    with pytest.raises(SnapshotError):
        snapshots.create_snapshot('acme', name='', resources=[resource()])
    with pytest.raises(SnapshotError):
        snapshots.create_snapshot('acme', resources=[{'name': 'no-id'}])
    with pytest.raises(SnapshotError):
        snapshots.create_snapshot('acme', resources='not-a-list')

    with pytest.raises(SnapshotError):
        snapshots.list_snapshots('')


def test_tenant_isolation_across_all_operations():
    acme = snapshots.create_snapshot('acme', 'one', resources=[resource('a')])
    other = snapshots.create_snapshot('other', 'two', resources=[resource('b')])

    assert [item['id'] for item in snapshots.list_snapshots('acme')] == [acme.id]
    assert [item['id'] for item in snapshots.list_snapshots('other')] == [other.id]
    assert snapshots.get_snapshot(acme.id, 'other') is None
    assert snapshots.get_snapshot(other.id, 'acme') is None
    assert snapshots.latest('acme').id == acme.id
    assert snapshots.latest('other').id == other.id
    assert snapshots.delete_snapshot(acme.id, 'other') is False
    assert snapshots.delete_snapshot(acme.id, 'acme') is True
    assert snapshots.list_snapshots('acme') == []
    assert [item['id'] for item in snapshots.list_snapshots('other')] == [other.id]


def test_get_list_latest_and_delete():
    first = snapshots.create_snapshot('acme', 'first', resources=[resource('a')])
    second = snapshots.create_snapshot('acme', 'second', resources=[resource('a'), resource('b')])

    assert snapshots.get_snapshot('missing', 'acme') is None
    assert snapshots.get_snapshot(first.id, 'acme').to_dict()['name'] == 'first'
    assert [item['id'] for item in snapshots.list_snapshots('acme')] == [first.id, second.id]
    assert snapshots.latest('acme').id == second.id

    assert snapshots.delete_snapshot('missing', 'acme') is False
    assert snapshots.delete_snapshot(second.id, 'acme') is True
    assert snapshots.delete_snapshot(second.id, 'acme') is False
    assert snapshots.latest('acme').id == first.id


def test_latest_uses_highest_created_at_not_insertion_order(monkeypatch):
    moments = iter([100.0, 300.0, 200.0])
    monkeypatch.setattr(snapshots, 'time', SimpleNamespace(time=lambda: next(moments)))

    early = snapshots.create_snapshot('acme', 'early', resources=[resource('a')])
    late = snapshots.create_snapshot('acme', 'late', resources=[resource('b')])
    middle = snapshots.create_snapshot('acme', 'middle', resources=[resource('c')])

    assert snapshots.latest('acme').id == late.id
    assert [item['id'] for item in snapshots.list_snapshots('acme')] == [
        early.id, middle.id, late.id,
    ]


def test_diff_added_removed_and_field_level_changes():
    result = snapshots.diff_snapshots(
        'acme',
        left=[
            resource('a', name='old', region='r1', state='running'),
            resource('c'),
        ],
        right=[
            resource('a', name='new', region='r2', state='stopped'),
            resource('b'),
        ],
    )

    assert result['tenant'] == 'acme'
    assert result['from'] is None and result['to'] is None
    assert result['read_only'] is True
    assert [item['id'] for item in result['added']] == ['b']
    assert [item['id'] for item in result['removed']] == ['c']
    assert all(set(item) == set(_FIELDS) for item in result['added'] + result['removed'])

    assert len(result['changed']) == 1
    change = result['changed'][0]
    assert change['id'] == 'a'
    assert change['name'] == 'new'
    assert change['severity'] == 'high'
    fields = {entry['field']: entry for entry in change['changes']}
    assert set(fields) == {'name', 'region', 'state'}
    assert fields['name'] == {'field': 'name', 'before': 'old', 'after': 'new'}
    assert fields['region'] == {'field': 'region', 'before': 'r1', 'after': 'r2'}
    assert fields['state'] == {'field': 'state', 'before': 'running', 'after': 'stopped'}

    assert result['summary'] == {
        'added': 1, 'removed': 1, 'changed': 1, 'total_changes': 3,
    }


def test_diff_severity_for_medium_and_low_changes():
    medium = snapshots.diff_snapshots(
        'acme',
        left=[resource('m', provider='AWS', type='Virtual machine', region='r1',
                       tags={'env': 'dev'})],
        right=[resource('m', provider='Azure', type='Database', region='r2',
                        tags={'env': 'prod'})],
    )
    assert medium['changed'][0]['severity'] == 'medium'
    assert {entry['field'] for entry in medium['changed'][0]['changes']} == {
        'provider', 'type', 'region', 'tags',
    }

    low = snapshots.diff_snapshots(
        'acme',
        left=[resource('l', name='old', extra={'vcpus': 2}, source='one')],
        right=[resource('l', name='new', extra={'vcpus': 4}, source='two')],
    )
    assert low['changed'][0]['severity'] == 'low'
    assert {entry['field'] for entry in low['changed'][0]['changes']} == {
        'name', 'extra', 'source',
    }
    assert low['summary']['total_changes'] == 3

    identical = snapshots.diff_snapshots('acme', left=[resource()], right=[resource()])
    assert identical['changed'] == []
    assert identical['summary'] == {
        'added': 0, 'removed': 0, 'changed': 0, 'total_changes': 0,
    }


def test_diff_by_ids_and_unknown_ids():
    first = snapshots.create_snapshot('acme', 'first', resources=[resource('a')])
    second = snapshots.create_snapshot(
        'acme', 'second', resources=[resource('a', state='stopped'), resource('b')]
    )
    other = snapshots.create_snapshot('other', 'other', resources=[resource('a')])

    result = snapshots.diff_snapshots('acme', from_id=first.id, to_id=second.id)
    assert result['from'] == {
        'id': first.id, 'name': 'first', 'created_at': first.created_at,
    }
    assert result['to'] == {
        'id': second.id, 'name': 'second', 'created_at': second.created_at,
    }
    assert result['changed'][0]['severity'] == 'high'

    with pytest.raises(SnapshotError):
        snapshots.diff_snapshots('acme', from_id='missing', to_id=second.id)
    with pytest.raises(SnapshotError):
        snapshots.diff_snapshots('acme', from_id=first.id, to_id=other.id)


def test_diff_without_ids_uses_earliest_and_latest(monkeypatch):
    moments = iter([100.0, 200.0, 300.0])
    monkeypatch.setattr(snapshots, 'time', SimpleNamespace(time=lambda: next(moments)))

    first = snapshots.create_snapshot(
        'acme', 'first', resources=[resource('a'), resource('b')]
    )
    snapshots.create_snapshot(
        'acme', 'second', resources=[resource('a'), resource('c')]
    )
    third = snapshots.create_snapshot(
        'acme', 'third',
        resources=[resource('a', state='stopped'), resource('c'), resource('d')],
    )

    result = snapshots.diff_snapshots('acme')
    assert result['from']['id'] == first.id
    assert result['to']['id'] == third.id
    assert [item['id'] for item in result['added']] == ['c', 'd']
    assert [item['id'] for item in result['removed']] == ['b']
    assert result['summary'] == {
        'added': 2, 'removed': 1, 'changed': 1, 'total_changes': 1,
    }


def test_diff_latest_with_no_snapshots_never_reads_inventory(monkeypatch):
    def forbidden(tenant):
        raise AssertionError('inventory must not be read when diffing snapshots')

    monkeypatch.setattr(inventory, 'resource_dicts', forbidden)

    result = snapshots.diff_latest('acme')

    assert result == {
        'tenant': 'acme',
        'from': None,
        'to': None,
        'added': [],
        'removed': [],
        'changed': [],
        'summary': {'added': 0, 'removed': 0, 'changed': 0, 'total_changes': 0},
        'read_only': True,
    }


def test_diff_latest_with_one_snapshot_diffs_from_empty():
    only = snapshots.create_snapshot(
        'acme', 'only', resources=[resource('b'), resource('a')]
    )

    result = snapshots.diff_latest('acme')

    assert result['from'] is None
    assert result['to']['id'] == only.id
    assert [item['id'] for item in result['added']] == ['a', 'b']
    assert result['removed'] == []
    assert result['changed'] == []


def test_diff_latest_uses_last_two_snapshots(monkeypatch):
    moments = iter([100.0, 200.0, 300.0])
    monkeypatch.setattr(snapshots, 'time', SimpleNamespace(time=lambda: next(moments)))

    snapshots.create_snapshot('acme', 'oldest', resources=[resource('old')])
    middle = snapshots.create_snapshot('acme', 'middle', resources=[resource('a')])
    newest = snapshots.create_snapshot(
        'acme', 'newest', resources=[resource('a', state='stopped'), resource('b')]
    )

    result = snapshots.diff_latest('acme')

    assert result['from']['id'] == middle.id
    assert result['to']['id'] == newest.id
    assert [item['id'] for item in result['added']] == ['b']
    assert [item['id'] for item in result['removed']] == []
    assert result['changed'][0]['severity'] == 'high'


def test_file_persistence_across_store_instances(tmp_path):
    path = tmp_path / 'nested' / 'snapshots.json'
    first_store = SnapshotStore(str(path))
    snapshot = first_store.create('acme', 'saved', resources=[resource('a'), resource('b')])

    assert path.exists()
    payload = json.loads(path.read_text(encoding='utf-8'))
    assert payload['version'] == 1
    assert payload['snapshots'][0]['resource_count'] == 2

    second_store = SnapshotStore(str(path))
    assert [item['id'] for item in second_store.list('acme')] == [snapshot.id]
    assert second_store.get(snapshot.id, 'acme').resources == [
        expected('a'), expected('b'),
    ]
    assert second_store.latest('acme').id == snapshot.id

    assert second_store.delete(snapshot.id, 'acme') is True
    assert SnapshotStore(str(path)).list('acme') == []


def test_module_env_file_is_loaded_lazily_and_removed_by_reset(tmp_path, monkeypatch):
    path = tmp_path / 'module-snapshots.json'
    monkeypatch.setenv(snapshots.SNAPSHOT_ENV, str(path))
    created = snapshots.create_snapshot('acme', resources=[resource('a')])

    # Simulate a fresh module instance: no in-memory state, same configured file.
    snapshots._store._loaded = False
    snapshots._store._snapshots = []
    snapshots._store._active_path = None
    assert [item['id'] for item in snapshots.list_snapshots('acme')] == [created.id]

    snapshots.reset()
    assert not path.exists()
    assert snapshots.list_snapshots('acme') == []


def test_corrupt_file_starts_empty_and_recovers_on_next_write(tmp_path, monkeypatch):
    path = tmp_path / 'broken.json'
    path.write_text('{ this is not json', encoding='utf-8')
    monkeypatch.setenv(snapshots.SNAPSHOT_ENV, str(path))

    assert snapshots.list_snapshots('acme') == []

    created = snapshots.create_snapshot('acme', resources=[resource('a')])
    reloaded = json.loads(path.read_text(encoding='utf-8'))
    assert reloaded['snapshots'][0]['id'] == created.id


def test_malformed_records_are_ignored_when_loading(tmp_path, monkeypatch):
    path = tmp_path / 'records.json'
    valid = snapshots.Snapshot(
        id='abc123',
        tenant='acme',
        name='kept',
        created_at=10.0,
        resources=[expected('a')],
    ).to_dict()
    path.write_text(
        json.dumps({'version': 1, 'snapshots': [None, {'id': ''}, valid]}),
        encoding='utf-8',
    )
    monkeypatch.setenv(snapshots.SNAPSHOT_ENV, str(path))

    listed = snapshots.list_snapshots('acme')

    assert [item['id'] for item in listed] == ['abc123']
    assert listed[0]['resources'] == [expected('a')]
