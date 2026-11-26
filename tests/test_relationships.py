"""Tests for the heuristic, read-only, tenant-scoped relationship graph."""

import copy
from types import SimpleNamespace

import pytest

from app import inventory, relationships
from app.relationships import (
    DEPENDS_KEYS,
    OWNER_REF_KEYS,
    PARENT_KEYS,
    RelationshipsError,
    _norm,
    _resolve_id,
    _values,
    build_graph,
    cycles,
    neighbors,
    paths,
    reset,
    summary,
)

TENANT = 'demo'


def _resource(resource_id, name=None, *, tags=None, extra=None, tenant=TENANT,
              provider='AWS', resource_type='Virtual machine'):
    return {
        'id': resource_id,
        'name': name if name is not None else resource_id,
        'provider': provider,
        'type': resource_type,
        'region': 'ap-south-1',
        'state': 'running',
        'tenant': tenant,
        'tags': dict(tags or {}),
        'extra': dict(extra or {}),
        'source': 'test',
    }


DEFAULT_RESOURCES = [
    _resource('web-1', 'Payments API',
              tags={'depends_on': 'db-1', 'parent': 'App One'}),
    _resource('db-1', 'Customer DB'),
    _resource('app-1', 'App One', extra={'owner_ref': 'ops-1'}),
    _resource('ops-1', 'Ops Team'),
    _resource('cache-1', 'Redis Cache',
              tags={'kubernetes.io/owner-ref': 'app-1'}),
    _resource('worker-1', 'Worker',
              extra={'Dependencies': ['db-1, cache-1', {'name': 'App One'}]}),
    _resource('orphan-1', 'Orphan', tags={'dependson': 'does-not-exist'}),
]


def _patch_inventory(monkeypatch, resources):
    """Serve deep copies of ``resources``, filtered to the requested tenant."""

    snapshot = copy.deepcopy(list(resources))
    calls = []

    def fake_resource_dicts(tenant):
        calls.append(tenant)
        return copy.deepcopy([
            item for item in snapshot if item.get('tenant') == tenant
        ])

    monkeypatch.setattr(inventory, 'resource_dicts', fake_resource_dicts)
    return calls


@pytest.fixture(autouse=True)
def isolated_relationships(monkeypatch):
    """Keep relationship state stateless and inventory fixtures deterministic."""

    reset()
    _patch_inventory(monkeypatch, DEFAULT_RESOURCES)
    yield
    reset()


def _edges(graph, source, target=None):
    return [edge for edge in graph['edges']
            if edge['source'] == source
            and (target is None or edge['target'] == target)]


def _chain(ids, *, reverse=False):
    """Resources forming a single directed chain (or its reverse)."""

    result = []
    for index, resource_id in enumerate(ids):
        next_index = index - 1 if reverse else index + 1
        tags = {}
        if next_index < len(ids):
            tags['depends_on'] = ids[next_index]
        result.append(_resource(resource_id, tags=tags))
    return result


def test_module_docstring_states_heuristic_and_no_provider_calls():
    doc = relationships.__doc__.lower()
    assert 'heuristic' in doc
    assert 'read-only' in doc
    assert 'provider' in doc
    assert 'authoritative' in doc


def test_metadata_key_constants_and_normalization():
    assert DEPENDS_KEYS == ('depends_on', 'dependency', 'dependencies', 'dependson')
    assert PARENT_KEYS == ('parent', 'parent_id', 'parentid')
    assert OWNER_REF_KEYS == ('owner_ref', 'ownerref', 'ownerreferences')
    assert _norm('Depends_On') == 'dependson'
    assert _norm('kubernetes.io/owner-ref') == 'kubernetesioownerref'
    assert _norm(' Parent.ID ') == 'parentid'


def test_values_splits_commas_and_semicolons_and_dedupes():
    assert _values(' db-1, cache-1 ; db-1 ;; ') == ['db-1', 'cache-1']
    assert _values('') == []
    assert _values(None) == []


def test_values_from_containers_and_reference_dicts():
    assert _values(['a', ' b ', 'a', '']) == ['a', 'b']
    assert _values(('x', None, 'y')) == ['x', 'y']
    assert _values({'y', 'x'}) == ['x', 'y']
    assert _values({'name': 'Payments API', 'id': 'web-1'}) == ['Payments API', 'web-1']
    assert _values({'kind': 'Deployment'}) == ['Deployment']
    assert _values([{'name': 'one'}, {'id': 'two'}, 'three']) == ['one', 'two', 'three']


def test_resolve_id_exact_name_and_normalized_name():
    by_id = {'web-1': 'web-1'}
    by_name = {'payments api': 'web-1', 'paymentsapi': 'web-1'}
    assert _resolve_id('web-1', by_id, by_name) == 'web-1'
    assert _resolve_id('Payments API', by_id, by_name) == 'web-1'
    assert _resolve_id('Payments-API', by_id, by_name) == 'web-1'
    assert _resolve_id('missing', by_id, by_name) is None
    assert _resolve_id('', by_id, by_name) is None


def test_build_graph_shape_flags_and_counts():
    graph = build_graph(TENANT)
    assert set(graph) == {
        'tenant', 'nodes', 'edges', 'unresolved', 'cycles',
        'node_count', 'edge_count', 'heuristic', 'read_only',
    }
    assert graph['tenant'] == TENANT
    assert graph['node_count'] == len(DEFAULT_RESOURCES)
    assert graph['edge_count'] == len(graph['edges'])
    assert graph['heuristic'] is True
    assert graph['read_only'] is True


def test_nodes_are_sorted_and_projected():
    nodes = build_graph(TENANT)['nodes']
    assert [node['id'] for node in nodes] == sorted(
        item['id'] for item in DEFAULT_RESOURCES
    )
    assert set(nodes[0]) == {'id', 'name', 'provider', 'type'}
    assert nodes[0]['provider'] == 'AWS'
    assert nodes[0]['type'] == 'Virtual machine'


def test_depends_on_inferred_from_tag():
    edges = _edges(build_graph(TENANT), 'web-1', 'db-1')
    assert edges == [{
        'source': 'web-1', 'target': 'db-1',
        'kind': 'depends_on', 'evidence': 'tag:depends_on',
    }]


def test_parent_inferred_by_case_insensitive_name():
    edges = _edges(build_graph(TENANT), 'web-1', 'app-1')
    assert edges == [{
        'source': 'web-1', 'target': 'app-1',
        'kind': 'parent', 'evidence': 'tag:parent',
    }]


def test_owner_ref_inferred_from_extra():
    assert _edges(build_graph(TENANT), 'app-1', 'ops-1') == [{
        'source': 'app-1', 'target': 'ops-1',
        'kind': 'owner_ref', 'evidence': 'extra:owner_ref',
    }]


def test_kubernetes_owner_ref_tag_is_recognized():
    assert _edges(build_graph(TENANT), 'cache-1', 'app-1') == [{
        'source': 'cache-1', 'target': 'app-1',
        'kind': 'owner_ref', 'evidence': 'tag:kubernetes.io/owner-ref',
    }]


def test_normalized_tag_and_extra_keys_are_recognized(monkeypatch):
    _patch_inventory(monkeypatch, [
        _resource('a', tags={'Depends_On': 'b', 'Parent-ID': 'c'}),
        _resource('b'),
        _resource('c', extra={'OwnerReferences': 'b'}),
    ])
    graph = build_graph(TENANT)
    assert _edges(graph, 'a', 'b')[0]['evidence'] == 'tag:Depends_On'
    assert _edges(graph, 'a', 'c')[0]['kind'] == 'parent'
    assert _edges(graph, 'c', 'b') == [{
        'source': 'c', 'target': 'b',
        'kind': 'owner_ref', 'evidence': 'extra:OwnerReferences',
    }]


def test_comma_and_dict_reference_values_produce_edges():
    graph = build_graph(TENANT)
    assert [(edge['target'], edge['kind']) for edge in graph['edges']
            if edge['source'] == 'worker-1'] == [
        ('app-1', 'depends_on'),
        ('cache-1', 'depends_on'),
        ('db-1', 'depends_on'),
    ]


def test_unresolved_references_are_sorted():
    assert build_graph(TENANT)['unresolved'] == [{
        'source': 'orphan-1',
        'reference': 'does-not-exist',
        'kind': 'depends_on',
    }]


def test_self_edges_are_skipped(monkeypatch):
    _patch_inventory(monkeypatch, [
        _resource('a', 'Alpha', tags={'depends_on': 'a, Alpha'}),
    ])
    graph = build_graph(TENANT)
    assert graph['edges'] == []
    assert graph['unresolved'] == []


def test_duplicate_edges_and_unresolved_references_deduped(monkeypatch):
    _patch_inventory(monkeypatch, [
        _resource('a', tags={
            'depends_on': 'b, b; b',
            'dependency': 'b',
            'parent': 'missing',
            'parent_id': 'missing',
        }),
        _resource('b'),
    ])
    graph = build_graph(TENANT)
    assert _edges(graph, 'a', 'b') == [{
        'source': 'a', 'target': 'b',
        'kind': 'depends_on', 'evidence': 'tag:depends_on',
    }]
    assert graph['unresolved'] == [{
        'source': 'a', 'reference': 'missing', 'kind': 'parent',
    }]


def test_edges_are_sorted_deterministically():
    graph = build_graph(TENANT)
    keys = [(edge['source'], edge['target'], edge['kind'], edge['evidence'])
            for edge in graph['edges']]
    assert keys == sorted(keys)


def test_acyclic_graph_has_no_cycles():
    assert build_graph(TENANT)['cycles'] == []
    assert cycles(TENANT) == []


def test_two_node_cycle_is_canonical(monkeypatch):
    _patch_inventory(monkeypatch, [
        _resource('b', tags={'depends_on': 'a'}),
        _resource('a', tags={'depends_on': 'b'}),
    ])
    assert cycles(TENANT) == [['a', 'b']]
    assert build_graph(TENANT)['cycles'] == [['a', 'b']]


def test_three_node_cycle_is_canonical_and_deduped(monkeypatch):
    _patch_inventory(monkeypatch, [
        _resource('c', tags={'depends_on': 'a'}),
        _resource('a', tags={'depends_on': 'a, b', 'dependency': 'b'}),
        _resource('b', tags={'parent': 'c', 'depends_on': 'b'}),
    ])
    # Self-edges and unresolved references do not add spurious cycles.
    assert cycles(TENANT) == [['a', 'b', 'c']]


def test_neighbors_include_both_directions():
    result = neighbors(TENANT, 'app-1')
    assert set(result) == {'tenant', 'resource', 'neighbors', 'read_only'}
    assert result['tenant'] == TENANT
    assert result['resource'] == 'app-1'
    assert result['read_only'] is True
    assert result['neighbors'] == [
        {'id': 'cache-1', 'name': 'Redis Cache', 'direction': 'in',
         'kind': 'owner_ref', 'evidence': 'tag:kubernetes.io/owner-ref'},
        {'id': 'ops-1', 'name': 'Ops Team', 'direction': 'out',
         'kind': 'owner_ref', 'evidence': 'extra:owner_ref'},
        {'id': 'web-1', 'name': 'Payments API', 'direction': 'in',
         'kind': 'parent', 'evidence': 'tag:parent'},
        {'id': 'worker-1', 'name': 'Worker', 'direction': 'in',
         'kind': 'depends_on', 'evidence': 'extra:Dependencies'},
    ]


def test_neighbors_resolves_names_and_rejects_unknown_ids():
    assert neighbors(TENANT, 'App One')['resource'] == 'app-1'
    with pytest.raises(RelationshipsError) as excinfo:
        neighbors(TENANT, 'nope')
    assert excinfo.value.status == 404


def test_paths_follow_a_chain_with_default_depth(monkeypatch):
    _patch_inventory(monkeypatch, _chain(['a', 'b', 'c', 'd']))
    assert paths(TENANT, 'a', 'd') == [['a', 'b', 'c', 'd']]


def test_paths_are_undirected(monkeypatch):
    _patch_inventory(monkeypatch, _chain(['a', 'b', 'c', 'd']))
    assert paths(TENANT, 'd', 'a') == [['d', 'c', 'b', 'a']]


def test_paths_respect_max_depth(monkeypatch):
    _patch_inventory(monkeypatch, _chain(['a', 'b', 'c', 'd']))
    assert paths(TENANT, 'a', 'd', max_depth=3) == [['a', 'b', 'c', 'd']]
    assert paths(TENANT, 'a', 'd', max_depth=2) == []
    assert paths(TENANT, 'a', 'a', max_depth=1) == [['a']]


def test_paths_return_empty_list_when_disconnected(monkeypatch):
    _patch_inventory(monkeypatch, _chain(['a', 'b']) + [_resource('z')])
    assert paths(TENANT, 'a', 'z') == []


def test_paths_invalid_max_depth_raises_400():
    for value in (0, -1, 33, 'x', None, True):
        with pytest.raises(RelationshipsError) as excinfo:
            paths(TENANT, 'web-1', 'db-1', max_depth=value)
        assert excinfo.value.status == 400


def test_paths_unknown_endpoints_raise_404():
    with pytest.raises(RelationshipsError) as excinfo:
        paths(TENANT, 'missing', 'db-1')
    assert excinfo.value.status == 404
    with pytest.raises(RelationshipsError) as excinfo:
        paths(TENANT, 'db-1', 'missing')
    assert excinfo.value.status == 404


def test_paths_are_sorted_deterministically(monkeypatch):
    _patch_inventory(monkeypatch, [
        _resource('a', tags={'depends_on': 'c, b'}),
        _resource('b', tags={'depends_on': 'd'}),
        _resource('c', tags={'depends_on': 'd'}),
        _resource('d'),
    ])
    assert paths(TENANT, 'a', 'd') == [['a', 'b', 'd'], ['a', 'c', 'd']]


def test_summary_reports_counts_and_flags():
    graph = build_graph(TENANT)
    result = summary(TENANT)
    assert result == {
        'node_count': graph['node_count'],
        'edge_count': graph['edge_count'],
        'unresolved_count': len(graph['unresolved']),
        'cycle_count': 0,
        'heuristic': True,
        'read_only': True,
    }


def test_explicit_resources_bypass_inventory(monkeypatch):
    def forbidden(tenant):
        raise AssertionError('inventory must not be read for explicit resources')

    monkeypatch.setattr(inventory, 'resource_dicts', forbidden)
    graph = build_graph(TENANT, [
        _resource('a', tags={'depends_on': 'b'}),
        _resource('b'),
    ])
    assert graph['node_count'] == 2
    assert _edges(graph, 'a', 'b')[0]['kind'] == 'depends_on'


def test_explicit_resources_accept_objects_with_to_dict_and_vars(monkeypatch):
    class Record:
        def __init__(self, **fields):
            self.__dict__.update(fields)

        def to_dict(self):
            return dict(self.__dict__)

    explicit = [
        SimpleNamespace(**_resource('a', tags={'parent': 'b'})),
        Record(**_resource('b')),
    ]
    graph = build_graph(TENANT, explicit)
    assert [node['id'] for node in graph['nodes']] == ['a', 'b']
    assert _edges(graph, 'a', 'b')[0]['evidence'] == 'tag:parent'


def test_resources_from_other_tenants_are_ignored(monkeypatch):
    _patch_inventory(monkeypatch, DEFAULT_RESOURCES + [
        _resource('foreign-1', 'Foreign', tenant='other',
                  tags={'depends_on': 'db-1'}),
    ])
    graph = build_graph(TENANT)
    assert 'foreign-1' not in [node['id'] for node in graph['nodes']]
    assert all(edge['source'] != 'foreign-1' for edge in graph['edges'])
    assert build_graph('other')['nodes'] == [
        {'id': 'foreign-1', 'name': 'Foreign', 'provider': 'AWS',
         'type': 'Virtual machine'},
    ]


def test_reset_is_a_noop():
    before = build_graph(TENANT)
    reset()
    reset()
    assert build_graph(TENANT) == before


def test_error_has_integer_status_default():
    error = RelationshipsError('bad input')
    assert str(error) == 'bad input'
    assert error.status == 400
    assert isinstance(error.status, int)
    assert RelationshipsError('missing', 404).status == 404
