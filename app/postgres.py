"""Offline Postgres/row-level-security migration scaffolding.

This module reads and verifies a checked-in SQL migration. It never opens a
database connection and never applies a migration. Runtime storage remains
Redis/in-memory/optional JSON files exactly as in earlier phases; the SQL is a
self-hosted deployment scaffold that an operator may apply after testing on a
copy of live data.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Optional

FORMAT = 'peacloud-postgres-plan-v1'
MIGRATION_PATH = Path(__file__).resolve().parents[1] / 'migrations' / '001_init.sql'

TABLES = (
    'peacloud_tenants',
    'peacloud_jobs',
    'peacloud_audit_events',
    'peacloud_snapshots',
    'peacloud_cost_reconciliations',
    'peacloud_preview_proofs',
    'peacloud_case_studies',
    'peacloud_identity_users',
)


class PostgresError(Exception):
    """Missing or invalid migration scaffold."""


def migration_sql() -> str:
    try:
        return MIGRATION_PATH.read_text(encoding='utf-8')
    except OSError as exc:
        raise PostgresError(f'cannot read migration {MIGRATION_PATH}: {exc}') from exc


def verify_sql(sql: Optional[str] = None) -> dict:
    """Statically verify tenant columns and RLS policies in the migration."""

    text = sql if sql is not None else migration_sql()
    checks: dict[str, bool] = {}
    for table in TABLES:
        checks[f'table:{table}'] = bool(
            re.search(rf'CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+{table}\b', text, re.I)
        )
        checks[f'tenant:{table}'] = bool(
            re.search(rf'ALTER\s+TABLE\s+{table}\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY', text, re.I)
        )
        checks[f'policy:{table}'] = bool(
            re.search(
                rf'CREATE\s+POLICY\s+IF\s+NOT\s+EXISTS\s+{table}_tenant_isolation\s+ON\s+{table}',
                text, re.I,
            )
        )
        checks[f'rls_predicate:{table}'] = bool(
            re.search(r"current_setting\('peacloud\.tenant',\s*true\)", text, re.I)
        )
    return {
        'format': FORMAT,
        'valid': all(checks.values()),
        'checks': checks,
        'read_only': True,
        'note': 'Static verification only; no database was contacted.',
    }


def migration_plan() -> dict:
    sql = migration_sql()
    verification = verify_sql(sql)
    return {
        'format': FORMAT,
        'path': str(MIGRATION_PATH.relative_to(MIGRATION_PATH.parents[1])).replace('\\', '/'),
        'checksum_sha256': hashlib.sha256(sql.encode('utf-8')).hexdigest(),
        'tables': list(TABLES),
        'rls_setting': 'peacloud.tenant',
        'verification': verification,
        'applied': False,
        'requires_copy_first': True,
        'runtime_backend': 'redis-or-in-memory',
        'note': (
            'Scaffold only. PeaCloud never connects to Postgres or applies this '
            'migration. Test on a copy of live data before any self-hosted apply.'
        ),
        'read_only': True,
    }
