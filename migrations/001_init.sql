-- PeaCloud Postgres/RLS scaffold (v0.33.0).
-- This SQL is NOT applied by PeaCloud. It is a self-hosted deployment scaffold.
-- Test on a copy of live data first; there is no silent production migration.
-- Each connection must set the tenant before querying:
--   SET LOCAL peacloud.tenant = 'demo';

CREATE TABLE IF NOT EXISTS peacloud_tenants (
    tenant_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'active',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS peacloud_jobs (
    job_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES peacloud_tenants(tenant_id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS peacloud_audit_events (
    event_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES peacloud_tenants(tenant_id),
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    event JSONB NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS peacloud_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES peacloud_tenants(tenant_id),
    snapshot JSONB NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS peacloud_cost_reconciliations (
    report_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES peacloud_tenants(tenant_id),
    report JSONB NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS peacloud_preview_proofs (
    proof_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES peacloud_tenants(tenant_id),
    proof JSONB NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS peacloud_case_studies (
    study_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES peacloud_tenants(tenant_id),
    study JSONB NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS peacloud_identity_users (
    user_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES peacloud_tenants(tenant_id),
    identity JSONB NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

ALTER TABLE peacloud_tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE peacloud_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE peacloud_audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE peacloud_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE peacloud_cost_reconciliations ENABLE ROW LEVEL SECURITY;
ALTER TABLE peacloud_preview_proofs ENABLE ROW LEVEL SECURITY;
ALTER TABLE peacloud_case_studies ENABLE ROW LEVEL SECURITY;
ALTER TABLE peacloud_identity_users ENABLE ROW LEVEL SECURITY;

CREATE POLICY IF NOT EXISTS peacloud_tenants_tenant_isolation ON peacloud_tenants
    USING (tenant_id = current_setting('peacloud.tenant', true));
CREATE POLICY IF NOT EXISTS peacloud_jobs_tenant_isolation ON peacloud_jobs
    USING (tenant_id = current_setting('peacloud.tenant', true));
CREATE POLICY IF NOT EXISTS peacloud_audit_events_tenant_isolation ON peacloud_audit_events
    USING (tenant_id = current_setting('peacloud.tenant', true));
CREATE POLICY IF NOT EXISTS peacloud_snapshots_tenant_isolation ON peacloud_snapshots
    USING (tenant_id = current_setting('peacloud.tenant', true));
CREATE POLICY IF NOT EXISTS peacloud_cost_reconciliations_tenant_isolation ON peacloud_cost_reconciliations
    USING (tenant_id = current_setting('peacloud.tenant', true));
CREATE POLICY IF NOT EXISTS peacloud_preview_proofs_tenant_isolation ON peacloud_preview_proofs
    USING (tenant_id = current_setting('peacloud.tenant', true));
CREATE POLICY IF NOT EXISTS peacloud_case_studies_tenant_isolation ON peacloud_case_studies
    USING (tenant_id = current_setting('peacloud.tenant', true));
CREATE POLICY IF NOT EXISTS peacloud_identity_users_tenant_isolation ON peacloud_identity_users
    USING (tenant_id = current_setting('peacloud.tenant', true));
