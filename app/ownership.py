"""Read-only ownership maps, cost correlation and saved inventory views.

Ownership is derived from resource tags (never mutated in place) and every
public read operation returns JSON-ready copies.  Saved views are small,
tenant-scoped filters over the aggregated inventory; running a view only reads
resources and cannot change inventory or billing state.
"""

from __future__ import annotations

import copy
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from app import cost, inventory

OWNER_KEYS = ('owner', 'team', 'cost_center', 'environment')
UNASSIGNED = 'unassigned'

VIEW_FILTER_KEYS = frozenset({
    'provider', 'type', 'region', 'state', 'owner', 'source',
})
_RESOURCE_FIELDS = ('id', 'name', 'provider', 'type', 'region', 'state')

# Preference order: a non-zero actual cost wins, otherwise an estimate is
# used.  The last two aliases let real CostRecord objects (which expose
# billed/effective costs) participate without changing the primary contract.
_AMOUNT_GROUPS = (
    ('actual', 'actual_usd'),
    ('estimated', 'estimated_usd'),
    ('effective_cost',),
    ('billed_cost',),
)


class OwnershipError(Exception):
    """An ownership query or saved view was invalid."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _fold(name: Any) -> str:
    """Fold tag keys so ``CostCenter`` and ``cost_center`` compare equally."""
    return re.sub(r'[^a-z0-9]', '', str(name).lower())


def _text(value: Any, default: str = '') -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OwnershipError(f'{label} must be a non-empty string')
    return value.strip()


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


def _tag_value(resource: Any, names: tuple[str, ...]) -> str:
    """First non-empty tag for ``names``, matched case-insensitively."""
    tags = _as_dict(resource).get('tags')
    if not isinstance(tags, dict):
        return ''
    folded: dict[str, Any] = {}
    for key, value in tags.items():  # first spelling wins for duplicate folds
        folded.setdefault(_fold(key), value)
    for name in names:
        value = folded.get(_fold(name))
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ''


def _owner_of(resource: dict) -> str:
    """Return the owner tag of ``resource``, or ``'unassigned'``."""
    return _tag_value(resource, OWNER_KEYS) or UNASSIGNED


def _number(value: Any) -> Optional[float]:
    """Parse a finite number from a numeric value or a simple currency string."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().replace(',', '').replace('$', '')
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float('inf') else None


def _amount(row: dict) -> float:
    """Pick a usable actual cost, falling back to estimates when it is zero."""
    folded = {_fold(key): value for key, value in row.items()}
    for names in _AMOUNT_GROUPS:
        for name in names:
            number = _number(row.get(name, folded.get(_fold(name))))
            if number:
                return number
    return 0.0


# ---------------------------------------------------------------------------
# Ownership maps
# ---------------------------------------------------------------------------

def ownership_map(tenant: str, resources: Optional[list] = None) -> dict:
    """Group inventory resources by their derived owner (read-only)."""
    source = inventory.resource_dicts(tenant) if resources is None else (resources or [])
    groups: dict[str, dict] = {}
    for item in source:
        data = _as_dict(item)
        owner = _owner_of(data)
        group = groups.setdefault(owner, {'resources': [], 'providers': set(), 'environments': set()})
        group['resources'].append({key: _text(data.get(key)) for key in _RESOURCE_FIELDS})
        provider = _text(data.get('provider'))
        if provider:
            group['providers'].add(provider)
        environment = _tag_value(data, ('environment',))
        if environment:
            group['environments'].add(environment)

    owners = {
        owner: {
            'resources': groups[owner]['resources'],
            'count': len(groups[owner]['resources']),
            'providers': sorted(groups[owner]['providers']),
            'environments': sorted(groups[owner]['environments']),
        }
        for owner in sorted(groups)
    }
    total = sum(entry['count'] for entry in owners.values())
    return {
        'tenant': tenant,
        'owners': owners,
        'summary': {
            'total_resources': total,
            'assigned': total - owners.get(UNASSIGNED, {}).get('count', 0),
            'unassigned': owners.get(UNASSIGNED, {}).get('count', 0),
            'owner_count': len(owners),
        },
        'read_only': True,
    }


def cost_by_owner(tenant: str) -> dict:
    """Correlate stored tenant costs with inventory owners (read-only)."""
    owner_by_id: dict[str, str] = {}
    for owner, entry in ownership_map(tenant)['owners'].items():
        for resource in entry['resources']:
            owner_by_id[resource['id']] = owner

    totals: dict[str, dict] = {}
    counted: dict[str, set] = {}
    unallocated = 0.0
    for row in cost.costs_for(tenant) or []:
        data = _as_dict(row)
        folded = {_fold(key): value for key, value in data.items()}
        resource_id = _text(
            data.get('resource_id', folded.get('resourceid'))
            or data.get('id')
            or data.get('resource_name', folded.get('resourcename'))
        )
        amount = _amount(data)
        owner = owner_by_id.get(resource_id)
        if owner is None:
            unallocated += amount
            continue
        entry = totals.setdefault(owner, {'monthly_usd': 0.0, 'resources': 0})
        entry['monthly_usd'] += amount
        seen = counted.setdefault(owner, set())
        if resource_id not in seen:
            seen.add(resource_id)
            entry['resources'] += 1

    return {
        'tenant': tenant,
        'owners': {
            owner: {
                'monthly_usd': round(entry['monthly_usd'], 2),
                'resources': entry['resources'],
            }
            for owner, entry in sorted(totals.items())
        },
        'unallocated_usd': round(unallocated, 2),
        'read_only': True,
    }


# ---------------------------------------------------------------------------
# Saved read-only views
# ---------------------------------------------------------------------------

@dataclass
class View:
    """A named, tenant-scoped filter over the inventory."""

    name: str
    tenant: str
    filters: dict
    description: str = ''
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy detached from this instance."""
        return {
            'name': self.name,
            'tenant': self.tenant,
            'filters': copy.deepcopy(self.filters),
            'description': self.description,
            'created_at': self.created_at,
        }


# {tenant: {view name: View}}
view_store: dict[str, dict[str, View]] = {}


def save_view(tenant: str, name: str, filters: dict, description: str = '') -> dict:
    """Store (or replace) a named view after validating every filter."""
    tenant = _require_text(tenant, 'tenant')
    name = _require_text(name, 'name')
    if not isinstance(filters, dict):
        raise OwnershipError('filters must be a dict')

    clean: dict[str, str] = {}
    for key, value in filters.items():
        field_name = _require_text(key, 'filter key')
        if field_name not in VIEW_FILTER_KEYS:
            raise OwnershipError(f'unknown filter: {field_name}')
        clean[field_name] = _require_text(value, f'filter {field_name}')

    view = View(name=name, tenant=tenant, filters=clean, description=_text(description))
    view_store.setdefault(tenant, {})[name] = view
    return view.to_dict()


def list_views(tenant: str) -> list[dict]:
    """Return saved views for ``tenant``, ordered by name."""
    views = view_store.get(_text(tenant), {})
    return [views[name].to_dict() for name in sorted(views)]


def get_view(tenant: str, name: str) -> Optional[View]:
    """Look up one saved view, or ``None`` when it does not exist."""
    return view_store.get(_text(tenant), {}).get(_text(name))


def delete_view(tenant: str, name: str) -> bool:
    """Remove one saved view; return whether it existed."""
    tenant_key, name_key = _text(tenant), _text(name)
    views = view_store.get(tenant_key, {})
    if name_key not in views:
        return False
    del views[name_key]
    if not views:
        view_store.pop(tenant_key, None)
    return True


def reset() -> None:
    """Drop every saved view (used by tests and process restarts)."""
    view_store.clear()


def _matches(resource: dict, filters: dict) -> bool:
    for key, wanted in filters.items():
        if key == 'owner':
            actual = _owner_of(resource)
        else:
            actual = _text(resource.get(key))
        if actual.lower() != wanted.lower():
            return False
    return True


def run_view(tenant: str, name: str) -> dict:
    """Run a saved view: filter inventory resources without changing them."""
    view = get_view(tenant, name)
    if view is None:
        raise OwnershipError(f'unknown view: {_text(name)}')

    filtered = [
        data for data in (_as_dict(item) for item in inventory.resource_dicts(tenant))
        if _matches(data, view.filters)
    ]
    return {
        'tenant': tenant,
        'view': view.to_dict(),
        'resources': filtered,
        'count': len(filtered),
        'read_only': True,
    }
