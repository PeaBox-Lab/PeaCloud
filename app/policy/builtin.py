"""Built-in policy rules.

All rules are pure and offline: they inspect normalized resource dicts only and
propose actions without performing them.  They are registered automatically on
import; :func:`register_builtin_rules` can be called again (for example after a
test clears the registry).
"""

from __future__ import annotations

from typing import Any, Optional

from . import Rule, register_rule


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _as_number(value: Any) -> Optional[float]:
    """Return a float for numeric input, or None for missing/invalid values."""

    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _present(value: Any) -> bool:
    """Empty strings and None do not count as a useful value."""

    if value is None:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return True


# ---------------------------------------------------------------------------
# Rule predicates
# ---------------------------------------------------------------------------

def _untagged(resource: dict) -> bool:
    tags = _as_dict(resource.get('tags'))
    return any(not _present(tags.get(key)) for key in ('owner', 'environment'))


def _publicly_accessible(resource: dict) -> bool:
    extra = _as_dict(resource.get('extra'))
    tags = _as_dict(resource.get('tags'))
    public_tag = tags.get('public')
    return (
        extra.get('public') is True
        or (public_tag is not None and str(public_tag).lower() == 'true')
        or str(extra.get('visibility', '')).lower() == 'public'
    )


def _idle(resource: dict) -> bool:
    metrics = _as_dict(_as_dict(resource.get('extra')).get('metrics'))
    cpu = _as_number(metrics.get('cpu_avg_pct'))
    requests = _as_number(metrics.get('requests_24h'))
    return (cpu is not None and cpu < 5) or (requests is not None and requests == 0)


def _stale(resource: dict) -> bool:
    last_used = _as_number(_as_dict(resource.get('extra')).get('last_used_days'))
    return last_used is not None and last_used > 90


def _unowned(resource: dict) -> bool:
    tags = _as_dict(resource.get('tags'))
    extra = _as_dict(resource.get('extra'))
    return not _present(tags.get('owner')) or not _present(extra.get('owner'))


_KNOWN_STATES = frozenset({'running', 'stopped', 'available'})


def _unknown_state(resource: dict) -> bool:
    state = resource.get('state')
    if not isinstance(state, str):
        return True
    return state.strip().lower() not in _KNOWN_STATES


# ---------------------------------------------------------------------------
# Proposed remediations (never executed by this package)
# ---------------------------------------------------------------------------

def _no_remediation(resource: dict) -> None:
    return None


def _tag_resource(resource: dict) -> dict:
    return {
        'action': 'tag_resource',
        'tags': {'owner': 'unassigned', 'environment': 'unknown'},
        'requires_approval': True,
    }


def _restrict_access(resource: dict) -> dict:
    return {'action': 'restrict_access', 'requires_approval': True}


def _stop_resource(resource: dict) -> dict:
    return {'action': 'stop_resource', 'requires_approval': True}


def _review_or_delete(resource: dict) -> dict:
    return {'action': 'review_or_delete', 'requires_approval': True}


def _assign_owner(resource: dict) -> dict:
    return {'action': 'assign_owner', 'requires_approval': True}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

BUILTIN_RULES = (
    Rule(
        name='untagged',
        description='Flag resources missing the required owner or environment tag.',
        severity='medium',
        evaluate=_untagged,
        remediation=_tag_resource,
    ),
    Rule(
        name='publicly_accessible',
        description='Flag resources marked public in extra data or tags.',
        severity='critical',
        evaluate=_publicly_accessible,
        remediation=_restrict_access,
    ),
    Rule(
        name='idle',
        description='Flag resources with CPU below 5% or no requests in 24 hours.',
        severity='low',
        evaluate=_idle,
        remediation=_stop_resource,
    ),
    Rule(
        name='stale',
        description='Flag resources unused for more than 90 days.',
        severity='low',
        evaluate=_stale,
        remediation=_review_or_delete,
    ),
    Rule(
        name='unowned',
        description='Flag resources without an assigned owner in tags or extra data.',
        severity='high',
        evaluate=_unowned,
        remediation=_assign_owner,
    ),
    Rule(
        name='unknown_state',
        description='Flag resources whose state is not running, stopped or available.',
        severity='info',
        evaluate=_unknown_state,
        remediation=_no_remediation,
    ),
)


def register_builtin_rules() -> None:
    """Register (or refresh) every built-in rule in the global registry."""

    for rule in BUILTIN_RULES:
        register_rule(rule)


register_builtin_rules()
