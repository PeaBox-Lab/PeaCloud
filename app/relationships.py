"""Heuristic, tenant-scoped resource relationships derived on demand.

Relationships are inferred from the ``tags`` and ``extra`` metadata of the
current inventory: ``depends_on``/``dependency`` markers, ``parent`` markers
and owner references (including ``kubernetes.io/owner-ref`` and Kubernetes
``ownerReferences``).  Inference is *heuristic*: the result is a navigation
hint based on whatever metadata happens to be present, not an authoritative
topology or a claim about real infrastructure dependencies.

This module is stateless and read-only: every view is rebuilt from the current
inventory, nothing is persisted, and no provider call or network I/O is made.
"""

from __future__ import annotations

import re
from collections import deque
from typing import Any, Optional

from app import inventory

DEPENDS_KEYS = ('depends_on', 'dependency', 'dependencies', 'dependson')
PARENT_KEYS = ('parent', 'parent_id', 'parentid')
OWNER_REF_KEYS = ('owner_ref', 'ownerref', 'ownerreferences')

#: Kubernetes-style tag spelling; normalization alone cannot fold this into
#: ``owner_ref`` because of the ``kubernetes.io/`` prefix.
OWNER_REF_TAG_KEY = 'kubernetes.io/owner-ref'

_REFERENCE_KEYS = ('name', 'id', 'kind')


class RelationshipsError(Exception):
    """A relationship query was invalid or named an unknown resource."""

    def __init__(self, message: str = '', status: int = 400):
        super().__init__(message)
        try:
            self.status = int(status)
        except (TypeError, ValueError):
            self.status = 400


def _norm(value: Any) -> str:
    """Fold a metadata key the same way ``app.ownership`` folds tag keys."""
    return re.sub(r'[^a-z0-9]', '', str(value).lower())


_DEPENDS_NORM = frozenset(_norm(key) for key in DEPENDS_KEYS)
_PARENT_NORM = frozenset(_norm(key) for key in PARENT_KEYS)
_OWNER_NORM = frozenset(_norm(key) for key in OWNER_REF_KEYS)


def _text(value: Any) -> str:
    if value is None:
        return ''
    return str(value).strip()


def _as_dict(value: Any) -> dict:
    """Best-effort conversion of a dict, dataclass or object to a dict."""
    if isinstance(value, dict):
        return dict(value)
    to_dict = getattr(value, 'to_dict', None)
    if callable(to_dict):
        try:
            converted = to_dict()
        except Exception:
            return {}
        if isinstance(converted, dict):
            return dict(converted)
    try:
        return dict(vars(value))
    except (TypeError, ValueError):
        return {}


def _values(value: Any) -> list[str]:
    """Extract reference strings from a scalar, container or reference dict.

    Strings may hold several comma/semicolon separated references.  Dicts
    contribute their ``name``, ``id`` and ``kind`` values (in that order).
    Empty values are dropped and duplicates removed without losing order.
    """

    result: list[str] = []

    def add(item: Any) -> None:
        text = _text(item)
        if text and text not in result:
            result.append(text)

    if value is None:
        return result
    if isinstance(value, str):
        for part in re.split(r'[,;]', value):
            add(part)
    elif isinstance(value, dict):
        for key in _REFERENCE_KEYS:
            if key not in value:
                continue
            item = value[key]
            if isinstance(item, (dict, list, tuple, set, frozenset)):
                for nested in _values(item):
                    add(nested)
            else:
                add(item)
    elif isinstance(value, (set, frozenset)):
        for item in sorted(value, key=lambda entry: (type(entry).__name__, str(entry))):
            for nested in _values(item):
                add(nested)
    elif isinstance(value, (list, tuple)):
        for item in value:
            for nested in _values(item):
                add(nested)
    else:
        add(value)
    return result


def _resolve_id(
    ref: Any, by_id: dict[str, str], by_name: dict[str, str]
) -> Optional[str]:
    """Resolve a reference by exact id, then name (case/normalization folded)."""

    text = _text(ref)
    if not text:
        return None
    if text in by_id:
        return by_id[text]
    for candidate in (text.lower(), _norm(text)):
        if candidate in by_name:
            return by_name[candidate]
    return None


def _classify_key(raw_key: Any, *, tag: bool = False) -> Optional[tuple[str, str]]:
    """Return ``(kind, key)`` for a recognized metadata key, else ``None``."""

    key = _text(raw_key)
    if not key:
        return None
    if tag and key.lower() == OWNER_REF_TAG_KEY:
        return 'owner_ref', key
    folded = _norm(key)
    if folded in _DEPENDS_NORM:
        return 'depends_on', key
    if folded in _PARENT_NORM:
        return 'parent', key
    if folded in _OWNER_NORM:
        return 'owner_ref', key
    return None


def _load_resources(tenant: str, resources: Optional[list]) -> list[dict]:
    """Read resources on demand, ignoring explicit records from other tenants."""

    source = inventory.resource_dicts(tenant) if resources is None else (resources or [])
    tenant_key = _text(tenant)
    loaded: list[dict] = []
    for raw in source:
        data = _as_dict(raw)
        if not data:
            continue
        if 'tenant' in data and _text(data.get('tenant')) != tenant_key:
            continue
        if not _text(data.get('id')):
            continue
        loaded.append(data)
    return loaded


def _graph(tenant: str, resources: Optional[list] = None) -> dict:
    """Build the internal indexes, edges and unresolved references."""

    items = _load_resources(tenant, resources)

    nodes_by_id: dict[str, dict] = {}
    for data in items:
        resource_id = _text(data.get('id'))
        nodes_by_id.setdefault(resource_id, {
            'id': resource_id,
            'name': _text(data.get('name')),
            'provider': _text(data.get('provider')),
            'type': _text(data.get('type')),
        })
    nodes = [nodes_by_id[key] for key in sorted(nodes_by_id)]

    # Exact ids, case-insensitive names and normalized names are separate
    # lookup spaces; case-insensitive matches take precedence.
    by_id = {node['id']: node['id'] for node in nodes}
    by_name: dict[str, str] = {}
    for node in nodes:
        if node['name']:
            by_name.setdefault(node['name'].lower(), node['id'])
    for node in nodes:
        if node['name']:
            by_name.setdefault(_norm(node['name']), node['id'])

    edges: list[dict] = []
    unresolved: list[dict] = []
    seen_edges: set[tuple[str, str, str]] = set()
    seen_unresolved: set[tuple[str, str, str]] = set()

    for data in sorted(items, key=lambda entry: _text(entry.get('id'))):
        source_id = _text(data.get('id'))
        for container, prefix in (('tags', 'tag'), ('extra', 'extra')):
            metadata = data.get(container)
            if not isinstance(metadata, dict):
                continue
            for raw_key, raw_value in metadata.items():
                classified = _classify_key(raw_key, tag=(prefix == 'tag'))
                if classified is None:
                    continue
                kind, shown_key = classified
                evidence = f'{prefix}:{shown_key}'
                for reference in _values(raw_value):
                    target = _resolve_id(reference, by_id, by_name)
                    if target is None:
                        record = (source_id, reference, kind)
                        if record not in seen_unresolved:
                            seen_unresolved.add(record)
                            unresolved.append({
                                'source': source_id,
                                'reference': reference,
                                'kind': kind,
                            })
                        continue
                    if target == source_id:  # self-edges carry no information
                        continue
                    record = (source_id, target, kind)
                    if record in seen_edges:
                        continue
                    seen_edges.add(record)
                    edges.append({
                        'source': source_id,
                        'target': target,
                        'kind': kind,
                        'evidence': evidence,
                    })

    edges.sort(key=lambda edge: (
        edge['source'], edge['target'], edge['kind'], edge['evidence'],
    ))
    unresolved.sort(key=lambda item: (
        item['source'], item['reference'], item['kind'],
    ))
    return {
        'nodes': nodes,
        'edges': edges,
        'unresolved': unresolved,
        'by_id': by_id,
        'by_name': by_name,
    }


def _canonical_cycle(cycle: list[str]) -> tuple[str, ...]:
    """Rotate a directed cycle so its smallest id comes first."""

    start = min(range(len(cycle)), key=lambda index: (cycle[index], index))
    return tuple(cycle[start:] + cycle[:start])


def _find_cycles(edges: list[dict]) -> list[list[str]]:
    """Find deterministic, deduplicated directed cycles in ``edges``."""

    adjacency: dict[str, list[str]] = {}
    for edge in edges:
        adjacency.setdefault(edge['source'], [])
        adjacency.setdefault(edge['target'], [])
    for edge in edges:
        if edge['target'] not in adjacency[edge['source']]:
            adjacency[edge['source']].append(edge['target'])
    for neighbors in adjacency.values():
        neighbors.sort()

    found: set[tuple[str, ...]] = set()
    for start in sorted(adjacency):
        path = [start]
        positions = {start: 0}
        stack: list[tuple[str, Any]] = [(start, iter(adjacency[start]))]
        while stack:
            node, pending = stack[-1]
            nxt = next(pending, None)
            if nxt is None:
                stack.pop()
                positions.pop(node, None)
                path.pop()
                continue
            if nxt in positions:
                found.add(_canonical_cycle(path[positions[nxt]:]))
            elif len(path) < len(adjacency):
                positions[nxt] = len(path)
                path.append(nxt)
                stack.append((nxt, iter(adjacency[nxt])))
    return [list(cycle) for cycle in sorted(found)]


def _adjacency(graph: dict) -> dict[str, list[str]]:
    """Undirected adjacency used for bounded path searches."""

    adjacency = {node['id']: set() for node in graph['nodes']}
    for edge in graph['edges']:
        adjacency.setdefault(edge['source'], set()).add(edge['target'])
        adjacency.setdefault(edge['target'], set()).add(edge['source'])
    return {node: sorted(peers) for node, peers in adjacency.items()}


def build_graph(tenant: str, resources: Optional[list] = None) -> dict:
    """Return the full derived graph for ``tenant`` (always a fresh copy)."""

    graph = _graph(tenant, resources)
    return {
        'tenant': _text(tenant),
        'nodes': graph['nodes'],
        'edges': graph['edges'],
        'unresolved': graph['unresolved'],
        'cycles': _find_cycles(graph['edges']),
        'node_count': len(graph['nodes']),
        'edge_count': len(graph['edges']),
        'heuristic': True,
        'read_only': True,
    }


def neighbors(tenant: str, resource_id: str, resources: Optional[list] = None) -> dict:
    """Return one resource's incoming and outgoing heuristic neighbors."""

    graph = _graph(tenant, resources)
    resolved = _resolve_id(resource_id, graph['by_id'], graph['by_name'])
    if resolved is None:
        raise RelationshipsError(f'unknown resource: {_text(resource_id)}', 404)

    names = {node['id']: node['name'] for node in graph['nodes']}
    found: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    for edge in graph['edges']:
        if edge['source'] == resolved and edge['target'] != resolved:
            other, direction = edge['target'], 'out'
        elif edge['target'] == resolved and edge['source'] != resolved:
            other, direction = edge['source'], 'in'
        else:
            continue
        record = (other, direction, edge['kind'], edge['evidence'])
        if record in seen:
            continue
        seen.add(record)
        found.append({
            'id': other,
            'name': names.get(other, ''),
            'direction': direction,
            'kind': edge['kind'],
            'evidence': edge['evidence'],
        })
    found.sort(key=lambda item: (
        item['id'], item['direction'], item['kind'], item['evidence'],
    ))
    return {
        'tenant': _text(tenant),
        'resource': resolved,
        'neighbors': found,
        'read_only': True,
    }


def paths(
    tenant: str,
    source: str,
    target: str,
    max_depth: int = 8,
    resources: Optional[list] = None,
) -> list[list[str]]:
    """Find simple paths between ids, traversing edges in either direction."""

    if isinstance(max_depth, bool):
        raise RelationshipsError('max_depth must be an integer from 1 to 32')
    try:
        depth_limit = int(max_depth)
    except (TypeError, ValueError):
        raise RelationshipsError('max_depth must be an integer from 1 to 32')
    if not 1 <= depth_limit <= 32:
        raise RelationshipsError('max_depth must be an integer from 1 to 32')

    graph = _graph(tenant, resources)
    start = _resolve_id(source, graph['by_id'], graph['by_name'])
    end = _resolve_id(target, graph['by_id'], graph['by_name'])
    if start is None:
        raise RelationshipsError(f'unknown resource: {_text(source)}', 404)
    if end is None:
        raise RelationshipsError(f'unknown resource: {_text(target)}', 404)
    if start == end:
        return [[start]]

    adjacency = _adjacency(graph)
    queue = deque([(start, [start])])
    found: set[tuple[str, ...]] = set()
    while queue:
        node, path = queue.popleft()
        if len(path) - 1 >= depth_limit:
            continue
        for peer in adjacency.get(node, []):
            if peer in path:
                continue
            extended = path + [peer]
            if peer == end:
                found.add(tuple(extended))
            else:
                queue.append((peer, extended))
    return [list(path) for path in sorted(found, key=lambda item: (len(item), item))]


def cycles(tenant: str, resources: Optional[list] = None) -> list[list[str]]:
    """Return canonicalized directed cycles found in the derived graph."""

    return _find_cycles(_graph(tenant, resources)['edges'])


def summary(tenant: str, resources: Optional[list] = None) -> dict:
    """Return concise counts for the derived graph."""

    graph = _graph(tenant, resources)
    return {
        'node_count': len(graph['nodes']),
        'edge_count': len(graph['edges']),
        'unresolved_count': len(graph['unresolved']),
        'cycle_count': len(_find_cycles(graph['edges'])),
        'heuristic': True,
        'read_only': True,
    }


def reset() -> None:
    """No-op: this module keeps no state between calls."""
