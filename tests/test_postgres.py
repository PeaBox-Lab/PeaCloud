"""Tests for the offline Postgres/RLS migration scaffold."""

import hashlib

from app import postgres


def test_migration_plan_is_offline_and_describes_all_tenant_tables():
    plan = postgres.migration_plan()
    assert plan['applied'] is False
    assert plan['requires_copy_first'] is True
    assert plan['runtime_backend'] == 'redis-or-in-memory'
    assert plan['rls_setting'] == 'peacloud.tenant'
    assert len(plan['tables']) == 8
    sql = postgres.migration_sql()
    assert plan['checksum_sha256'] == hashlib.sha256(sql.encode('utf-8')).hexdigest()


def test_verify_sql_checks_tables_rls_and_tenant_predicate():
    result = postgres.verify_sql()
    assert result['valid'] is True
    assert all(result['checks'].values())
    assert 'no database was contacted' in result['note']


def test_verify_sql_detects_missing_rls():
    sql = postgres.migration_sql().replace(
        'ALTER TABLE peacloud_jobs ENABLE ROW LEVEL SECURITY;', ''
    )
    result = postgres.verify_sql(sql)
    assert result['valid'] is False
    assert result['checks']['tenant:peacloud_jobs'] is False
    assert result['checks']['policy:peacloud_jobs'] is True
