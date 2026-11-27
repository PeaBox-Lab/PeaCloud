/** Typed browser SDK for the PeaCloud HTTP API (Phase 10). */

export interface Schedule {
  id: string;
  tenant: string;
  kind: 'drift_check' | 'inventory_refresh' | 'cost_scan';
  interval_seconds: number;
  enabled: boolean;
  severity_threshold: string;
  sinks: string[];
  description: string;
  created_at: number;
  last_run_at: number | null;
  next_run_at: number;
  failures: number;
  [key: string]: unknown;
}

export interface ScheduleRun {
  id: string;
  schedule_id: string;
  tenant: string;
  started_at: number;
  finished_at: number;
  status: 'success' | 'failed' | 'skipped';
  duration_ms: number;
  summary: Record<string, unknown>;
  error: string;
  alerts_sent: number;
  [key: string]: unknown;
}

export interface AlertRecord {
  id: string;
  tenant: string;
  severity: string;
  title: string;
  [key: string]: unknown;
}

export interface CreateScheduleInput {
  kind: Schedule['kind'];
  interval_seconds: number;
  sinks?: string[];
  severity_threshold?: string;
  description?: string;
}

export interface ClientOptions {
  baseUrl?: string;
  headers?: () => Record<string, string>;
  fetchImpl?: typeof fetch;
}

export class PeaCloudClient {
  private readonly baseUrl: string;
  private readonly headers: () => Record<string, string>;
  private readonly fetchImpl: typeof fetch;

  constructor(options: ClientOptions = {}) {
    this.baseUrl = (options.baseUrl || '').replace(/\/$/, '');
    this.headers = options.headers || (() => ({ 'Content-Type': 'application/json' }));
    this.fetchImpl = options.fetchImpl || fetch;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const response = await this.fetchImpl(`${this.baseUrl}${path}`, {
      ...init,
      headers: { ...this.headers(), ...(init.headers || {}) },
    });
    const text = await response.text();
    if (!response.ok) {
      let detail = text;
      try {
        const parsed = JSON.parse(text);
        detail = typeof parsed.detail === 'string' ? parsed.detail : JSON.stringify(parsed.detail || parsed);
      } catch { /* plain text error */ }
      throw new Error(detail || `Request failed (${response.status})`);
    }
    return (text ? JSON.parse(text) : null) as T;
  }

  health(): Promise<Record<string, unknown>> {
    return this.request('/api/health');
  }

  resources(): Promise<Record<string, unknown>[]> {
    return this.request('/api/resources');
  }

  findings(): Promise<Record<string, unknown>[]> {
    return this.request('/api/findings');
  }

  schedules(): Promise<Schedule[]> {
    return this.request('/api/schedules');
  }

  createSchedule(input: CreateScheduleInput): Promise<Schedule> {
    return this.request('/api/schedules', {
      method: 'POST',
      body: JSON.stringify(input),
    });
  }

  schedule(id: string): Promise<Schedule> {
    return this.request(`/api/schedules/${encodeURIComponent(id)}`);
  }

  deleteSchedule(id: string): Promise<Record<string, unknown>> {
    return this.request(`/api/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' });
  }

  setScheduleEnabled(id: string, enabled: boolean): Promise<Schedule> {
    return this.request(`/api/schedules/${encodeURIComponent(id)}/enable`, {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    });
  }

  scheduleRuns(id: string): Promise<ScheduleRun[]> {
    return this.request(`/api/schedules/${encodeURIComponent(id)}/runs`);
  }

  schedulerStatus(): Promise<Record<string, unknown>> {
    return this.request('/api/scheduler/status');
  }

  schedulerTick(): Promise<ScheduleRun[]> {
    return this.request('/api/scheduler/tick', { method: 'POST', body: '{}' });
  }

  schedulerStart(pollSeconds = 5): Promise<Record<string, unknown>> {
    return this.request('/api/scheduler/start', {
      method: 'POST',
      body: JSON.stringify({ poll_seconds: pollSeconds }),
    });
  }

  schedulerStop(): Promise<Record<string, unknown>> {
    return this.request('/api/scheduler/stop', { method: 'POST', body: '{}' });
  }

  alerts(): Promise<AlertRecord[]> {
    return this.request('/api/alerts');
  }

  evidencePack(): Promise<Record<string, unknown>> {
    return this.request('/api/evidence/pack');
  }

  relationships(): Promise<Record<string, unknown>> {
    return this.request('/api/relationships');
  }

  relationshipNeighbors(resourceId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/relationships/neighbors/${encodeURIComponent(resourceId)}`);
  }

  relationshipPaths(source: string, target: string, maxDepth = 8): Promise<unknown[][]> {
    const query = new URLSearchParams({
      source, target, max_depth: String(maxDepth),
    });
    return this.request(`/api/relationships/paths?${query.toString()}`);
  }

  relationshipCycles(): Promise<unknown[][]> {
    return this.request('/api/relationships/cycles');
  }

  discoverySources(): Promise<Record<string, unknown>[]> {
    return this.request('/api/discovery/sources');
  }

  createDiscoverySource(input: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/discovery/sources', {
      method: 'POST', body: JSON.stringify(input),
    });
  }

  deleteDiscoverySource(name: string): Promise<Record<string, unknown>> {
    return this.request(`/api/discovery/sources/${encodeURIComponent(name)}`, { method: 'DELETE' });
  }

  discoveryPlan(): Promise<Record<string, unknown>> {
    return this.request('/api/discovery/plan', { method: 'POST', body: '{}' });
  }

  viewAccess(name: string): Promise<Record<string, unknown>> {
    return this.request(`/api/views/${encodeURIComponent(name)}/access`);
  }

  shareView(name: string, input: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request(`/api/views/${encodeURIComponent(name)}/share`, {
      method: 'POST', body: JSON.stringify(input),
    });
  }

  claimView(name: string): Promise<Record<string, unknown>> {
    return this.request(`/api/views/${encodeURIComponent(name)}/claim`, {
      method: 'POST', body: '{}',
    });
  }

  trustKeys(): Promise<Record<string, unknown>[]> {
    return this.request('/api/trust/keys');
  }

  registerTrustKey(input: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/trust/keys', {
      method: 'POST', body: JSON.stringify(input),
    });
  }

  revokeTrustKey(kid: string): Promise<Record<string, unknown>> {
    return this.request(`/api/trust/keys/${encodeURIComponent(kid)}/revoke`, {
      method: 'POST', body: '{}',
    });
  }

  signBundle(name: string, input: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request(`/api/trust/bundles/${encodeURIComponent(name)}/sign`, {
      method: 'POST', body: JSON.stringify(input),
    });
  }

  verifyBundleSignature(name: string, token: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request(`/api/trust/bundles/${encodeURIComponent(name)}/verify`, {
      method: 'POST', body: JSON.stringify({ token }),
    });
  }

  applyBundleSignature(name: string, token: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request(`/api/trust/bundles/${encodeURIComponent(name)}/apply`, {
      method: 'POST', body: JSON.stringify({ token }),
    });
  }

  bundleTrust(name: string): Promise<Record<string, unknown>> {
    return this.request(`/api/trust/bundles/${encodeURIComponent(name)}/status`);
  }

  authorityPlan(): Promise<Record<string, unknown>> {
    return this.request('/api/trust/authority/fetch-plan', {
      method: 'POST', body: '{}',
    });
  }

  policyEngines(): Promise<Record<string, unknown>[]> {
    return this.request('/api/policy-engines');
  }

  registerPolicyEngine(input: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/policy-engines', {
      method: 'POST', body: JSON.stringify(input),
    });
  }

  deletePolicyEngine(name: string): Promise<Record<string, unknown>> {
    return this.request(`/api/policy-engines/${encodeURIComponent(name)}`, { method: 'DELETE' });
  }

  evaluateWithEngine(name: string): Promise<Record<string, unknown>> {
    return this.request(`/api/policy-engines/${encodeURIComponent(name)}/evaluate`, {
      method: 'POST', body: '{}',
    });
  }

  providerCapabilities(): Promise<Record<string, unknown>> {
    return this.request('/api/provider-apply/capabilities');
  }

  providerCredentialPlan(): Promise<Record<string, unknown>> {
    return this.request('/api/provider-apply/credential-plan');
  }

  registerProviderAdapters(): Promise<Record<string, unknown>> {
    return this.request('/api/provider-apply/adapters/register', {
      method: 'POST', body: '{}',
    });
  }

  providerApplyRecords(): Promise<Record<string, unknown>[]> {
    return this.request('/api/provider-apply/records');
  }

  clearProviderApplyRecords(): Promise<Record<string, unknown>> {
    return this.request('/api/provider-apply/records/clear', {
      method: 'POST', body: '{}',
    });
  }

  reconcileFocus(body: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/cost-proof/reconcile', {
      method: 'POST', body: JSON.stringify(body),
    });
  }

  costReconciliations(): Promise<Record<string, unknown>[]> {
    return this.request('/api/cost-proof/reconciliations');
  }

  acceptRightsizing(body: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/cost-proof/rightsizing/accept', {
      method: 'POST', body: JSON.stringify(body),
    });
  }

  planPreview(body: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/cost-proof/preview/plan', {
      method: 'POST', body: JSON.stringify(body),
    });
  }

  verifyPreview(body: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/cost-proof/preview/verify', {
      method: 'POST', body: JSON.stringify(body),
    });
  }

  publishCaseStudy(body: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request('/api/cost-proof/case-study', {
      method: 'POST', body: JSON.stringify(body),
    });
  }

  costCaseStudies(): Promise<Record<string, unknown>[]> {
    return this.request('/api/cost-proof/case-studies');
  }

  identityProviders(): Promise<Record<string, unknown>> {
    return this.request('/api/identity/providers');
  }

  identityVerify(provider: string, token: string): Promise<Record<string, unknown>> {
    return this.request('/api/identity/verify', {
      method: 'POST', body: JSON.stringify({ provider, token }),
    });
  }

  provisionScim(
    provider: string, resource: Record<string, unknown>, tenant?: string
  ): Promise<Record<string, unknown>> {
    const body: Record<string, unknown> = { provider, resource };
    if (tenant !== undefined) body.tenant = tenant;
    return this.request('/api/identity/scim/provision', {
      method: 'POST', body: JSON.stringify(body),
    });
  }

  identityUsers(): Promise<Record<string, unknown>[]> {
    return this.request('/api/identity/users');
  }

  postgresMigrationPlan(): Promise<Record<string, unknown>> {
    return this.request('/api/postgres/migration-plan');
  }

  verifyPostgresMigration(): Promise<Record<string, unknown>> {
    return this.request('/api/postgres/migration/verify', {
      method: 'POST', body: '{}',
    });
  }

  persistenceStatus(): Promise<Record<string, unknown>> {
    return this.request('/api/persistence/status');
  }

  tenants(): Promise<Record<string, unknown>[]> {
    return this.request('/api/tenants');
  }

  createTenant(name: string, metadata: Record<string, unknown> = {}): Promise<Record<string, unknown>> {
    return this.request('/api/tenants', {
      method: 'POST', body: JSON.stringify({ name, metadata }),
    });
  }

  setTenantState(name: string, enabled: boolean): Promise<Record<string, unknown>> {
    return this.request(`/api/tenants/${encodeURIComponent(name)}/state`, {
      method: 'POST', body: JSON.stringify({ enabled }),
    });
  }

  exportTenant(name: string): Promise<Record<string, unknown>> {
    return this.request(`/api/tenants/${encodeURIComponent(name)}/export`);
  }

  deleteTenant(name: string, confirm = false): Promise<Record<string, unknown>> {
    const suffix = confirm ? '?confirm=true' : '';
    return this.request(`/api/tenants/${encodeURIComponent(name)}${suffix}`, {
      method: 'DELETE',
    });
  }

  rbacPolicies(): Promise<Record<string, unknown>> {
    return this.request('/api/rbac/policies');
  }

  rbacDecision(
    resource: string, action: string, metadata: Record<string, unknown> = {}
  ): Promise<Record<string, unknown>> {
    return this.request('/api/rbac/decisions', {
      method: 'POST', body: JSON.stringify({ resource, action, metadata }),
    });
  }

  exportCostProof(): Promise<Record<string, unknown>> {
    return this.request('/api/cost-proof/export', {
      method: 'POST', body: '{}',
    });
  }

  applyCostProofRetention(retentionDays: number): Promise<Record<string, unknown>> {
    return this.request('/api/cost-proof/retention', {
      method: 'POST', body: JSON.stringify({ retention_days: retentionDays }),
    });
  }

  intelligenceStatus(): Promise<Record<string, unknown>> {
    return this.request('/api/intelligence/status');
  }

  intelligenceSources(): Promise<Record<string, unknown>[]> {
    return this.request('/api/intelligence/sources');
  }

  intelligenceTools(): Promise<Record<string, unknown>[]> {
    return this.request('/api/intelligence/tools');
  }

  intelligenceQuery(
    question: string, sources?: string[]
  ): Promise<Record<string, unknown>> {
    return this.request('/api/intelligence/query', {
      method: 'POST',
      body: JSON.stringify({ question, ...(sources ? { sources } : {}) }),
    });
  }

  intelligenceProposal(
    name: string,
    steps: Record<string, unknown>[],
    context: Record<string, unknown> = {},
    questionHash?: string,
    approvalToken?: string
  ): Promise<Record<string, unknown>> {
    return this.request('/api/intelligence/propose', {
      method: 'POST',
      body: JSON.stringify({
        name, steps, context,
        ...(questionHash ? { question_hash: questionHash } : {}),
        ...(approvalToken ? { approval_token: approvalToken } : {}),
      }),
    });
  }

  intelligenceEval(): Promise<Record<string, unknown>> {
    return this.request('/api/intelligence/eval');
  }

  runIntelligenceEval(): Promise<Record<string, unknown>> {
    return this.request('/api/intelligence/eval/run', {
      method: 'POST', body: '{}',
    });
  }
}

export default PeaCloudClient;
