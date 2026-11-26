"""Strict, read-only SQL over the current tenant's normalized resources.

The interface is intentionally narrow: one statement, no comments, no writes,
no bytecode/JIT or file-access keywords, and a mandatory row cap. All tenant
filtering happens while the throwaway in-memory database is populated, so a
query can never observe another tenant's rows even if it selects ``tenant``.
"""

import json
import re
import sqlite3
from typing import Any, Dict, List, Optional

COLUMNS = (
    'id', 'name', 'provider', 'type', 'region', 'state', 'tenant',
    'tags_json', 'extra_json', 'source',
)

_CORE_FIELDS = set(COLUMNS) | {'tags', 'extra'}
_FORBIDDEN = re.compile(
    r'\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|PRAGMA|VACUUM|'
    r'REPLACE|TRIGGER)\b',
    re.IGNORECASE,
)
_HAS_NUMERIC_LIMIT = re.compile(r'\bLIMIT\s+\d+', re.IGNORECASE)
_MAX_ROWS = 1000
_DEFAULT_ROWS = 200


class QueryError(Exception):
    """The query was rejected or could not be executed safely."""


def _validate(sql: Any) -> str:
    if not isinstance(sql, str):
        raise QueryError('sql must be a string')
    statement = sql.lstrip()
    if not statement:
        raise QueryError('sql must not be empty')
    if not re.match(r'(?:SELECT|WITH)\b', statement, re.IGNORECASE):
        raise QueryError('sql must start with SELECT or WITH')
    if re.match(r'WITH\b', statement, re.IGNORECASE) and not re.search(r'\bSELECT\b', statement, re.IGNORECASE):
        raise QueryError('WITH queries must contain a SELECT')
    if ';' in statement or '--' in statement or '/*' in statement:
        raise QueryError('sql must be a single statement without comments')
    if _FORBIDDEN.search(statement):
        raise QueryError('sql contains a forbidden keyword')
    return statement


def _as_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def _resource_extra(resource: dict) -> dict:
    """Prefer an explicit ``extra`` object; otherwise use non-core fields."""
    extra = resource.get('extra')
    if isinstance(extra, dict):
        return extra
    if extra is not None:
        return {}
    return {key: value for key, value in resource.items() if key not in _CORE_FIELDS}


def _walk(value: Any, parts: List[str]) -> Any:
    for part in parts:
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _lookup(value: Any) -> Any:
    """SQLite functions may only return scalars (JSON-encode containers)."""
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return value


def _safe_error(exc: sqlite3.Error, tenant: str) -> str:
    message = ' '.join(str(exc).split())
    if tenant:
        message = re.sub(re.escape(tenant), '[redacted]', message, flags=re.IGNORECASE)
    message = re.sub(r'(?:[A-Za-z]:[\\/]|/)[^\s"\']+', '[path]', message)
    return message[:300] or 'invalid SQL'


def run_query(sql: str, resources: List[dict], tenant: str, limit: int = _DEFAULT_ROWS) -> dict:
    """Execute one read-only SELECT against resources owned by ``tenant``."""
    statement = _validate(sql)
    try:
        row_limit = int(limit)
    except (TypeError, ValueError):
        raise QueryError('limit must be an integer')
    row_limit = max(1, min(_MAX_ROWS, row_limit))

    tags_by_id: Dict[Any, dict] = {}
    extra_by_id: Dict[Any, dict] = {}
    rows_to_insert = []
    for resource in resources or []:
        if not isinstance(resource, dict) or resource.get('tenant') != tenant:
            continue
        tags = resource.get('tags') or {}
        extra = _resource_extra(resource)
        tags_json = json.dumps(tags if isinstance(tags, (dict, list)) else {})
        extra_json = json.dumps(extra)
        values = tuple(_as_text(resource.get(column)) for column in (
            'id', 'name', 'provider', 'type', 'region', 'state', 'tenant',
        )) + (tags_json, extra_json, _as_text(resource.get('source')))
        rows_to_insert.append(values)
        tags_by_id[values[0]] = tags if isinstance(tags, dict) else {}
        extra_by_id[values[0]] = extra

    def tag(resource_id: Any, key: Any) -> Any:
        return _lookup(tags_by_id.get(resource_id, {}).get(key))

    def extra(resource_id: Any, path: Any) -> Any:
        if not isinstance(path, str) or not path:
            return None
        return _lookup(_walk(extra_by_id.get(resource_id, {}), path.split('.')))

    conn = sqlite3.connect(':memory:')
    try:
        conn.create_function('tag', 2, tag, deterministic=True)
        conn.create_function('extra', 2, extra, deterministic=True)
        columns_sql = ', '.join(COLUMNS)
        placeholders = ', '.join('?' for _ in COLUMNS)
        conn.execute(f'CREATE TABLE resources ({columns_sql})')
        if rows_to_insert:
            conn.executemany(f'INSERT INTO resources VALUES ({placeholders})', rows_to_insert)

        has_limit = bool(_HAS_NUMERIC_LIMIT.search(statement))
        effective_limit = row_limit
        if not has_limit:
            statement = f'{statement.rstrip()}\nLIMIT {row_limit}'
        else:
            match = _HAS_NUMERIC_LIMIT.search(statement)
            effective_limit = max(0, int(match.group(0).split()[-1]))

        cursor = conn.execute(statement)
        names = [description[0] for description in (cursor.description or [])]
        records = [dict(zip(names, row)) for row in cursor.fetchall()]
        row_count = len(records)
        truncated = bool(row_count and row_count >= effective_limit)
        return {
            'columns': names,
            'rows': records,
            'row_count': row_count,
            'truncated': truncated,
        }
    except sqlite3.Error as exc:
        raise QueryError(_safe_error(exc, tenant))
    finally:
        conn.close()


EXAMPLE_QUERIES = [
    {
        'name': 'count-by-provider',
        'sql': "SELECT provider, COUNT(*) AS total FROM resources GROUP BY provider ORDER BY total DESC, provider",
        'description': 'Number of resources grouped by cloud provider.',
    },
    {
        'name': 'running-resources',
        'sql': "SELECT id, name, provider, region FROM resources WHERE state = 'running' ORDER BY name",
        'description': 'All resources currently in the running state.',
    },
    {
        'name': 'missing-owner-tag',
        'sql': "SELECT id, name FROM resources WHERE tag(id,'owner') IS NULL ORDER BY id",
        'description': 'Resources without an owner tag.',
    },
    {
        'name': 'idle-resources',
        'sql': "SELECT id, name, extra(id,'metrics.cpu_avg_pct') AS cpu_avg_pct "
               "FROM resources WHERE extra(id,'metrics.cpu_avg_pct') < 5 ORDER BY id",
        'description': 'Resources whose average CPU is below 5%.',
    },
]
