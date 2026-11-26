"""Built-in handlers.

Every handler here is pure and offline: no network access, no cloud SDK calls
and no filesystem reads.  They are registered automatically on import, and
:func:`register_builtin_handlers` can be called again (for example after a
test clears the registry).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import uuid as uuid_lib
from typing import Any, Optional

from . import Handler, register_handlers


# ---------------------------------------------------------------------------
# Legacy handlers (job kinds used by the original worker)
# ---------------------------------------------------------------------------

def _discovery(payload: dict) -> dict:
    return {'message': 'Discovery complete'}


def _inventory_refresh(payload: dict) -> dict:
    return {'message': 'Inventory refreshed'}


def _diagnostic(payload: dict) -> dict:
    return {'message': 'Diagnostics complete'}


def _test_fail(payload: dict) -> dict:
    raise RuntimeError('Synthetic failure')


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _require_string(payload: dict, key: str, default: Optional[str] = None) -> str:
    if key not in payload:
        if default is None:
            raise ValueError(f'{key!r} is required')
        return default
    value = payload[key]
    if not isinstance(value, str):
        raise TypeError(f'{key!r} must be a string')
    return value


def _require_resources(payload: dict) -> list[dict]:
    resources = payload.get('resources')
    if not isinstance(resources, list):
        raise TypeError("'resources' must be a list of dicts")
    for index, resource in enumerate(resources):
        if not isinstance(resource, dict):
            raise TypeError(f'resources[{index}] must be a dict')
    return resources


def _resource_id(resource: dict, index: int) -> Any:
    value = resource.get('id', resource.get('name'))
    return value if value is not None else f'resource-{index}'


# ---------------------------------------------------------------------------
# Offline developer-surface handlers
# ---------------------------------------------------------------------------

_JSON_ROOT_TYPES = (
    (dict, 'object'),
    (list, 'array'),
    (str, 'string'),
    (bool, 'boolean'),
    (int, 'number'),
    (float, 'number'),
    (type(None), 'null'),
)


def _json_validate(payload: dict) -> dict:
    text = _require_string(payload, 'text')
    try:
        root = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        return {'valid': False, 'error': str(exc), 'root_type': 'invalid'}
    root_type = 'unknown'
    for kind, name in _JSON_ROOT_TYPES:
        if isinstance(root, kind):
            root_type = name
            break
    return {'valid': True, 'error': None, 'root_type': root_type}


_MISSING = '<missing>'


def _json_diff(left: Any, right: Any, path: str = '$') -> list[dict]:
    changes: list[dict] = []
    if isinstance(left, dict) and isinstance(right, dict):
        keys = list(left) + [key for key in right if key not in left]
        for key in keys:
            child_path = f'{path}.{key}'
            if key not in left:
                changes.append({'path': child_path, 'left': _MISSING, 'right': right[key]})
            elif key not in right:
                changes.append({'path': child_path, 'left': left[key], 'right': _MISSING})
            else:
                changes.extend(_json_diff(left[key], right[key], child_path))
    elif isinstance(left, list) and isinstance(right, list):
        for index in range(max(len(left), len(right))):
            child_path = f'{path}[{index}]'
            if index >= len(left):
                changes.append({'path': child_path, 'left': _MISSING, 'right': right[index]})
            elif index >= len(right):
                changes.append({'path': child_path, 'left': left[index], 'right': _MISSING})
            else:
                changes.extend(_json_diff(left[index], right[index], child_path))
    elif type(left) is not type(right) or left != right:
        changes.append({'path': path, 'left': left, 'right': right})
    return changes


def _json_diff_handler(payload: dict) -> dict:
    if 'left' not in payload or 'right' not in payload:
        raise ValueError("'left' and 'right' are required")
    changes = _json_diff(payload['left'], payload['right'])
    return {'equal': not changes, 'changes': changes}


def _jwt_decode(payload: dict) -> dict:
    """Decode the first two JWT segments; the signature is never inspected."""

    token = _require_string(payload, 'token').strip()
    segments = token.split('.')
    if len(segments) < 2 or not segments[0] or not segments[1]:
        raise ValueError('Invalid JWT: expected header and payload segments')
    decoded = []
    for segment in segments[:2]:
        padded = segment + '=' * (-len(segment) % 4)
        try:
            raw = base64.urlsafe_b64decode(padded.encode('ascii'))
            value = json.loads(raw.decode('utf-8'))
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            # Never include the token itself in an error message or a log.
            raise ValueError('Invalid JWT segment') from exc
        if not isinstance(value, dict):
            raise ValueError('Invalid JWT segment: expected a JSON object')
        decoded.append(value)
    return {'header': decoded[0], 'payload': decoded[1]}


_ALLOWED_HASHES = frozenset({'sha256', 'sha512', 'md5', 'sha1'})


def _hash_handler(payload: dict) -> dict:
    text = _require_string(payload, 'text')
    algorithm = _require_string(payload, 'algorithm', default='sha256').lower()
    if algorithm not in _ALLOWED_HASHES:
        raise ValueError(f'Unsupported hash algorithm: {algorithm!r}')
    digest = hashlib.new(algorithm, text.encode('utf-8')).hexdigest()
    return {'algorithm': algorithm, 'hexdigest': digest}


def _uuid_handler(payload: dict) -> dict:
    count = payload.get('count', 1)
    if isinstance(count, bool) or not isinstance(count, int):
        raise TypeError("'count' must be an integer")
    count = max(1, min(100, count))
    return {'ids': [str(uuid_lib.uuid4()) for _ in range(count)]}


_CRON_FIELDS = ('minute', 'hour', 'day_of_month', 'month', 'day_of_week')
_CRON_RANGES = {
    'minute': (0, 59),
    'hour': (0, 23),
    'day_of_month': (1, 31),
    'month': (1, 12),
    'day_of_week': (0, 7),
}
_MONTH_NAMES = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}
_WEEKDAY_NAMES = {
    'sun': 0, 'mon': 1, 'tue': 2, 'wed': 3, 'thu': 4, 'fri': 5, 'sat': 6,
}


def _cron_number(token: str, names: Optional[dict[str, int]]) -> int:
    if names and token.lower() in names:
        return names[token.lower()]
    if token.isdigit():
        return int(token)
    raise ValueError(f'invalid value {token!r}')


def _cron_field_error(field: str, low: int, high: int,
                      names: Optional[dict[str, int]]) -> Optional[str]:
    if not field:
        return 'field is empty'
    for part in field.split(','):
        if not part:
            return 'empty list item'
        pieces = part.split('/')
        if len(pieces) > 2:
            return f'invalid step in {part!r}'
        if len(pieces) == 2 and (not pieces[1].isdigit() or int(pieces[1]) < 1):
            return 'step must be a positive integer'
        base = pieces[0]
        try:
            if base == '*':
                start, end = low, high
            elif '-' in base:
                first, last = base.split('-', 1)
                start = _cron_number(first, names)
                end = _cron_number(last, names)
                if start > end:
                    return 'reversed range'
            else:
                start = end = _cron_number(base, names)
        except ValueError as exc:
            return str(exc)
        if not (low <= start <= high and low <= end <= high):
            return f'value out of range {low}-{high}'
    return None


def _cron_description(fields: dict[str, str]) -> str:
    minute, hour, dom, month, dow = (fields[name] for name in _CRON_FIELDS)
    if minute.isdigit() and hour.isdigit():
        description = f'At {int(hour):02d}:{int(minute):02d}'
    elif minute == '*' and hour == '*':
        description = 'Every minute'
    elif minute.startswith('*/') and hour == '*':
        description = f'Every {minute[2:]} minutes'
    elif hour.startswith('*/') and minute == '*':
        description = f'Every {hour[2:]} hours'
    else:
        description = 'Cron ' + ' '.join(fields[name] for name in _CRON_FIELDS)
    qualifiers = []
    if dom != '*':
        qualifiers.append(f'day of month {dom}')
    if month != '*':
        qualifiers.append(f'month {month}')
    if dow != '*':
        qualifiers.append(f'day of week {dow}')
    if qualifiers:
        description += ' on ' + ', '.join(qualifiers)
    return description


def _cron_parse(payload: dict) -> dict:
    expression = _require_string(payload, 'expression').strip()
    parts = expression.split()
    if len(parts) != 5:
        return {
            'expression': expression,
            'fields': {},
            'description': 'Invalid cron expression: expected 5 fields',
            'valid': False,
        }
    fields = dict(zip(_CRON_FIELDS, parts))
    for name, value in fields.items():
        low, high = _CRON_RANGES[name]
        names = None
        if name == 'month':
            names = _MONTH_NAMES
        elif name == 'day_of_week':
            names = _WEEKDAY_NAMES
        error = _cron_field_error(value, low, high, names)
        if error:
            return {
                'expression': expression,
                'fields': fields,
                'description': f'Invalid cron expression: {name} {error}',
                'valid': False,
            }
    return {
        'expression': expression,
        'fields': fields,
        'description': _cron_description(fields),
        'valid': True,
    }


def _tag_audit(payload: dict) -> dict:
    resources = _require_resources(payload)
    required_tags = payload.get('required_tags', [])
    if not isinstance(required_tags, list) or not all(
        isinstance(tag, str) for tag in required_tags
    ):
        raise TypeError("'required_tags' must be a list of strings")
    findings = []
    for index, resource in enumerate(resources):
        tags = resource.get('tags') or {}
        if not isinstance(tags, dict):
            tags = {}
        missing = [
            tag for tag in required_tags
            if tag not in tags or tags[tag] in (None, '')
        ]
        if missing:
            findings.append({'id': _resource_id(resource, index), 'missing': missing})
    return {
        'total': len(resources),
        'compliant': len(resources) - len(findings),
        'findings': findings,
    }


_REDACTIONS = (
    re.compile(r'\b(?:Bearer|bearer)\s+[A-Za-z0-9\-._~+/]+=*'),
    re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b'),
    re.compile(r'\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b'),
    re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b'),
)


def _log_redact(payload: dict) -> dict:
    text = _require_string(payload, 'text')
    extra_patterns = payload.get('extra_patterns', [])
    if not isinstance(extra_patterns, list) or not all(
        isinstance(pattern, str) for pattern in extra_patterns
    ):
        raise TypeError("'extra_patterns' must be a list of regex strings")
    compiled = []
    for pattern in extra_patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error as exc:
            raise ValueError(f'Invalid extra pattern {pattern!r}: {exc}') from exc

    redacted = text
    matches = 0
    for pattern in _REDACTIONS + tuple(compiled):
        redacted, count = pattern.subn('[REDACTED]', redacted)
        matches += count
    return {'redacted': redacted, 'matches': matches}


# Static USD/month rate card.  These are illustrative numbers for local
# tooling only and are explicitly labelled as such in every result.
RATE_CARD = {
    'virtual machine': 100.0,
    'vm': 100.0,
    'database': 80.0,
    'db': 80.0,
    'storage': 10.0,
}


def _cost_estimate(payload: dict) -> dict:
    resources = _require_resources(payload)
    items = []
    total = 0.0
    for index, resource in enumerate(resources):
        resource_type = str(resource.get('type', '')).strip()
        key = resource_type.lower()
        rate = RATE_CARD.get(key)
        note = 'static rate card' if rate is not None else 'unrated type; counted as 0'
        monthly = float(rate or 0.0)
        total += monthly
        items.append({
            'id': _resource_id(resource, index),
            'type': resource_type,
            'monthly_usd': monthly,
            'note': note,
        })
    return {
        'currency': 'USD',
        'estimated_monthly': round(total, 2),
        'basis': 'static-rate-card-v1',
        'items': items,
    }


def _idle_check(payload: dict) -> dict:
    resources = _require_resources(payload)
    idle = []
    for index, resource in enumerate(resources):
        metrics = resource.get('metrics') or {}
        if not isinstance(metrics, dict):
            metrics = {}
        reasons = []
        try:
            if metrics.get('cpu_avg_pct') is not None and float(metrics['cpu_avg_pct']) < 5:
                reasons.append('cpu_avg_pct < 5')
        except (TypeError, ValueError):
            pass
        try:
            if metrics.get('requests_24h') is not None and float(metrics['requests_24h']) == 0:
                reasons.append('requests_24h == 0')
        except (TypeError, ValueError):
            pass
        if reasons:
            idle.append({
                'id': _resource_id(resource, index),
                'reason': '; '.join(reasons),
            })
    return {
        'total': len(resources),
        'idle': idle,
        'basis': 'provided-metrics-v1',
    }


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

BUILTIN_HANDLERS = (
    Handler(
        name='discovery',
        func=_discovery,
        description='Legacy discovery job: returns a completion message.',
        example={},
    ),
    Handler(
        name='inventory-refresh',
        func=_inventory_refresh,
        description='Legacy inventory refresh job: returns a completion message.',
        example={},
    ),
    Handler(
        name='diagnostic',
        func=_diagnostic,
        description='Legacy diagnostic job: returns a completion message.',
        example={},
    ),
    Handler(
        name='test-fail',
        func=_test_fail,
        description='Legacy test job: always raises RuntimeError("Synthetic failure").',
        example={},
    ),
    Handler(
        name='json_validate',
        func=_json_validate,
        description='Validate JSON text; reports validity, error and root type.',
        example={'text': '{"name": "demo"}'},
    ),
    Handler(
        name='json_diff',
        func=_json_diff_handler,
        description='Recursively diff two JSON values; missing values use "<missing>".',
        example={'left': {'a': 1}, 'right': {'a': 2}},
    ),
    Handler(
        name='jwt_decode',
        func=_jwt_decode,
        description='Decode JWT header/payload without verifying a signature; secrets are never returned.',
        example={'token': 'eyJhbGciOiJub25lIn0.eyJzdWIiOiJkZW1vIn0.'},
    ),
    Handler(
        name='hash',
        func=_hash_handler,
        description='Hash UTF-8 text with sha256 (default), sha512, md5 or sha1; checksums only, not password storage.',
        example={'text': 'hello', 'algorithm': 'sha256'},
    ),
    Handler(
        name='uuid',
        func=_uuid_handler,
        description='Generate 1-100 UUID4 strings; count is clamped to that range.',
        example={'count': 3},
    ),
    Handler(
        name='cron_parse',
        func=_cron_parse,
        description='Parse and validate a standard five-field cron expression and describe it.',
        example={'expression': '*/15 * * * *'},
    ),
    Handler(
        name='tag_audit',
        func=_tag_audit,
        description='Audit resources for required tags; empty tag values count as missing.',
        example={
            'resources': [{'id': 'vm-1', 'tags': {'owner': 'team-a'}}],
            'required_tags': ['owner', 'env'],
        },
    ),
    Handler(
        name='log_redact',
        func=_log_redact,
        description='Mask emails, IPv4 addresses, Bearer/JWT tokens and custom regex matches in text.',
        example={
            'text': 'Contact alice@example.com or use Bearer abc.def.ghi',
            'extra_patterns': [],
        },
    ),
    Handler(
        name='cost_estimate',
        func=_cost_estimate,
        description='Illustrative monthly cost from a static rate card; not real billing data.',
        example={'resources': [{'id': 'vm-1', 'type': 'Virtual machine'}]},
    ),
    Handler(
        name='idle_check',
        func=_idle_check,
        description='Flag resources with provided metrics cpu_avg_pct < 5 or requests_24h == 0.',
        example={'resources': [{'id': 'vm-1', 'metrics': {'cpu_avg_pct': 2, 'requests_24h': 10}}]},
    ),
)


def register_builtin_handlers() -> None:
    """Register (or refresh) every built-in handler in the global registry."""

    register_handlers(BUILTIN_HANDLERS)


register_builtin_handlers()
