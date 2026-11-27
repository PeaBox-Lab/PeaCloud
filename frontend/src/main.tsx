import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Cloud, LayoutDashboard, Server, Workflow, Play, RefreshCw, XCircle,
  ShieldCheck, Settings, Activity, RotateCcw, KeyRound, LogOut,
  ShieldAlert, Database, TerminalSquare, Wallet, TrendingUp, Sparkles,
  Boxes, Download, Bot, Layers, Users, GitCompareArrows, BookOpen, FileCheck, Timer, Network
} from 'lucide-react';
import { PeaCloudClient } from './sdk';
import './style.css';

type Role = 'viewer' | 'operator' | 'auditor' | 'admin';

const ROLES: Role[] = ['viewer', 'operator', 'auditor', 'admin'];
const PERMISSIONS: Record<Role, string[]> = {
  viewer: ['resources:read', 'job:read', 'metrics:read'],
  operator: ['resources:read', 'job:read', 'job:create', 'job:cancel', 'job:retry', 'metrics:read', 'worker:status'],
  auditor: ['resources:read', 'job:read', 'metrics:read', 'audit:read'],
  admin: [
    'resources:read', 'job:read', 'job:create', 'job:cancel', 'job:retry',
    'metrics:read', 'worker:status', 'worker:control', 'audit:read', 'tenant:read'
  ]
};

const store = {
  get(key: string, fallback: string) { return localStorage.getItem(`peacloud.${key}`) || fallback; },
  set(key: string, value: string) { localStorage.setItem(`peacloud.${key}`, value); }
};

function authHeaders(): Record<string, string> {
  const token = store.get('token', '');
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) headers['Authorization'] = `Bearer ${token}`;
  else {
    headers['X-Role'] = store.get('role', 'viewer');
    headers['X-Tenant'] = store.get('tenant', 'demo');
  }
  return headers;
}

async function request(path: string, options: RequestInit = {}): Promise<Response> {
  return fetch(path, { ...options, headers: { ...authHeaders(), ...(options.headers || {}) } });
}

const sdk = new PeaCloudClient({ headers: authHeaders });

async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await request(path, options);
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

async function apiText(path: string): Promise<string> {
  const response = await request(path);
  const text = await response.text();
  if (!response.ok) throw new Error(text || `Request failed (${response.status})`);
  return text;
}

const NAV = [
  ['Dashboard', LayoutDashboard, 'overview'],
  ['Inventory', Server, 'resources:read'],
  ['Findings', ShieldAlert, 'resources:read'],
  ['Cost', Wallet, 'resources:read'],
  ['Self-service', Boxes, 'resources:read'],
  ['Agent', Bot, 'resources:read'],
  ['Apply', ShieldCheck, 'job:create'],
  ['Drift', Layers, 'resources:read'],
  ['Policy', BookOpen, 'resources:read'],
  ['Evidence', FileCheck, 'resources:read'],
  ['Context', Network, 'resources:read'],
  ['Schedule', Timer, 'job:read'],
  ['Query', Database, 'resources:read'],
  ['Workers', Workflow, 'job:read'],
  ['Analytics', Activity, 'metrics:read'],
  ['Identity', Users, 'tenant:read'],
  ['Settings', Settings, 'overview']
] as const;

const INTEGRATION_GENERATORS = [
  'github_actions', 'gitlab_ci', 'terraform', 'opentofu', 'pulumi', 'argocd', 'kubernetes'
];

function App() {
  const [page, setPage] = useState<string>('Dashboard');
  const [role, setRole] = useState<Role>(store.get('role', 'viewer') as Role);
  const [tenant, setTenant] = useState(store.get('tenant', 'demo'));
  const [token, setToken] = useState(store.get('token', ''));
  const [resources, setResources] = useState<any[]>([]);
  const [jobs, setJobs] = useState<any[]>([]);
  const [handlers, setHandlers] = useState<any[]>([]);
  const [status, setStatus] = useState<any>(null);
  const [metrics, setMetrics] = useState('');
  const [audit, setAudit] = useState<any[]>([]);
  const [findings, setFindings] = useState<any[]>([]);
  const [sources, setSources] = useState<any[]>([]);
  const [querySql, setQuerySql] = useState('SELECT provider, count(*) AS n FROM resources GROUP BY provider');
  const [queryExamples, setQueryExamples] = useState<any[]>([]);
  const [queryResult, setQueryResult] = useState<any>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [costSummary, setCostSummary] = useState<any>(null);
  const [anomalies, setAnomalies] = useState<any[]>([]);
  const [budgets, setBudgets] = useState<any[]>([]);
  const [rightsizing, setRightsizing] = useState<any[]>([]);
  const [estimatePlan, setEstimatePlan] = useState('{"resources":[{"type":"Virtual machine","count":1,"monthly_usd":100}]}');
  const [estimateResult, setEstimateResult] = useState<any>(null);
  const [focusRows, setFocusRows] = useState('[]');
  const [focusPeriodStart, setFocusPeriodStart] = useState('');
  const [focusPeriodEnd, setFocusPeriodEnd] = useState('');
  const [reconciliationResult, setReconciliationResult] = useState<any>(null);
  const [reconciliationList, setReconciliationList] = useState<any[]>([]);
  const [caseStudies, setCaseStudies] = useState<any[]>([]);
  const [caseAssumptions, setCaseAssumptions] = useState('[]');
  const [previewResources, setPreviewResources] = useState('[]');
  const [previewBudget, setPreviewBudget] = useState('50');
  const [previewStates, setPreviewStates] = useState('{}');
  const [previewResult, setPreviewResult] = useState<any>(null);
  const [templates, setTemplates] = useState<any[]>([]);
  const [workflowList, setWorkflowList] = useState<any[]>([]);
  const [integrations, setIntegrations] = useState<any[]>([]);
  const [templateName, setTemplateName] = useState('preview-env');
  const [templateInputs, setTemplateInputs] = useState('{"service":"api","branch":"main"}');
  const [activeEnvironments, setActiveEnvironments] = useState(0);
  const [environmentResult, setEnvironmentResult] = useState<any>(null);
  const [workflowId, setWorkflowId] = useState('');
  const [workflowDetail, setWorkflowDetail] = useState<any>(null);
  const [workflowSummary, setWorkflowSummary] = useState<any>(null);
  const [integrationKind, setIntegrationKind] = useState('github_actions');
  const [integrationSpec, setIntegrationSpec] = useState('{"name":"PeaCloud preview","tenant":"demo"}');
  const [integrationResult, setIntegrationResult] = useState<any>(null);
  const [agentQuestion, setAgentQuestion] = useState('what did we spend by team?');
  const [agentAnswer, setAgentAnswer] = useState<any>(null);
  const [mcpTools, setMcpTools] = useState<any[]>([]);
  const [mcpTool, setMcpTool] = useState('inventory_list');
  const [mcpArguments, setMcpArguments] = useState('{}');
  const [mcpResult, setMcpResult] = useState<any>(null);
  const [runbookList, setRunbookList] = useState<any[]>([]);
  const [proposalEvidence, setProposalEvidence] = useState('{"rule":"idle","resource_id":"vm-1"}');
  const [proposal, setProposal] = useState<any>(null);
  const [intelligenceStatus, setIntelligenceStatus] = useState<any>(null);
  const [intelligenceSources, setIntelligenceSources] = useState<any[]>([]);
  const [intelligenceQuestion, setIntelligenceQuestion] = useState('what does our cost runbook say about tags?');
  const [intelligenceAnswer, setIntelligenceAnswer] = useState<any>(null);
  const [intelligenceSteps, setIntelligenceSteps] = useState('[{"id":"s1","kind":"tag_resource","target":"vm-1","payload":{"owner":"api"}}]');
  const [intelligenceProposal, setIntelligenceProposal] = useState<any>(null);
  const [intelligenceEval, setIntelligenceEval] = useState<any>(null);
  const [pluginList, setPluginList] = useState<any[]>([]);
  const [installPlan, setInstallPlan] = useState<any>(null);
  const [modeList, setModeList] = useState<any[]>([]);
  const [modeName, setModeName] = useState('local');
  const [modeDetail, setModeDetail] = useState<any>(null);
  const [sbom, setSbom] = useState<any>(null);
  const [applyPlans, setApplyPlans] = useState<any[]>([]);
  const [applyName, setApplyName] = useState('rotate-tags');
  const [applySteps, setApplySteps] = useState('[{"id":"s1","kind":"tag_resource","target":"vm-1","payload":{"owner":"api"}}]');
  const [applyContext, setApplyContext] = useState('{}');
  const [applyAdapters, setApplyAdapters] = useState<any[]>([]);
  const [applyAdapter, setApplyAdapter] = useState('dry-run');
  const [applyToken, setApplyToken] = useState('');
  const [applyResult, setApplyResult] = useState<any>(null);
  const [providerCapabilities, setProviderCapabilities] = useState<any>(null);
  const [providerPlan, setProviderPlan] = useState<any>(null);
  const [providerRecords, setProviderRecords] = useState<any[]>([]);
  const [chainStatus, setChainStatus] = useState<any>(null);
  const [snapshotList, setSnapshotList] = useState<any[]>([]);
  const [snapshotName, setSnapshotName] = useState('manual');
  const [snapshotDetail, setSnapshotDetail] = useState<any>(null);
  const [driftResult, setDriftResult] = useState<any>(null);
  const [ownership, setOwnership] = useState<any>(null);
  const [ownershipCosts, setOwnershipCosts] = useState<any>(null);
  const [viewList, setViewList] = useState<any[]>([]);
  const [viewName, setViewName] = useState('aws');
  const [viewFilters, setViewFilters] = useState('{"provider":"AWS"}');
  const [viewResult, setViewResult] = useState<any>(null);
  const [driftRuleList, setDriftRuleList] = useState<any[]>([]);
  const [driftCheckResult, setDriftCheckResult] = useState<any>(null);
  const [bundleList, setBundleList] = useState<any[]>([]);
  const [bundleDetail, setBundleDetail] = useState<any>(null);
  const [bundleResult, setBundleResult] = useState<any>(null);
  const [attestationToken, setAttestationToken] = useState('');
  const [attestationResult, setAttestationResult] = useState<any>(null);
  const [evidencePack, setEvidencePack] = useState<any>(null);
  const [evidenceResult, setEvidenceResult] = useState<any>(null);
  const [trustKeys, setTrustKeys] = useState<any[]>([]);
  const [trustKeyKid, setTrustKeyKid] = useState('key-2026-01');
  const [trustKeyPem, setTrustKeyPem] = useState('');
  const [signatureToken, setSignatureToken] = useState('');
  const [signatureResult, setSignatureResult] = useState<any>(null);
  const [engineList, setEngineList] = useState<any[]>([]);
  const [engineName, setEngineName] = useState('opa-local');
  const [engineKind, setEngineKind] = useState('opa');
  const [engineEndpoint, setEngineEndpoint] = useState('http://127.0.0.1:8181/v1/data');
  const [engineResult, setEngineResult] = useState<any>(null);
  const [scheduleList, setScheduleList] = useState<any[]>([]);
  const [scheduleKind, setScheduleKind] = useState('drift_check');
  const [scheduleInterval, setScheduleInterval] = useState('3600');
  const [scheduleSinks, setScheduleSinks] = useState('log');
  const [scheduleThreshold, setScheduleThreshold] = useState('medium');
  const [scheduleRuns, setScheduleRuns] = useState<any[]>([]);
  const [schedulerStatus, setSchedulerStatus] = useState<any>(null);
  const [alertList, setAlertList] = useState<any[]>([]);
  const [graph, setGraph] = useState<any>(null);
  const [cycles, setCycles] = useState<any[]>([]);
  const [discoverySources, setDiscoverySources] = useState<any[]>([]);
  const [discoveryPlan, setDiscoveryPlan] = useState<any>(null);
  const [sourceName, setSourceName] = useState('aws-main');
  const [sourceKind, setSourceKind] = useState('aws');
  const [sourceAccount, setSourceAccount] = useState('');
  const [visibleViews, setVisibleViews] = useState<any[]>([]);
  const [shareName, setShareName] = useState('');
  const [shareVisibility, setShareVisibility] = useState('tenant');
  const [shareRoles, setShareRoles] = useState('');
  const [identityProviders, setIdentityProviders] = useState<any>(null);
  const [identityUsers, setIdentityUsers] = useState<any[]>([]);
  const [tenantRecords, setTenantRecords] = useState<any[]>([]);
  const [migrationPlan, setMigrationPlan] = useState<any>(null);
  const [persistenceStatus, setPersistenceStatus] = useState<any>(null);
  const [rbacPolicies, setRbacPolicies] = useState<any>(null);
  const [identityProvider, setIdentityProvider] = useState('');
  const [identityToken, setIdentityToken] = useState('');
  const [scimResource, setScimResource] = useState('{"userName":"alice","groups":["ops"]}');
  const [newTenant, setNewTenant] = useState('');
  const [retentionDays, setRetentionDays] = useState('30');
  const [identityResult, setIdentityResult] = useState<any>(null);
  const [msg, setMsg] = useState('');
  const [error, setError] = useState('');

  const can = (permission: string) => PERMISSIONS[role]?.includes(permission) || false;
  const notify = (message: string, isError = false) => { setMsg(message); setError(isError ? message : ''); };

  async function loadCore() {
    try {
      const [res, jobList, handlerList, workerStatus] = await Promise.all([
        api('/api/resources'),
        api('/api/jobs'),
        api('/api/handlers'),
        can('worker:status') ? api('/api/worker/status') : Promise.resolve(null)
      ]);
      setResources(res || []);
      setJobs(jobList || []);
      setHandlers(handlerList || []);
      setStatus(workerStatus || null);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadMetrics() {
    try { setMetrics(await apiText('/api/metrics')); setError(''); }
    catch (e: any) { notify(e.message, true); }
  }

  async function loadAudit() {
    try { setAudit(await api('/api/audit')); setError(''); }
    catch (e: any) { notify(e.message, true); }
  }

  async function loadFindings() {
    try {
      const [list, sourceList] = await Promise.all([api('/api/findings'), api('/api/inventory/sources')]);
      setFindings(list || []);
      setSources(sourceList || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function refreshInventory() {
    setRefreshing(true);
    try {
      const result = await api('/api/inventory/refresh', { method: 'POST' });
      notify(`Refreshed ${result.resources} resources · ${result.findings} findings`);
      await Promise.all([loadFindings(), loadCore()]);
    } catch (e: any) { notify(e.message, true); }
    finally { setRefreshing(false); }
  }

  async function loadQueryExamples() {
    try { setQueryExamples(await api('/api/query/examples')); setError(''); }
    catch (e: any) { notify(e.message, true); }
  }

  async function runQuery() {
    try {
      const result = await api('/api/query', {
        method: 'POST',
        body: JSON.stringify({ sql: querySql, limit: 200 })
      });
      setQueryResult(result);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadCosts() {
    try {
      const [summary, anomalyList, budgetList, recs] = await Promise.all([
        api('/api/costs/summary'),
        api('/api/costs/anomalies'),
        api('/api/budgets'),
        api('/api/rightsizing')
      ]);
      setCostSummary(summary);
      setAnomalies(anomalyList || []);
      setBudgets(budgetList || []);
      setRightsizing(recs || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function refreshRightsizing() {
    try {
      const result = await api('/api/rightsizing/refresh', { method: 'POST' });
      notify(`${result.count} recommendation${result.count === 1 ? '' : 's'} · $${result.summary.total_savings_usd}/mo savings`);
      await loadCosts();
    } catch (e: any) { notify(e.message, true); }
  }

  async function runEstimate() {
    try {
      const plan = JSON.parse(estimatePlan);
      setEstimateResult(await api('/api/costs/estimate', {
        method: 'POST',
        body: JSON.stringify({ plan })
      }));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadCostProof() {
    try {
      const [reports, studies] = await Promise.all([
        sdk.costReconciliations(),
        sdk.costCaseStudies()
      ]);
      setReconciliationList(reports || []);
      setCaseStudies(studies || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function runReconcile() {
    try {
      const rows = JSON.parse(focusRows || '[]');
      const report = await sdk.reconcileFocus({
        rows,
        source: {
          name: 'gui-supplied-focus',
          period_start: focusPeriodStart,
          period_end: focusPeriodEnd
        },
        cost_basis: 'billed',
        threshold_pct: 10
      });
      setReconciliationResult(report);
      const gate = report.gate as Record<string, unknown> | undefined;
      notify(gate?.passed ? 'FOCUS reconciliation passed' : 'FOCUS reconciliation found variance');
      await loadCostProof();
    } catch (e: any) { notify(e.message, true); }
  }

  async function acceptRightsizing(recommendationId: string) {
    try {
      const result = await sdk.acceptRightsizing({
        recommendation_id: recommendationId,
        idempotency_key: `${tenant}:rightsizing:${recommendationId}`
      });
      notify('Acceptance plan created; approval and guarded apply are still required');
      setReconciliationResult(result);
    } catch (e: any) { notify(e.message, true); }
  }

  async function planPreview() {
    try {
      const resources = JSON.parse(previewResources || '[]');
      const result = await sdk.planPreview({
        name: `preview-${Date.now()}`,
        resources,
        idempotency_key: `${tenant}:preview:${resources.length}:${previewResources.length}`,
        max_monthly_usd: Number(previewBudget),
        ttl_seconds: 600
      });
      setPreviewResult(result);
      notify('Preview plan created with guardrails; no provider action was taken');
    } catch (e: any) { notify(e.message, true); }
  }

  async function verifyPreview() {
    try {
      const proofId = previewResult?.proof?.id;
      if (!proofId) throw new Error('Create a preview plan first');
      const states = JSON.parse(previewStates || '{}');
      setPreviewResult(await sdk.verifyPreview({ proof_id: proofId, observed_states: states }));
    } catch (e: any) { notify(e.message, true); }
  }

  async function publishCaseStudy(reconciliationId: string) {
    try {
      const assumptions = JSON.parse(caseAssumptions || '[]');
      await sdk.publishCaseStudy({ reconciliation_id: reconciliationId, assumptions });
      notify('Case study generated from the selected real export');
      await loadCostProof();
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadIdentity() {
    try {
      const [providers, users, status, plan, policies] = await Promise.all([
        sdk.identityProviders(),
        sdk.identityUsers(),
        sdk.persistenceStatus(),
        sdk.postgresMigrationPlan(),
        sdk.rbacPolicies()
      ]);
      setIdentityProviders(providers);
      setIdentityUsers(users || []);
      setPersistenceStatus(status);
      setMigrationPlan(plan);
      setRbacPolicies(policies);
      const names = (providers.providers || []) as any[];
      if (!identityProvider && names.length) setIdentityProvider(names[0].name || '');
      if (can('tenant:read')) setTenantRecords(await sdk.tenants());
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function verifyFederatedToken() {
    try {
      if (!identityProvider) throw new Error('Configure an identity provider first');
      setIdentityResult(await sdk.identityVerify(identityProvider, identityToken));
      notify('Token verified and mapped with explicit group/tenant rules');
    } catch (e: any) { notify(e.message, true); }
  }

  async function provisionUser() {
    try {
      const resource = JSON.parse(scimResource);
      setIdentityResult(await sdk.provisionScim(identityProvider, resource, tenant));
      notify('SCIM-like record provisioned; no IdP was contacted');
      await loadIdentity();
    } catch (e: any) { notify(e.message, true); }
  }

  async function createTenantRecord() {
    try {
      await sdk.createTenant(newTenant, { source: 'gui' });
      setNewTenant('');
      notify('Tenant record created');
      await loadIdentity();
    } catch (e: any) { notify(e.message, true); }
  }

  async function toggleTenant(name: string, enabled: boolean) {
    try {
      await sdk.setTenantState(name, enabled);
      notify(`Tenant ${name} ${enabled ? 'enabled' : 'disabled'}`);
      await loadIdentity();
    } catch (e: any) { notify(e.message, true); }
  }

  async function exportTenantRecord(name: string) {
    try {
      const result = await sdk.exportTenant(name);
      setIdentityResult(result);
      notify(`Archived export for ${name}`);
    } catch (e: any) { notify(e.message, true); }
  }

  async function exportCostProofData() {
    try { setIdentityResult(await sdk.exportCostProof()); notify('Cost-proof export generated'); }
    catch (e: any) { notify(e.message, true); }
  }

  async function applyRetention() {
    try {
      setIdentityResult(await sdk.applyCostProofRetention(Number(retentionDays)));
      notify('Explicit retention applied; no background cleanup runs');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadSelfService() {
    try {
      const [templateList, workflowList, adapterList] = await Promise.all([
        api('/api/catalog/templates'),
        api('/api/workflows'),
        api('/api/integrations')
      ]);
      setTemplates(templateList || []);
      setWorkflowList(workflowList || []);
      setIntegrations(adapterList || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function requestEnvironment(create: boolean) {
    try {
      const inputs = JSON.parse(templateInputs || '{}');
      const result = await api('/api/catalog/request', {
        method: 'POST',
        body: JSON.stringify({
          template_name: templateName,
          inputs,
          active_environments: activeEnvironments,
          create_workflow: create && can('job:create')
        })
      });
      setEnvironmentResult(result);
      if (result.workflow_id) {
        setWorkflowId(result.workflow_id);
        await loadWorkflow(result.workflow_id);
      }
      notify(
        result.allowed
          ? result.workflow_id ? `Workflow ${result.workflow_id} created` : 'Environment plan ready'
          : `Quota denied: ${result.reason}`,
        !result.allowed
      );
      await loadSelfService();
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadWorkflow(id: string = workflowId) {
    if (!id) { notify('Select a workflow first', true); return; }
    try {
      const encoded = encodeURIComponent(id);
      const [detail, summary] = await Promise.all([
        api(`/api/workflows/${encoded}`),
        api(`/api/workflows/${encoded}/status`)
      ]);
      setWorkflowDetail(detail);
      setWorkflowSummary(summary);
      setWorkflowId(id);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function approveSelected(stepId: string) {
    try {
      const result = await api(`/api/workflows/${encodeURIComponent(workflowId)}/approve`, {
        method: 'POST',
        body: JSON.stringify({ step_id: stepId, approver: role })
      });
      setWorkflowDetail(result);
      notify(`Approved ${stepId}`);
      await loadWorkflow(workflowId);
    } catch (e: any) { notify(e.message, true); }
  }

  async function runWorkflow(mode: 'preview' | 'live' | 'admin') {
    if (!workflowId) { notify('Select a workflow first', true); return; }
    try {
      const result = await api(`/api/workflows/${encodeURIComponent(workflowId)}/execute`, {
        method: 'POST',
        body: JSON.stringify({ dry_run: mode === 'preview', approved: mode === 'admin' })
      });
      setWorkflowDetail(result);
      notify(`Workflow ${result.status}`);
      await loadWorkflow(workflowId);
    } catch (e: any) { notify(e.message, true); }
  }

  async function generateIntegration() {
    try {
      const spec = JSON.parse(integrationSpec || '{}');
      const result = await api('/api/integrations/generate', {
        method: 'POST',
        body: JSON.stringify({ kind: integrationKind, spec })
      });
      setIntegrationResult(result);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function exportAuditCsv() {
    try {
      const csv = await apiText('/api/audit/export?format=csv');
      const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = `peacloud-audit-${tenant}.csv`;
      link.click();
      URL.revokeObjectURL(url);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadAgent() {
    try {
      const [tools, books, plugins, modes] = await Promise.all([
        api('/api/mcp/tools'),
        api('/api/runbooks'),
        api('/api/marketplace'),
        api('/api/deployment-modes')
      ]);
      setMcpTools(tools || []);
      setRunbookList(books || []);
      setPluginList(plugins || []);
      setModeList(modes || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function askAgent() {
    try {
      setAgentAnswer(await api('/api/ask', {
        method: 'POST',
        body: JSON.stringify({ question: agentQuestion })
      }));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function callMcpTool() {
    try {
      const args = JSON.parse(mcpArguments || '{}');
      const selected = mcpTools.find((tool) => tool.name === mcpTool);
      let approvalToken: string | undefined;
      if (selected && !selected.read_only && can('job:create')) {
        const approval = await api('/api/mcp/approvals', {
          method: 'POST',
          body: JSON.stringify({ tool: mcpTool, arguments: args })
        });
        approvalToken = approval.token;
      }
      const result = await api('/api/mcp/call', {
        method: 'POST',
        body: JSON.stringify({
          tool: mcpTool,
          arguments: args,
          approval_token: approvalToken
        })
      });
      setMcpResult(result);
      notify(`Called ${mcpTool}${approvalToken ? ' with approval' : ''}`);
      await loadAgent();
    } catch (e: any) { notify(e.message, true); }
  }

  async function proposeRunbook() {
    try {
      const evidence = JSON.parse(proposalEvidence || '{}');
      setProposal(await api('/api/runbooks/propose', {
        method: 'POST',
        body: JSON.stringify({ evidence })
      }));
      notify('Remediation plan proposed (not executed)');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadIntelligence() {
    try {
      const [statusView, sourcesView, evalView] = await Promise.all([
        sdk.intelligenceStatus(),
        sdk.intelligenceSources(),
        can('audit:read') ? sdk.intelligenceEval() : Promise.resolve(null)
      ]);
      setIntelligenceStatus(statusView);
      setIntelligenceSources(sourcesView || []);
      setIntelligenceEval(evalView);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function askIntelligence() {
    try {
      setIntelligenceAnswer(await sdk.intelligenceQuery(intelligenceQuestion));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function runIntelligenceEval() {
    try {
      setIntelligenceEval(await sdk.runIntelligenceEval());
      notify('Offline governance evaluation completed');
    } catch (e: any) { notify(e.message, true); }
  }

  async function proposeIntelligence() {
    try {
      const steps = JSON.parse(intelligenceSteps || '[]');
      const name = 'intelligence-tag-proposal';
      const args = { name, steps, context: {}, question_hash: null };
      let approvalToken: string | undefined;
      if (can('job:create')) {
        const approval = await api('/api/mcp/approvals', {
          method: 'POST',
          body: JSON.stringify({ tool: 'intelligence_propose', arguments: args })
        });
        approvalToken = approval.token;
      }
      setIntelligenceProposal(await sdk.intelligenceProposal(
        name, steps, {}, undefined, approvalToken
      ));
      notify('Intelligence proposal planned (never executed)');
      await loadIntelligence();
    } catch (e: any) { notify(e.message, true); }
  }

  async function createInstallPlan(name: string) {
    try {
      setInstallPlan(await api('/api/marketplace/install-plan', {
        method: 'POST',
        body: JSON.stringify({ name })
      }));
      notify('Offline install plan created');
    } catch (e: any) { notify(e.message, true); }
  }

  async function renderMode(name: string) {
    try {
      setModeName(name);
      setModeDetail(await api(`/api/deployment-modes/${encodeURIComponent(name)}`));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadSbom() {
    try {
      setSbom(await api('/api/sbom'));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadApply() {
    try {
      const [plans, adapters] = await Promise.all([
        api('/api/apply/plans'),
        api('/api/apply/adapters')
      ]);
      setApplyPlans(plans || []);
      setApplyAdapters(adapters || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadProviderApply() {
    try {
      const [capabilities, plan, records] = await Promise.all([
        sdk.providerCapabilities(),
        sdk.providerCredentialPlan(),
        sdk.providerApplyRecords()
      ]);
      setProviderCapabilities(capabilities);
      setProviderPlan(plan);
      setProviderRecords(records || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function registerProviderAdapters() {
    try {
      await sdk.registerProviderAdapters();
      notify('Guarded provider adapters registered; execute still requires all gates');
      await loadApply();
    } catch (e: any) { notify(e.message, true); }
  }

  async function createApplyPlan() {
    try {
      const steps = JSON.parse(applySteps || '[]');
      const context = JSON.parse(applyContext || '{}');
      const plan = await api('/api/apply/plans', {
        method: 'POST',
        body: JSON.stringify({ name: applyName, steps, context })
      });
      setApplyResult(plan);
      notify(`Created plan ${plan.id} (planned, not executed)`);
      await loadApply();
    } catch (e: any) { notify(e.message, true); }
  }

  async function requestApplyApproval(planId: string) {
    try {
      const approval = await api('/api/apply/approvals', {
        method: 'POST',
        body: JSON.stringify({ plan_id: planId })
      });
      setApplyToken(approval.token);
      notify('Approval token issued for this exact plan');
    } catch (e: any) { notify(e.message, true); }
  }

  async function confirmApplyPlan(planId: string) {
    try {
      const plan = await api(`/api/apply/plans/${encodeURIComponent(planId)}/approve`, {
        method: 'POST',
        body: JSON.stringify({ approval_token: applyToken, confirm: true })
      });
      setApplyResult(plan);
      notify(`Approved plan ${planId}`);
      await loadApply();
    } catch (e: any) { notify(e.message, true); }
  }

  async function executeApplyPlan(planId: string) {
    try {
      const result = await api(`/api/apply/plans/${encodeURIComponent(planId)}/execute`, {
        method: 'POST',
        body: JSON.stringify({ adapter: applyAdapter })
      });
      setApplyResult(result);
      notify(`Execution finished: ${result.status}`);
      await loadApply();
    } catch (e: any) { notify(e.message, true); }
  }

  async function verifyChain() {
    try {
      setChainStatus(await api('/api/audit/chain/verify', { method: 'POST', body: '{}' }));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadDrift() {
    try {
      const [snapshots, views] = await Promise.all([
        api('/api/snapshots'),
        api('/api/views')
      ]);
      setSnapshotList(snapshots || []);
      setViewList(views || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function createSnapshot() {
    try {
      const snapshot = await api('/api/snapshots', {
        method: 'POST',
        body: JSON.stringify({ name: snapshotName })
      });
      setSnapshotDetail(snapshot);
      notify(`Snapshot ${snapshot.id} created (local, point-in-time)`);
      await loadDrift();
    } catch (e: any) { notify(e.message, true); }
  }

  async function showSnapshot(id: string) {
    try { setSnapshotDetail(await api(`/api/snapshots/${encodeURIComponent(id)}`)); }
    catch (e: any) { notify(e.message, true); }
  }

  async function diffSnapshots() {
    try {
      setDriftResult(await api('/api/snapshots/diff-latest'));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadOwnership() {
    try {
      const [map, costs] = await Promise.all([
        api('/api/ownership'),
        api('/api/ownership/costs')
      ]);
      setOwnership(map);
      setOwnershipCosts(costs);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function saveView() {
    try {
      const filters = JSON.parse(viewFilters || '{}');
      const view = await api('/api/views', {
        method: 'POST',
        body: JSON.stringify({ name: viewName, filters })
      });
      setViewResult(view);
      notify(`View ${viewName} saved`);
      await loadDrift();
    } catch (e: any) { notify(e.message, true); }
  }

  async function runView(name: string) {
    try { setViewResult(await api(`/api/views/${encodeURIComponent(name)}/run`)); }
    catch (e: any) { notify(e.message, true); }
  }

  async function deleteView(name: string) {
    try {
      await api(`/api/views/${encodeURIComponent(name)}`, { method: 'DELETE' });
      notify(`View ${name} deleted`);
      await loadDrift();
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadPolicy() {
    try {
      const [rules, bundles, engines] = await Promise.all([
        api('/api/drift-rules'),
        api('/api/policy-bundles'),
        sdk.policyEngines()
      ]);
      setDriftRuleList(rules || []);
      setBundleList(bundles || []);
      setEngineList(engines || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadTrust() {
    try {
      setTrustKeys(await sdk.trustKeys());
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function registerTrustKey() {
    try {
      if (!trustKeyPem.trim()) throw new Error('Paste a public key PEM first');
      await sdk.registerTrustKey({ kid: trustKeyKid, public_key_pem: trustKeyPem });
      notify('Public verification key registered');
      setTrustKeyPem('');
      await loadTrust();
    } catch (e: any) { notify(e.message, true); }
  }

  async function verifySignature(name: string) {
    try {
      const token = JSON.parse(signatureToken);
      setSignatureResult(await sdk.verifyBundleSignature(name, token));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function applySignature(name: string) {
    try {
      const token = JSON.parse(signatureToken);
      setSignatureResult(await sdk.applyBundleSignature(name, token));
      notify('Signature applied; bundle trust is now signed');
      await loadPolicy();
    } catch (e: any) { notify(e.message, true); }
  }

  async function addEngine(enabled: boolean) {
    try {
      await sdk.registerPolicyEngine({
        name: engineName, kind: engineKind, endpoint: engineEndpoint, enabled
      });
      notify(`Engine registered${enabled ? ' and enabled explicitly' : ' (disabled)'}`);
      await loadPolicy();
    } catch (e: any) { notify(e.message, true); }
  }

  async function evaluateEngine(name: string) {
    try {
      setEngineResult(await sdk.evaluateWithEngine(name));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function checkDrift() {
    try {
      setDriftCheckResult(await api('/api/drift/check', { method: 'POST', body: '{}' }));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function evaluateBundle(name: string) {
    try {
      setBundleResult(await api(`/api/policy-bundles/${encodeURIComponent(name)}/evaluate`, {
        method: 'POST', body: '{}'
      }));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function exportBundle(name: string) {
    try {
      setBundleDetail(await api(`/api/policy-bundles/${encodeURIComponent(name)}/export`));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function attestBundle(name: string) {
    try {
      const result = await api(`/api/policy-bundles/${encodeURIComponent(name)}/attest`, {
        method: 'POST', body: '{}'
      });
      setAttestationToken(JSON.stringify(result));
      setAttestationResult(null);
      notify(`Attestation issued for ${name} (local shared secret)`);
    } catch (e: any) { notify(e.message, true); }
  }

  async function verifyBundleAttestation(name: string) {
    try {
      const token = JSON.parse(attestationToken || '{}');
      setAttestationResult(await api(`/api/policy-bundles/${encodeURIComponent(name)}/verify-attestation`, {
        method: 'POST', body: JSON.stringify({ token })
      }));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function buildEvidencePack() {
    try {
      setEvidencePack(await api('/api/evidence/pack'));
      setEvidenceResult(null);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function verifyEvidencePack() {
    try {
      if (!evidencePack) throw new Error('Build an evidence pack first');
      setEvidenceResult(await api('/api/evidence/verify', {
        method: 'POST', body: JSON.stringify(evidencePack)
      }));
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadScheduling() {
    try {
      const [schedules, status, alerts] = await Promise.all([
        sdk.schedules(), sdk.schedulerStatus(), sdk.alerts()
      ]);
      setScheduleList(schedules || []);
      setSchedulerStatus(status);
      setAlertList(alerts || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function createSchedule() {
    try {
      await sdk.createSchedule({
        kind: scheduleKind as any,
        interval_seconds: Number(scheduleInterval),
        sinks: scheduleSinks.split(',').map((s) => s.trim()).filter(Boolean),
        severity_threshold: scheduleThreshold
      });
      notify('Schedule created (automation still requires start)');
      await loadScheduling();
    } catch (e: any) { notify(e.message, true); }
  }

  async function toggleSchedule(id: string, enabled: boolean) {
    try {
      await sdk.setScheduleEnabled(id, enabled);
      await loadScheduling();
    } catch (e: any) { notify(e.message, true); }
  }

  async function showScheduleRuns(id: string) {
    try { setScheduleRuns(await sdk.scheduleRuns(id)); }
    catch (e: any) { notify(e.message, true); }
  }

  async function schedulerAction(action: 'tick' | 'start' | 'stop') {
    try {
      if (action === 'tick') await sdk.schedulerTick();
      else if (action === 'start') await sdk.schedulerStart();
      else await sdk.schedulerStop();
      notify(`scheduler ${action} complete`);
      await loadScheduling();
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadContext() {
    try {
      const [graphData, cycleData, sources, planData, views] = await Promise.all([
        sdk.relationships(), sdk.relationshipCycles(), sdk.discoverySources(),
        sdk.discoveryPlan(), api<any[]>('/api/views')
      ]);
      setGraph(graphData);
      setCycles(cycleData || []);
      setDiscoverySources(sources || []);
      setDiscoveryPlan(planData);
      setVisibleViews(views || []);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function addDiscoverySource() {
    try {
      const input: Record<string, unknown> = { name: sourceName, kind: sourceKind };
      if (sourceKind === 'aws' && sourceAccount) input.account = sourceAccount;
      if (sourceKind === 'azure' && sourceAccount) input.subscription = sourceAccount;
      if (sourceKind === 'gcp' && sourceAccount) input.project = sourceAccount;
      if (sourceKind === 'kubernetes' && sourceAccount) input.context = sourceAccount;
      await sdk.createDiscoverySource(input);
      notify('Source configured (read-only plan; no provider queried)');
      await loadContext();
    } catch (e: any) { notify(e.message, true); }
  }

  async function shareSelectedView() {
    try {
      if (!shareName) throw new Error('Choose a view first');
      await sdk.shareView(shareName, {
        visibility: shareVisibility,
        shared_with: shareRoles.split(',').map((r) => r.trim()).filter(Boolean)
      });
      notify('View sharing updated');
      await loadContext();
    } catch (e: any) { notify(e.message, true); }
  }

  useEffect(() => {
    loadCore();
    loadTrust();
    if (can('metrics:read')) loadMetrics();
  }, [role, tenant, token]);

  async function enqueue(kind: string, priority: string, metadata: string) {
    try {
      let url = `/api/jobs/${kind}?max_attempts=3&idempotency_key=${encodeURIComponent(`${kind}-${Date.now()}`)}&priority=${encodeURIComponent(priority)}`;
      if (metadata.trim()) url += `&metadata=${encodeURIComponent(metadata)}`;
      await api(url, { method: 'POST' });
      notify(`Queued ${kind}`);
      loadCore();
    } catch (e: any) { notify(e.message, true); }
  }

  async function act(path: string, verb: string, success: string) {
    try { await api(path, { method: 'POST' }); notify(success); loadCore(); }
    catch (e: any) { notify(e.message, true); }
  }

  function updateRole(next: Role) {
    setRole(next); store.set('role', next);
  }
  function updateTenant(next: string) {
    setTenant(next); store.set('tenant', next);
  }
  function updateToken(next: string) {
    setToken(next); store.set('token', next);
  }

  const visibleNav = NAV.filter(([, , permission]) => permission === 'overview' || can(permission));

  return (
    <div className="shell">
      <aside>
        <div className="brand"><Cloud />PeaCloud <small>v0.34.0</small></div>
        {visibleNav.map(([name, Icon]: any) => (
          <button key={name} className={page === name ? 'on' : ''} onClick={() => setPage(name)}>
            <Icon size={18} />{name}
          </button>
        ))}
        <div className="aside-foot">
          <ShieldCheck size={14} /> {token ? 'JWT mode' : 'Dev header mode'}
        </div>
      </aside>

      <main>
        <header>
          <div>
            <h1>{page}</h1>
            <p>Multi-cloud operations and resilient job processing</p>
          </div>
          <div className="controls">
            <label>Role
              <select value={role} onChange={(e) => updateRole(e.target.value as Role)}>
                {ROLES.map((r) => <option key={r}>{r}</option>)}
              </select>
            </label>
            <label>Tenant
              <input value={tenant} onChange={(e) => updateTenant(e.target.value)} aria-label="Tenant" />
            </label>
          </div>
        </header>

        {msg && <div className={error ? 'msg error' : 'msg'}>{msg}</div>}

        {page === 'Dashboard' && (
          <div className="cards">
            <article><span>Resources</span><b>{resources.length}</b></article>
            <article><span>Running</span><b>{resources.filter((x) => x.state === 'running').length}</b></article>
            <article><span>Queued jobs</span><b>{jobs.filter((x) => x.status === 'queued').length}</b></article>
            <article><span>Dead letters</span><b>{jobs.filter((x) => x.status === 'dead_letter').length}</b></article>
          </div>
        )}

        {page === 'Inventory' && (
          <section>
            <div className="title"><h2>Resource inventory</h2><button onClick={loadCore}><RefreshCw size={15} /> Refresh</button></div>
            {resources.length === 0 && <p className="empty">No resources for tenant “{tenant}”.</p>}
            {resources.map((resource) => (
              <div className="row" key={resource.id}>
                <span>{resource.name}</span>
                <span><i className={resource.state}>{resource.state}</i></span>
                <span>{resource.provider}</span>
                <span>{resource.type}</span>
                <span>{resource.region}</span>
              </div>
            ))}
          </section>
        )}

        {page === 'Findings' && (
          <section>
            <div className="title">
              <h2>Policy findings</h2>
              <span className="actions">
                <button onClick={loadFindings}><RefreshCw size={15} /> Load</button>
                {can('job:create') && <button onClick={refreshInventory} disabled={refreshing}><RefreshCw size={15} /> {refreshing ? 'Refreshing…' : 'Refresh inventory'}</button>}
              </span>
            </div>
            <p className="hint">{sources.length} inventory source{sources.length === 1 ? '' : 's'} configured · {findings.length} finding{findings.length === 1 ? '' : 's'} for “{tenant}”. Proposed actions always require approval.</p>
            {!findings.length && <p className="empty">No findings. Refresh inventory to evaluate policies.</p>}
            <table className="data-table">
              <thead><tr><th>Severity</th><th>Rule</th><th>Resource</th><th>Message</th><th>Proposed action</th></tr></thead>
              <tbody>
                {findings.map((finding) => (
                  <tr key={finding.id}>
                    <td><i className={`severity ${finding.severity}`}>{finding.severity}</i></td>
                    <td>{finding.rule}</td>
                    <td>{finding.resource_name}</td>
                    <td>{finding.message}</td>
                    <td className="details">{finding.proposed_action ? JSON.stringify(finding.proposed_action) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}

        {page === 'Cost' && (
          <section>
            <div className="title">
              <h2>Cost &amp; utilization</h2>
              <span className="actions">
                <button onClick={loadCosts}><RefreshCw size={15} /> Load</button>
                {can('job:create') && <button onClick={refreshRightsizing}><Sparkles size={15} /> Re-evaluate savings</button>}
              </span>
            </div>
            {costSummary ? (
              <div className="cost-cards">
                <div className="cost-card"><span>Spent ({costSummary.period_days}d)</span><b>${costSummary.total_effective}</b></div>
                <div className="cost-card"><span>Daily average</span><b>${costSummary.daily_average}</b></div>
                <div className="cost-card"><span>Monthly run rate</span><b>${costSummary.run_rate_monthly}</b></div>
                <div className="cost-card"><span>Currency</span><b>{costSummary.currency}</b></div>
              </div>
            ) : <p className="empty">No cost data yet. Load to generate a demo FOCUS snapshot.</p>}

            <h3>Budgets</h3>
            {!budgets.length && <p className="empty">No budgets configured. Set PEACLOUD_BUDGETS to add them.</p>}
            <table className="data-table">
              <thead><tr><th>Name</th><th>Scope</th><th>Spent</th><th>Limit</th><th>Used</th><th>Status</th></tr></thead>
              <tbody>
                {budgets.map((budget) => (
                  <tr key={budget.name}>
                    <td>{budget.name}</td>
                    <td>{Object.keys(budget.scope || {}).length ? JSON.stringify(budget.scope) : 'all'}</td>
                    <td>${budget.spent}</td><td>${budget.limit}</td><td>{budget.percent}%</td>
                    <td><i className={`severity ${budget.status}`}>{budget.status}</i></td>
                  </tr>
                ))}
              </tbody>
            </table>

            <h3>Anomalies</h3>
            {!anomalies.length && <p className="empty">No cost anomalies detected.</p>}
            <table className="data-table">
              <thead><tr><th>Resource</th><th>Date</th><th>Actual</th><th>Expected</th><th>Delta</th><th>Severity</th></tr></thead>
              <tbody>
                {anomalies.map((item) => (
                  <tr key={item.id}>
                    <td>{item.resource_id}</td><td>{item.date}</td><td>${item.actual}</td>
                    <td>${item.expected}</td><td>{item.delta_pct}%</td>
                    <td><i className={`severity ${item.severity}`}>{item.severity}</i></td>
                  </tr>
                ))}
              </tbody>
            </table>

            <h3>Rightsizing opportunities</h3>
            {!rightsizing.length && <p className="empty">No savings recommendations for this tenant.</p>}
            <table className="data-table">
              <thead><tr><th>Rule</th><th>Resource</th><th>Current</th><th>Projected</th><th>Savings/mo</th><th>Proposed</th><th>Accept</th></tr></thead>
              <tbody>
                {rightsizing.map((item) => (
                  <tr key={item.id}>
                    <td><i className={`severity ${item.severity}`}>{item.rule}</i></td>
                    <td>{item.resource_name}</td><td>${item.current_monthly_usd}</td>
                    <td>${item.projected_monthly_usd}</td><td>${item.savings_usd}</td>
                    <td className="details">{item.proposed_action?.action || '—'}</td>
                    <td>
                      {can('job:create') && item.provider?.toLowerCase() === 'aws' && (
                        <button onClick={() => acceptRightsizing(item.id)}>Accept</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>

            <h3>Cost proof</h3>
            <p className="hint">Numbers come only from FOCUS rows you supply. Nothing here invents savings or contacts a cloud API. Acceptance creates a change plan only; approval and guarded apply remain separate.</p>
            <div className="actions">
              <button onClick={loadCostProof}><RefreshCw size={15} /> Load proof data</button>
              <button onClick={runReconcile} disabled={!focusRows || focusRows === '[]'}>Reconcile FOCUS rows</button>
            </div>
            <textarea className="sql-input" value={focusRows} onChange={(e) => setFocusRows(e.target.value)} rows={4} spellCheck={false} aria-label="FOCUS rows JSON" placeholder="Paste real FOCUS rows as JSON, e.g. [{&quot;BillingDate&quot;:&quot;...&quot;,&quot;ResourceId&quot;:&quot;...&quot;,&quot;BilledCost&quot;:&quot;...&quot;}]" />
            <div className="enqueue-row">
              <label>Period start <input type="date" value={focusPeriodStart} onChange={(e) => setFocusPeriodStart(e.target.value)} /></label>
              <label>Period end <input type="date" value={focusPeriodEnd} onChange={(e) => setFocusPeriodEnd(e.target.value)} /></label>
            </div>
            {reconciliationResult && (
              <pre className="details">{JSON.stringify({
                id: reconciliationResult.id,
                gate: reconciliationResult.gate,
                totals: reconciliationResult.totals,
                evidence: reconciliationResult.evidence,
                plan: reconciliationResult.plan
              }, null, 2)}</pre>
            )}
            {reconciliationList.length > 0 && (
              <table className="data-table">
                <thead><tr><th>Report</th><th>Actual</th><th>Expected</th><th>Variance</th><th>Case study</th></tr></thead>
                <tbody>
                  {reconciliationList.map((report) => (
                    <tr key={report.id}>
                      <td>{report.id.slice(0, 12)}</td>
                      <td>${report.totals?.actual_usd}</td>
                      <td>${report.totals?.expected_usd}</td>
                      <td>{report.totals?.variance_pct}%</td>
                      <td>
                        {can('job:create') && (
                          <button onClick={() => publishCaseStudy(report.id)}>Publish</button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {caseStudies.length > 0 && (
              <pre className="details">{JSON.stringify(caseStudies, null, 2)}</pre>
            )}
            <textarea className="sql-input" value={caseAssumptions} onChange={(e) => setCaseAssumptions(e.target.value)} rows={2} spellCheck={false} aria-label="Case study assumptions JSON" />

            <h3>Preview delivery proof</h3>
            <p className="hint">Preview plans allow only guarded Phase 13 actions. Teardown means stopped or absent resources; delete is not supported. Delivery must complete within 600 seconds.</p>
            <textarea className="sql-input" value={previewResources} onChange={(e) => setPreviewResources(e.target.value)} rows={3} spellCheck={false} aria-label="Preview resources JSON" />
            <div className="enqueue-row">
              <label>Max monthly USD <input type="number" value={previewBudget} onChange={(e) => setPreviewBudget(e.target.value)} min="1" /></label>
              {can('job:create') && <button onClick={planPreview}>Plan preview</button>}
            </div>
            {previewResult && <pre className="details">{JSON.stringify(previewResult, null, 2)}</pre>}
            <textarea className="sql-input" value={previewStates} onChange={(e) => setPreviewStates(e.target.value)} rows={2} spellCheck={false} aria-label="Observed resource states JSON" />
            {can('job:create') && <button onClick={verifyPreview} disabled={!previewResult?.proof?.id}>Verify teardown</button>}

            <h3>CI / plan estimate</h3>
            <p className="hint">Paste an Infracost breakdown or a PeaCloud resource list. Estimates never apply a plan.</p>
            <textarea className="sql-input" value={estimatePlan} onChange={(e) => setEstimatePlan(e.target.value)} rows={5} spellCheck={false} aria-label="Cost plan JSON" />
            <div className="actions"><button onClick={runEstimate}><TrendingUp size={15} /> Estimate</button></div>
            {estimateResult && (
              <div className="query-result">
                <p className="hint">
                  Plan: ${estimateResult.plan?.monthly_usd ?? 0}/mo · Resources: ${estimateResult.resources.monthly_usd}/mo ·
                  Approval: {estimateResult.approval.requires_approval ? 'required' : 'auto'}
                </p>
                <pre className="details">{JSON.stringify(estimateResult.plan || estimateResult.resources, null, 2)}</pre>
              </div>
            )}
          </section>
        )}

        {page === 'Self-service' && (
          <section>
            <div className="title">
              <h2>Self-service platform</h2>
              <span className="actions">
                <button onClick={loadSelfService}><RefreshCw size={15} /> Load</button>
                {can('audit:read') && <button onClick={exportAuditCsv}><Download size={15} /> Export audit CSV</button>}
              </span>
            </div>
            <p className="hint">Plans only: templates render approval-gated workflows. PeaCloud never provisions infrastructure or executes provider writes from this page.</p>

            <h3>Catalog templates</h3>
            <div className="cost-cards">
              {templates.map((template) => (
                <div className="cost-card" key={template.name}>
                  <span>{template.name}</span>
                  <b>${template.estimated_monthly_usd}/mo</b>
                  <p className="hint">{template.description}</p>
                </div>
              ))}
              {!templates.length && <p className="empty">No catalog templates loaded.</p>}
            </div>
            <textarea className="sql-input" value={templateInputs} onChange={(e) => setTemplateInputs(e.target.value)} rows={3} spellCheck={false} aria-label="Template input JSON" />
            <div className="enqueue-row">
              <select aria-label="Template" value={templateName} onChange={(e) => setTemplateName(e.target.value)}>
                {templates.map((template) => <option key={template.name} value={template.name}>{template.name}</option>)}
              </select>
              <input type="number" min={0} value={activeEnvironments} onChange={(e) => setActiveEnvironments(Number(e.target.value) || 0)} aria-label="Active environments" />
              <button onClick={() => requestEnvironment(false)}><Sparkles size={15} /> Preview plan</button>
              {can('job:create') && <button onClick={() => requestEnvironment(true)}><Workflow size={15} /> Create workflow</button>}
            </div>
            {environmentResult && (
              <div className="query-result">
                <p className="hint">Allowed: {String(environmentResult.allowed)} · {environmentResult.reason}</p>
                <pre className="details">{JSON.stringify(environmentResult, null, 2)}</pre>
              </div>
            )}

            <h3>Workflows</h3>
            {!workflowList.length && <p className="empty">No workflows for this tenant. Create one from a template above.</p>}
            <table className="data-table">
              <thead><tr><th>ID</th><th>Name</th><th>Status</th><th>Created</th><th></th></tr></thead>
              <tbody>
                {workflowList.map((workflow) => (
                  <tr key={workflow.id}>
                    <td className="details">{workflow.id}</td>
                    <td>{workflow.name}</td>
                    <td><i className="severity info">{workflow.status}</i></td>
                    <td>{new Date(workflow.created_at * 1000).toLocaleString()}</td>
                    <td><button onClick={() => loadWorkflow(workflow.id)}>Open</button></td>
                  </tr>
                ))}
              </tbody>
            </table>

            {workflowDetail && (
              <div className="query-result">
                <div className="title">
                  <h3>{workflowDetail.name} · {workflowDetail.id}</h3>
                  <i className="severity info">{workflowDetail.status}</i>
                </div>
                <p className="hint">
                  {workflowSummary?.steps_completed ?? 0}/{workflowSummary?.steps_total ?? 0} completed ·
                  {workflowSummary?.steps_awaiting ?? 0} awaiting approval ·
                  {workflowSummary?.steps_pending ?? 0} pending
                </p>
                <table className="data-table">
                  <thead><tr><th>Step</th><th>Kind</th><th>Gate</th><th>Result</th><th></th></tr></thead>
                  <tbody>
                    {workflowDetail.steps.map((step: any) => {
                      const result = workflowDetail.results?.[step.id];
                      const approved = Boolean(workflowDetail.approvals?.[step.id]);
                      return (
                        <tr key={step.id}>
                          <td>{step.id}</td>
                          <td>{step.kind}</td>
                          <td>{step.approval_required ? (approved ? 'approved' : 'required') : '—'}</td>
                          <td className="details">{result ? (result.status || result.error || 'recorded') : 'pending'}</td>
                          <td>
                            {step.approval_required && !approved && can('job:create') && (
                              <button onClick={() => approveSelected(step.id)}>Approve</button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
                {can('job:create') && (
                  <div className="actions">
                    <button onClick={() => runWorkflow('preview')}><Play size={15} /> Dry run</button>
                    <button onClick={() => runWorkflow('live')}><Workflow size={15} /> Run (approvals enforced)</button>
                    {role === 'admin' && <button onClick={() => runWorkflow('admin')}>Admin bypass</button>}
                  </div>
                )}
              </div>
            )}

            <h3>CI / IaC generators</h3>
            <p className="hint">Generated files use plan → approval → queued apply. Only read-only IaC commands are generated.</p>
            <div className="cost-cards">
              {integrations.map((item) => (
                <div className="cost-card" key={item.name}>
                  <span>{item.name}</span>
                  <b>{INTEGRATION_GENERATORS.includes(item.name) ? 'Generator' : 'Reference'}</b>
                  <p className="hint">{item.capability}</p>
                </div>
              ))}
            </div>
            <textarea className="sql-input" value={integrationSpec} onChange={(e) => setIntegrationSpec(e.target.value)} rows={3} spellCheck={false} aria-label="Integration spec JSON" />
            <div className="enqueue-row">
              <select aria-label="Integration generator" value={integrationKind} onChange={(e) => setIntegrationKind(e.target.value)}>
                {INTEGRATION_GENERATORS.map((kind) => <option key={kind} value={kind}>{kind}</option>)}
              </select>
              <button onClick={generateIntegration}><TerminalSquare size={15} /> Generate</button>
            </div>
            {integrationResult && (
              <div className="query-result">
                <p className="hint">{integrationResult.kind}</p>
                <pre className="details">
                  {typeof integrationResult.result === 'string'
                    ? integrationResult.result
                    : JSON.stringify(integrationResult.result, null, 2)}
                </pre>
              </div>
            )}
          </section>
        )}

        {page === 'Agent' && (
          <section>
            <div className="title">
              <h2>Governed agent surface</h2>
              <button onClick={loadAgent}><RefreshCw size={15} /> Load</button>
            </div>
            <p className="hint">Deterministic and offline: no LLM, no network calls, no provider writes. MCP mutations only create planned workflows with an approval token.</p>

            <h3>Ask PeaCloud</h3>
            <div className="enqueue-row">
              <input value={agentQuestion} onChange={(e) => setAgentQuestion(e.target.value)} aria-label="Question" placeholder="Ask about inventory, cost, budgets or savings" />
              <button onClick={askAgent}><Bot size={15} /> Ask</button>
            </div>
            <div className="actions">
              {[
                'how many resources do we have?',
                'which resources are idle or wasteful?',
                'what did we spend by team?',
                'show cost anomalies',
                'what is our budget status?',
                'where can we save money?'
              ].map((question) => (
                <button key={question} onClick={() => setAgentQuestion(question)}>{question}</button>
              ))}
            </div>
            {agentAnswer && (
              <div className="query-result">
                <p className="hint">{agentAnswer.intent} · {agentAnswer.answer}</p>
                <pre className="details">{JSON.stringify(agentAnswer.data, null, 2)}</pre>
              </div>
            )}

            <h3>Governed intelligence</h3>
            <p className="hint">Local extractive retrieval over allowlisted documents. No external model, network call, autonomous action or provider write. Unsafe questions fall back to a safety refusal; unanswered questions use the deterministic agent.</p>
            <div className="actions">
              <button onClick={loadIntelligence}><RefreshCw size={15} /> Load status</button>
              {can('audit:read') && <button onClick={runIntelligenceEval}><ShieldCheck size={15} /> Run eval gate</button>}
            </div>
            {intelligenceStatus && (
              <pre className="details">{JSON.stringify({
                mode: intelligenceStatus.mode,
                model: intelligenceStatus.model,
                remote_model: intelligenceStatus.remote_model,
                autonomous: intelligenceStatus.autonomous,
                budget: intelligenceStatus.budget,
                tools: intelligenceStatus.tools,
                last_eval_passed: intelligenceStatus.last_eval?.passed ?? null
              }, null, 2)}</pre>
            )}
            <table className="data-table">
              <thead><tr><th>Source</th><th>Tenant</th><th>Status</th><th>Chunks</th><th>Checksum</th></tr></thead>
              <tbody>
                {intelligenceSources.map((source) => (
                  <tr key={source.name}>
                    <td>{source.name}</td><td>{source.tenant}</td><td>{source.status}</td>
                    <td>{source.chunks}</td><td className="details">{String(source.checksum || '').slice(0, 12)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="enqueue-row">
              <input value={intelligenceQuestion} onChange={(e) => setIntelligenceQuestion(e.target.value)} aria-label="Intelligence question" placeholder="Ask about an allowlisted document" />
              <button onClick={askIntelligence}><Sparkles size={15} /> Retrieve</button>
            </div>
            {intelligenceAnswer && (
              <div className="query-result">
                <p className="hint">{intelligenceAnswer.intent} · fallback: {String(intelligenceAnswer.fallback)} · tokens: {intelligenceAnswer.token_estimate}</p>
                <p>{intelligenceAnswer.answer}</p>
                {intelligenceAnswer.citations?.length > 0 && (
                  <pre className="details">{JSON.stringify(intelligenceAnswer.citations, null, 2)}</pre>
                )}
              </div>
            )}
            {intelligenceEval && (
              <div className="query-result">
                <p className="hint">eval · passed: {String(intelligenceEval.passed)} · {intelligenceEval.passed_count}/{intelligenceEval.case_count} cases</p>
                <pre className="details">{JSON.stringify(intelligenceEval.cases, null, 2)}</pre>
              </div>
            )}
            {can('job:create') && (
              <>
                <h4>Approval-gated proposal</h4>
                <textarea className="sql-input" value={intelligenceSteps} onChange={(e) => setIntelligenceSteps(e.target.value)} rows={3} spellCheck={false} aria-label="Intelligence proposal steps JSON" />
                <div className="actions"><button onClick={proposeIntelligence}><Play size={15} /> Plan proposal (never execute)</button></div>
              </>
            )}
            {intelligenceProposal && <pre className="details">{JSON.stringify(intelligenceProposal, null, 2)}</pre>}

            <h3>MCP tools</h3>
            <table className="data-table">
              <thead><tr><th>Tool</th><th>Permission</th><th>Access</th><th>Description</th><th></th></tr></thead>
              <tbody>
                {mcpTools.map((tool) => (
                  <tr key={tool.name}>
                    <td>{tool.name}</td>
                    <td>{tool.permission}</td>
                    <td>{tool.read_only ? 'read-only' : 'approval-gated'}</td>
                    <td>{tool.description}</td>
                    <td><button onClick={() => setMcpTool(tool.name)}>Select</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
            <textarea className="sql-input" value={mcpArguments} onChange={(e) => setMcpArguments(e.target.value)} rows={3} spellCheck={false} aria-label="MCP tool arguments JSON" />
            <div className="actions">
              <button onClick={callMcpTool}>
                <Play size={15} /> Call {mcpTool}
                {mcpTools.find((tool) => tool.name === mcpTool)?.read_only ? '' : ' (with approval)'}
              </button>
            </div>
            {mcpResult && <pre className="details">{JSON.stringify(mcpResult, null, 2)}</pre>}

            <h3>Runbooks</h3>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Title</th><th>Severity</th><th>Savings/mo</th></tr></thead>
              <tbody>
                {runbookList.map((book) => (
                  <tr key={book.name}>
                    <td>{book.name}</td><td>{book.title}</td>
                    <td><i className={`severity ${book.severity}`}>{book.severity}</i></td>
                    <td>${book.estimated_monthly_usd}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <textarea className="sql-input" value={proposalEvidence} onChange={(e) => setProposalEvidence(e.target.value)} rows={3} spellCheck={false} aria-label="Runbook evidence JSON" />
            <div className="actions">
              {can('job:create') && <button onClick={proposeRunbook}><Sparkles size={15} /> Propose remediation</button>}
            </div>
            {proposal && (
              <div className="query-result">
                <p className="hint">{proposal.runbook.name} · approval required · executed: {String(proposal.executed)}</p>
                <pre className="details">{JSON.stringify(proposal, null, 2)}</pre>
              </div>
            )}

            <h3>Plugin marketplace</h3>
            <p className="hint">Manifest catalog only. Install plans are offline and never import plugin entrypoints.</p>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Version</th><th>Trust</th><th>Permissions</th><th></th></tr></thead>
              <tbody>
                {pluginList.map((plugin) => (
                  <tr key={plugin.name}>
                    <td>{plugin.name}</td><td>{plugin.version}</td><td>{plugin.trust}</td>
                    <td className="details">{(plugin.permissions || []).join(', ')}</td>
                    <td>{can('job:create') && <button onClick={() => createInstallPlan(plugin.name)}>Plan</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {installPlan && <pre className="details">{JSON.stringify(installPlan, null, 2)}</pre>}

            <h3>Deployment modes</h3>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Ready</th><th>Isolation</th><th>Notes</th><th></th></tr></thead>
              <tbody>
                {modeList.map((mode) => (
                  <tr key={mode.name}>
                    <td>{mode.name}</td>
                    <td>{String(mode.deployment_ready)}</td>
                    <td>{mode.tenant_isolation}</td>
                    <td className="details">{(mode.notes || []).join(' ')}</td>
                    <td><button onClick={() => renderMode(mode.name)}>Render</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {modeDetail && <pre className="details">{JSON.stringify(modeDetail, null, 2)}</pre>}

            <h3>SBOM</h3>
            <div className="actions"><button onClick={loadSbom}><Download size={15} /> Load SBOM</button></div>
            {sbom && (
              <div className="query-result">
                <p className="hint">{sbom.bomFormat} {sbom.specVersion} · {sbom.components.length} components</p>
                <pre className="details">{JSON.stringify(sbom.components.slice(0, 25), null, 2)}</pre>
              </div>
            )}
          </section>
        )}

        {page === 'Drift' && (
          <section>
            <div className="title">
              <h2>Drift and ownership</h2>
              <button onClick={loadDrift}><RefreshCw size={15} /> Load</button>
            </div>
            <p className="hint">Snapshots are explicit local copies of this tenant’s inventory. Diffs and views are read-only; nothing is polled or written to a provider.</p>

            <h3>Snapshots</h3>
            <div className="enqueue-row">
              <input value={snapshotName} onChange={(e) => setSnapshotName(e.target.value)} aria-label="Snapshot name" placeholder="Snapshot name" />
              <button onClick={createSnapshot}><Layers size={15} /> Create snapshot</button>
              <button onClick={diffSnapshots}><GitCompareArrows size={15} /> Diff latest</button>
            </div>
            <table className="data-table">
              <thead><tr><th>ID</th><th>Name</th><th>Created</th><th>Resources</th><th></th></tr></thead>
              <tbody>
                {snapshotList.map((snapshot) => (
                  <tr key={snapshot.id}>
                    <td className="details">{snapshot.id}</td>
                    <td>{snapshot.name}</td>
                    <td>{snapshot.created_at ? new Date(snapshot.created_at * 1000).toLocaleString() : '—'}</td>
                    <td>{snapshot.resource_count}</td>
                    <td><button onClick={() => showSnapshot(snapshot.id)}>View</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {snapshotDetail && <pre className="details">{JSON.stringify(snapshotDetail, null, 2)}</pre>}
            {driftResult && (
              <div className="query-result">
                <p className="hint">
                  Added {driftResult.summary.added} · Removed {driftResult.summary.removed} · Changed {driftResult.summary.changed} · Field changes {driftResult.summary.total_changes}
                </p>
                <pre className="details">{JSON.stringify(driftResult, null, 2)}</pre>
              </div>
            )}

            <h3>Ownership</h3>
            <div className="actions"><button onClick={loadOwnership}><Users size={15} /> Load ownership</button></div>
            {ownership && (
              <div className="query-result">
                <p className="hint">
                  {ownership.summary.total_resources} resources · {ownership.summary.assigned} assigned · {ownership.summary.unassigned} unassigned · {ownership.summary.owner_count} owners
                </p>
                <pre className="details">{JSON.stringify(ownership.owners, null, 2)}</pre>
              </div>
            )}
            {ownershipCosts && <pre className="details">{JSON.stringify(ownershipCosts, null, 2)}</pre>}

            <h3>Saved views</h3>
            <div className="enqueue-row">
              <input value={viewName} onChange={(e) => setViewName(e.target.value)} aria-label="View name" placeholder="View name" />
              <input value={viewFilters} onChange={(e) => setViewFilters(e.target.value)} aria-label="View filters JSON" placeholder='{"provider":"AWS"}' />
              {can('job:create') && <button onClick={saveView}>Save view</button>}
            </div>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Description</th><th>Filters</th><th></th></tr></thead>
              <tbody>
                {viewList.map((view) => (
                  <tr key={view.name}>
                    <td>{view.name}</td>
                    <td>{view.description || '—'}</td>
                    <td className="details">{JSON.stringify(view.filters)}</td>
                    <td className="actions">
                      <button onClick={() => runView(view.name)}>Run</button>
                      {can('job:create') && <button onClick={() => deleteView(view.name)}>Delete</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {viewResult && <pre className="details">{JSON.stringify(viewResult, null, 2)}</pre>}
          </section>
        )}

        {page === 'Policy' && (
          <section>
            <div className="title">
              <h2>Policy checks</h2>
              <button onClick={loadPolicy}><RefreshCw size={15} /> Load</button>
            </div>
            <p className="hint">Checks are explicit and read-only. Rules and bundles are deterministic; proposed actions are never executed. No background monitoring or provider writes.</p>

            <h3>Drift rules</h3>
            <div className="actions"><button onClick={checkDrift}><GitCompareArrows size={15} /> Run drift check</button></div>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Severity</th><th>Description</th><th>Enabled</th></tr></thead>
              <tbody>
                {driftRuleList.map((rule) => (
                  <tr key={rule.name}>
                    <td>{rule.name}</td>
                    <td>{rule.severity}</td>
                    <td>{rule.description}</td>
                    <td>{rule.enabled ? 'yes' : 'no'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {driftCheckResult && (
              <div className="query-result">
                <p className="hint">
                  {driftCheckResult.summary.findings} findings
                  {driftCheckResult.summary.by_severity && ` · ${JSON.stringify(driftCheckResult.summary.by_severity)}`}
                </p>
                <pre className="details">{JSON.stringify(driftCheckResult.findings, null, 2)}</pre>
              </div>
            )}

            <h3>Declarative policy bundles</h3>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Version</th><th>Trust</th><th>Rules</th><th></th></tr></thead>
              <tbody>
                {bundleList.map((bundle) => (
                  <tr key={bundle.name}>
                    <td>{bundle.name}</td>
                    <td>{bundle.version}</td>
                    <td>{bundle.trust}</td>
                    <td>{bundle.rules?.length ?? 0}</td>
                    <td className="actions">
                      <button onClick={() => evaluateBundle(bundle.name)}>Evaluate</button>
                      <button onClick={() => exportBundle(bundle.name)}>Export</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {bundleResult && (
              <div className="query-result">
                <p className="hint">{bundleResult.summary.findings} findings for {bundleResult.bundle}</p>
                <pre className="details">{JSON.stringify(bundleResult.findings, null, 2)}</pre>
              </div>
            )}
            {bundleDetail && <pre className="details">{JSON.stringify(bundleDetail, null, 2)}</pre>}

            <h3>Opt-in external engines</h3>
            <p className="hint">No engine binary ships with PeaCloud. Engines are disabled on registration and only contacted by an explicit evaluate call. This is not compliance monitoring.</p>
            <div className="enqueue-row">
              <input value={engineName} onChange={(e) => setEngineName(e.target.value)} aria-label="Engine name" placeholder="Engine name" />
              <select value={engineKind} onChange={(e) => setEngineKind(e.target.value)} aria-label="Engine kind">
                <option value="opa">opa</option>
                <option value="cedar">cedar</option>
                <option value="custodian">custodian</option>
              </select>
              <input value={engineEndpoint} onChange={(e) => setEngineEndpoint(e.target.value)} aria-label="Engine endpoint" placeholder="https:// or localhost http://" />
              {can('job:create') && <>
                <button onClick={() => addEngine(false)}>Register (disabled)</button>
                <button onClick={() => addEngine(true)}>Register + enable</button>
              </>}
            </div>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Kind</th><th>Endpoint</th><th>Enabled</th><th></th></tr></thead>
              <tbody>
                {engineList.map((engine) => (
                  <tr key={engine.name}>
                    <td>{engine.name}</td>
                    <td>{engine.kind}</td>
                    <td className="details">{engine.safe_endpoint || engine.endpoint}</td>
                    <td>{engine.enabled ? 'yes' : 'no'}</td>
                    <td className="actions">
                      {can('job:create') && <button onClick={() => evaluateEngine(engine.name)}>Evaluate</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {engineResult && <pre className="details">{JSON.stringify(engineResult, null, 2)}</pre>}
          </section>
        )}

        {page === 'Evidence' && (
          <section>
            <div className="title">
              <h2>Evidence and attestation</h2>
              <button onClick={buildEvidencePack}><FileCheck size={15} /> Build pack</button>
            </div>
            <p className="hint">Deployment-local HMAC attestation only — not a signed release, third-party signature or certification. Evidence packs are point-in-time JSON from this tenant’s local state; verification makes no provider calls.</p>

            <h3>Bundle attestation</h3>
            <table className="data-table">
              <thead><tr><th>Bundle</th><th>Trust</th><th></th></tr></thead>
              <tbody>
                {bundleList.map((bundle) => (
                  <tr key={bundle.name}>
                    <td>{bundle.name}</td>
                    <td>{bundle.trust}</td>
                    <td className="actions">
                      {can('job:create') && <button onClick={() => attestBundle(bundle.name)}>Attest</button>}
                      <button onClick={() => verifyBundleAttestation(bundle.name)}>Verify</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="enqueue-row">
              <input value={attestationToken} onChange={(e) => setAttestationToken(e.target.value)} aria-label="Attestation token JSON" placeholder="Paste attestation token JSON to verify" />
            </div>
            {attestationResult && <pre className="details">{JSON.stringify(attestationResult, null, 2)}</pre>}

            <h3>Evidence pack</h3>
            <div className="actions"><button onClick={verifyEvidencePack}>Verify pack</button></div>
            {evidencePack && (
              <div className="query-result">
                <p className="hint">
                  {evidencePack.format} · {evidencePack.tenant} · tier {evidencePack.attestation?.tier} · hash {evidencePack.content_hash}
                </p>
                <pre className="details">{JSON.stringify(evidencePack, null, 2)}</pre>
              </div>
            )}
            {evidenceResult && <pre className="details">{JSON.stringify(evidenceResult, null, 2)}</pre>}

            <h3>Public-key signed bundles</h3>
            <p className="hint">Ed25519 signatures on policy bundles only — not signed software releases, certificates or third-party endorsements. Private keys are never stored by PeaCloud. Verification is offline.</p>
            <div className="enqueue-row">
              <input value={trustKeyKid} onChange={(e) => setTrustKeyKid(e.target.value)} aria-label="Key id" placeholder="Key id" />
              <textarea value={trustKeyPem} onChange={(e) => setTrustKeyPem(e.target.value)} aria-label="Public key PEM" placeholder="-----BEGIN PUBLIC KEY-----" rows={2} />
              {can('job:create') && <button onClick={registerTrustKey}>Register key</button>}
            </div>
            <table className="data-table">
              <thead><tr><th>Kid</th><th>Status</th><th>Fingerprint</th><th>Source</th><th>Revoke</th></tr></thead>
              <tbody>
                {trustKeys.map((key) => (
                  <tr key={key.kid}>
                    <td>{key.kid}</td>
                    <td>{key.status}</td>
                    <td className="details">{key.fingerprint}</td>
                    <td>{key.source}</td>
                    <td>{can('job:create') && key.status === 'active' &&
                      <button onClick={async () => { await sdk.revokeTrustKey(key.kid); await loadTrust(); }}>Revoke</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="enqueue-row">
              <textarea value={signatureToken} onChange={(e) => setSignatureToken(e.target.value)} aria-label="Signature token" placeholder="Paste a JSON signature token" rows={2} />
              <button onClick={() => {
                const bundle = prompt('Bundle name') || '';
                if (bundle) verifySignature(bundle);
              }}>Verify offline</button>
              {can('job:create') && <button onClick={() => {
                const bundle = prompt('Bundle name') || '';
                if (bundle) applySignature(bundle);
              }}>Apply signature</button>}
            </div>
            {signatureResult && <pre className="details">{JSON.stringify(signatureResult, null, 2)}</pre>}
          </section>
        )}

        {page === 'Schedule' && (
          <section>
            <div className="title">
              <h2>Scheduling and alerts</h2>
              <button onClick={loadScheduling}><RefreshCw size={15} /> Load</button>
            </div>
            <p className="hint">Automation is opt-in: creating a schedule does not start it. The background loop requires <code>PEACLOUD_SCHEDULER_ENABLED</code> and an explicit start. All scheduled tasks are read-only; this is not compliance monitoring.</p>

            <h3>Create a schedule</h3>
            <div className="enqueue-row">
              <select value={scheduleKind} onChange={(e) => setScheduleKind(e.target.value)} aria-label="Schedule kind">
                <option value="drift_check">drift_check</option>
                <option value="inventory_refresh">inventory_refresh</option>
                <option value="cost_scan">cost_scan</option>
              </select>
              <input value={scheduleInterval} onChange={(e) => setScheduleInterval(e.target.value)} aria-label="Interval seconds" placeholder="Interval seconds" />
              <input value={scheduleSinks} onChange={(e) => setScheduleSinks(e.target.value)} aria-label="Alert sinks" placeholder="log,file,webhook" />
              <input value={scheduleThreshold} onChange={(e) => setScheduleThreshold(e.target.value)} aria-label="Severity threshold" placeholder="medium" />
              {can('job:create') && <button onClick={createSchedule}><Timer size={15} /> Create</button>}
            </div>

            <div className="actions">
              {can('job:create') && <>
                <button onClick={() => schedulerAction('tick')}>Tick once</button>
                <button onClick={() => schedulerAction('start')}>Start loop</button>
                <button onClick={() => schedulerAction('stop')}>Stop loop</button>
              </>}
            </div>
            {schedulerStatus && <pre className="details">{JSON.stringify(schedulerStatus, null, 2)}</pre>}

            <table className="data-table">
              <thead><tr><th>ID</th><th>Kind</th><th>Interval</th><th>Enabled</th><th>Next run</th><th></th></tr></thead>
              <tbody>
                {scheduleList.map((schedule) => (
                  <tr key={schedule.id}>
                    <td className="details">{schedule.id}</td>
                    <td>{schedule.kind}</td>
                    <td>{schedule.interval_seconds}s</td>
                    <td>{schedule.enabled ? 'yes' : 'no'}</td>
                    <td>{schedule.next_run_at ? new Date(schedule.next_run_at * 1000).toLocaleString() : '—'}</td>
                    <td className="actions">
                      <button onClick={() => showScheduleRuns(schedule.id)}>Runs</button>
                      {can('job:create') && <button onClick={() => toggleSchedule(schedule.id, !schedule.enabled)}>{schedule.enabled ? 'Disable' : 'Enable'}</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {scheduleRuns.length > 0 && <pre className="details">{JSON.stringify(scheduleRuns, null, 2)}</pre>}

            <h3>Recent alerts</h3>
            <table className="data-table">
              <thead><tr><th>Severity</th><th>Title</th><th>Tenant</th><th>Time</th></tr></thead>
              <tbody>
                {alertList.map((alert) => (
                  <tr key={alert.id || `${alert.title}-${alert.timestamp || ''}`}>
                    <td>{alert.severity}</td>
                    <td>{alert.title}</td>
                    <td>{alert.tenant}</td>
                    <td className="details">{alert.timestamp ? new Date(Number(alert.timestamp) * 1000).toLocaleString() : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}

        {page === 'Context' && (
          <section>
            <div className="title">
              <h2>Resource context and view sharing</h2>
              <button onClick={loadContext}><RefreshCw size={15} /> Load</button>
            </div>
            <p className="hint">Relationships are inferred heuristically from tags and metadata; they are not authoritative topology. Everything here is read-only and no provider is queried automatically.</p>

            <h3>Heuristic relationship graph</h3>
            {graph && <pre className="details">{JSON.stringify(graph, null, 2)}</pre>}
            <h4>Detected cycles</h4>
            <pre className="details">{cycles.length ? JSON.stringify(cycles, null, 2) : 'none'}</pre>

            <h3>Explicit discovery sources</h3>
            <div className="enqueue-row">
              <input value={sourceName} onChange={(e) => setSourceName(e.target.value)} aria-label="Source name" placeholder="Source name" />
              <select value={sourceKind} onChange={(e) => setSourceKind(e.target.value)} aria-label="Source kind">
                <option value="aws">aws</option>
                <option value="azure">azure</option>
                <option value="gcp">gcp</option>
                <option value="kubernetes">kubernetes</option>
              </select>
              <input value={sourceAccount} onChange={(e) => setSourceAccount(e.target.value)} aria-label="Account or scope" placeholder="account / subscription / project / context" />
              {can('job:create') && <button onClick={addDiscoverySource}><Network size={15} /> Configure</button>}
            </div>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Kind</th><th>Scope</th><th>Valid</th></tr></thead>
              <tbody>
                {discoverySources.map((source) => (
                  <tr key={source.name}>
                    <td>{source.name}</td>
                    <td>{source.kind}</td>
                    <td className="details">{JSON.stringify(source.scope || {})}</td>
                    <td>{source.valid ? 'yes' : 'no'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {discoveryPlan && <pre className="details">{JSON.stringify(discoveryPlan, null, 2)}</pre>}

            <h3>Saved view sharing</h3>
            <div className="enqueue-row">
              <select value={shareName} onChange={(e) => setShareName(e.target.value)} aria-label="View to share">
                <option value="">Select a view</option>
                {visibleViews.map((view) => <option key={view.name} value={view.name}>{view.name}</option>)}
              </select>
              <select value={shareVisibility} onChange={(e) => setShareVisibility(e.target.value)} aria-label="Visibility">
                <option value="private">private</option>
                <option value="tenant">tenant</option>
                <option value="shared">shared</option>
              </select>
              <input value={shareRoles} onChange={(e) => setShareRoles(e.target.value)} aria-label="Shared roles" placeholder="viewer,auditor" />
              {can('job:create') && <button onClick={shareSelectedView}>Apply sharing</button>}
            </div>
            <table className="data-table">
              <thead><tr><th>Name</th><th>Owner</th><th>Visibility</th><th>Shared with</th></tr></thead>
              <tbody>
                {visibleViews.map((view) => (
                  <tr key={view.name}>
                    <td>{view.name}</td>
                    <td>{view.owner || 'unclaimed'}</td>
                    <td>{view.visibility}</td>
                    <td>{(view.shared_with || []).join(', ') || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}

        {page === 'Apply' && (
          <section>
            <div className="title">
              <h2>Guarded apply path</h2>
              <button onClick={loadApply}><RefreshCw size={15} /> Load</button>
            </div>
            <p className="hint">Plans are tenant-scoped and dry-run by default. Approval tokens bind the exact plan fingerprint. No provider mutation adapter is shipped.</p>

            <h3>Create a change plan</h3>
            <div className="enqueue-row">
              <input value={applyName} onChange={(e) => setApplyName(e.target.value)} aria-label="Plan name" placeholder="Plan name" />
              <select aria-label="Apply adapter" value={applyAdapter} onChange={(e) => setApplyAdapter(e.target.value)}>
                {applyAdapters.map((adapter) => (
                  <option key={adapter.name} value={adapter.name}>{adapter.name}{adapter.mutating ? ' (mutating)' : ''}</option>
                ))}
              </select>
            </div>
            <textarea className="sql-input" value={applySteps} onChange={(e) => setApplySteps(e.target.value)} rows={4} spellCheck={false} aria-label="Apply steps JSON" />
            <textarea className="sql-input" value={applyContext} onChange={(e) => setApplyContext(e.target.value)} rows={2} spellCheck={false} aria-label="Apply context JSON" />
            <div className="actions">
              {can('job:create') && <button onClick={createApplyPlan}><Play size={15} /> Create plan</button>}
            </div>

            <h3>Plans</h3>
            <table className="data-table">
              <thead><tr><th>ID</th><th>Name</th><th>Status</th><th>Steps</th><th></th></tr></thead>
              <tbody>
                {applyPlans.map((plan) => (
                  <tr key={plan.id}>
                    <td className="details">{plan.id}</td>
                    <td>{plan.name}</td>
                    <td><i className={plan.status}>{plan.status}</i></td>
                    <td>{(plan.steps || []).length}</td>
                    <td className="actions">
                      {plan.status === 'planned' && (
                        <>
                          <button onClick={() => requestApplyApproval(plan.id)}><KeyRound size={14} /> Token</button>
                          <button onClick={() => confirmApplyPlan(plan.id)} disabled={!applyToken}><ShieldCheck size={14} /> Approve</button>
                        </>
                      )}
                      {plan.status === 'approved' && (
                        <button onClick={() => executeApplyPlan(plan.id)}><Play size={14} /> Execute ({applyAdapter})</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {applyResult && <pre className="details">{JSON.stringify(applyResult, null, 2)}</pre>}

            <h3>Credentialed guarded apply</h3>
            <p className="hint">Real provider writes require both allow flags, an explicit source allowlist, an approval token with confirm=true, and an idempotency key. No credentials are stored or exported. Dry-run stays the default.</p>
            <div className="enqueue-row">
              <button onClick={loadProviderApply}>Load capability &amp; plan</button>
              {can('job:create') && <button onClick={registerProviderAdapters}>Register provider adapters</button>}
            </div>
            {providerCapabilities && (
              <pre className="details">{JSON.stringify(providerCapabilities, null, 2)}</pre>
            )}
            {providerPlan && (
              <div className="query-result">
                <p className="hint">{providerPlan.source_count} configured source(s); read-only plan, no SDK import or provider query.</p>
                <pre className="details">{JSON.stringify(providerPlan.sources, null, 2)}</pre>
              </div>
            )}
            {providerRecords.length > 0 && (
              <pre className="details">{JSON.stringify(providerRecords, null, 2)}</pre>
            )}
          </section>
        )}

        {page === 'Query' && (
          <section>
            <div className="title"><h2>Read-only SQL console</h2><button onClick={loadQueryExamples}><RefreshCw size={15} /> Load examples</button></div>
            <p className="hint">Queries run against this tenant’s normalized inventory only. Writes and multi-statement SQL are rejected.</p>
            {queryExamples.length > 0 && (
              <div className="enqueue-row">
                <select aria-label="Example query" onChange={(e) => setQuerySql(e.target.value)} value={queryExamples.some((x) => x.sql === querySql) ? querySql : ''}>
                  <option value="">Choose an example…</option>
                  {queryExamples.map((example) => <option key={example.name} value={example.sql}>{example.name}</option>)}
                </select>
              </div>
            )}
            <textarea className="sql-input" value={querySql} onChange={(e) => setQuerySql(e.target.value)} spellCheck={false} rows={3} aria-label="SQL query" />
            <div className="actions"><button onClick={runQuery}><TerminalSquare size={15} /> Run query</button></div>
            {queryResult && (
              <div className="query-result">
                <p className="hint">{queryResult.row_count} row{queryResult.row_count === 1 ? '' : 's'}{queryResult.truncated ? ' (truncated)' : ''}</p>
                <table className="data-table">
                  <thead><tr>{queryResult.columns.map((column: string) => <th key={column}>{column}</th>)}</tr></thead>
                  <tbody>
                    {queryResult.rows.map((row: any, index: number) => (
                      <tr key={index}>{queryResult.columns.map((column: string) => <td key={column}>{row[column] === null ? '—' : String(row[column])}</td>)}</tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}

        {page === 'Workers' && (
          <section>
            <div className="title"><h2>Job workers</h2><button onClick={loadCore}><RefreshCw size={15} /> Refresh</button></div>
            {status && (
              <div className="status-grid">
                <span>Queued <b>{status.queued}</b></span>
                <span>Running <b>{status.running_jobs}</b></span>
                <span>Succeeded <b>{status.succeeded}</b></span>
                <span>Dead letter <b>{status.dead_letter}</b></span>
                <span>Workers <b>{status.worker_count}</b></span>
              </div>
            )}
            {jobs.length === 0 && <p className="empty">No jobs yet. Queue one below.</p>}
            {jobs.map((job) => (
              <div className="job" key={job.id}>
                <span>
                  <b>{job.kind}</b>
                  <small>{job.id} · {job.priority}{job.metadata && Object.keys(job.metadata).length ? ` · ${JSON.stringify(job.metadata)}` : ''}</small>
                </span>
                <span><i className={job.status}>{job.status}</i></span>
                <span>{job.attempts}/{job.max_attempts}</span>
                <span className="job-actions">
                  {can('job:cancel') && job.status === 'queued' && (
                    <button title="Cancel job" onClick={() => act(`/api/jobs/${job.id}/cancel`, 'POST', 'Job cancelled')}><XCircle size={14} /> Cancel</button>
                  )}
                  {can('job:retry') && job.status === 'dead_letter' && (
                    <button title="Retry dead letter" onClick={() => act(`/api/jobs/${job.id}/retry`, 'POST', 'Job requeued')}><RotateCcw size={14} /> Retry</button>
                  )}
                </span>
              </div>
            ))}
            {can('job:create') && (
              <div className="enqueue">
                <h3>Enqueue job</h3>
                <p className="hint">{handlers.length} registered handler{handlers.length === 1 ? '' : 's'} available from the plugin registry.</p>
                <div className="enqueue-row">
                  <select id="kind" aria-label="Job kind">
                    {handlers.length
                      ? handlers.map((handler) => <option key={handler.name} value={handler.name}>{handler.name}</option>)
                      : <option>diagnostic</option>}
                  </select>
                  <select id="priority" aria-label="Priority">
                    <option>normal</option><option>high</option><option>low</option>
                  </select>
                  <input id="metadata" placeholder='metadata JSON, e.g. {"reason":"smoke-test"}' />
                  <button onClick={() => {
                    const kind = (document.getElementById('kind') as HTMLSelectElement).value;
                    const priority = (document.getElementById('priority') as HTMLSelectElement).value;
                    const metadata = (document.getElementById('metadata') as HTMLInputElement).value;
                    enqueue(kind, priority, metadata);
                  }}><Play size={15} /> Queue</button>
                </div>
              </div>
            )}
            {can('worker:control') && (
              <div className="enqueue"><button onClick={() => act('/api/worker/run-one', 'POST', 'Processed one job')}><Play size={15} /> Run one job (API process)</button></div>
            )}
          </section>
        )}

        {page === 'Analytics' && (
          <section>
            <div className="title"><h2>Observability</h2><button onClick={loadMetrics}><RefreshCw size={15} /> Refresh metrics</button></div>
            <h3>Prometheus metrics</h3>
            <pre className="metrics">{metrics || 'No metrics loaded.'}</pre>
            {can('audit:read') && (
              <div className="audit">
                <div className="title">
                  <h2>Audit trail · {tenant}</h2>
                  <span className="actions">
                    <button onClick={loadAudit}><RefreshCw size={15} /> Load audit</button>
                    <button onClick={exportAuditCsv}><Download size={15} /> Export CSV</button>
                    <button onClick={verifyChain}><ShieldCheck size={15} /> Verify chain</button>
                  </span>
                </div>
                {chainStatus && (
                  <p className="hint">
                    Hash chain: <b>{chainStatus.valid ? 'valid' : 'INVALID'}</b> · {chainStatus.count} entries · head {String(chainStatus.head || '').slice(0, 16)}
                  </p>
                )}
                <table>
                  <thead><tr><th>Time</th><th>User</th><th>Tenant</th><th>Action</th><th>Resource</th><th>Details</th></tr></thead>
                  <tbody>
                    {audit.map((entry, index) => (
                      <tr key={`${entry.timestamp}-${index}`}>
                        <td>{new Date(entry.timestamp * 1000).toLocaleString()}</td>
                        <td>{entry.user}</td>
                        <td>{entry.tenant || '—'}</td>
                        <td>{entry.action}</td>
                        <td>{entry.resource}</td>
                        <td className="details">{JSON.stringify(entry.details)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}

        {page === 'Identity' && (
          <section>
            <div className="title"><h2>Enterprise identity &amp; persistence</h2></div>
            <p className="hint">Federation maps operator-configured claims to existing roles; no IdP is contacted, raw SAML XML is not parsed, and dev headers stay opt-in. Postgres/RLS is an offline scaffold that PeaCloud never applies automatically.</p>
            <div className="actions">
              <button onClick={loadIdentity}><RefreshCw size={15} /> Load identity state</button>
              {can('tenant:read') && <button onClick={verifyFederatedToken}>Verify federated token</button>}
            </div>

            <h3>Identity providers</h3>
            {identityProviders && (
              <pre className="details">{JSON.stringify(identityProviders, null, 2)}</pre>
            )}
            <div className="enqueue-row">
              <label>Provider
                <input value={identityProvider} onChange={(e) => setIdentityProvider(e.target.value)} placeholder="acme-idp" aria-label="Identity provider" />
              </label>
              <label>Token
                <input type="password" value={identityToken} onChange={(e) => setIdentityToken(e.target.value)} aria-label="Federated token" />
              </label>
            </div>

            {can('tenant:read') && (
              <>
                <h3>SCIM-like provisioning</h3>
                <textarea className="sql-input" value={scimResource} onChange={(e) => setScimResource(e.target.value)} rows={3} aria-label="SCIM resource JSON" />
                <div className="actions"><button onClick={provisionUser}>Provision user record</button></div>
              </>
            )}

            <h3>Provisioned users</h3>
            {identityUsers.length > 0 ? (
              <table className="data-table">
                <thead><tr><th>Subject</th><th>Tenant</th><th>Role</th><th>Active</th></tr></thead>
                <tbody>
                  {identityUsers.map((user) => (
                    <tr key={user.id}>
                      <td>{user.subject}</td><td>{user.tenant}</td><td>{user.role}</td><td>{String(user.active)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="hint">No provisioned users for this tenant.</p>}

            <h3>Tenant lifecycle</h3>
            <p className="hint">A tenant export is archived before disable/delete. Audit history is append-only and is never rewritten.</p>
            {can('tenant:read') && (
              <div className="enqueue-row">
                <label>New tenant <input value={newTenant} onChange={(e) => setNewTenant(e.target.value)} aria-label="New tenant" /></label>
                <button onClick={createTenantRecord} disabled={!newTenant}>Create</button>
              </div>
            )}
            {tenantRecords.length > 0 && (
              <table className="data-table">
                <thead><tr><th>Tenant</th><th>Status</th><th>Actions</th></tr></thead>
                <tbody>
                  {tenantRecords.map((record) => (
                    <tr key={record.name}>
                      <td>{record.name}</td><td>{record.status}</td>
                      <td className="actions">
                        <button onClick={() => exportTenantRecord(record.name)}>Export</button>
                        {can('tenant:read') && record.status !== 'deleted' && (
                          <button onClick={() => toggleTenant(record.name, record.status !== 'active')}>
                            {record.status === 'active' ? 'Disable' : 'Enable'}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            <h3>Durable cost-proof state</h3>
            <p className="hint">Persistence is opt-in via environment paths. Export and retention are explicit operator actions; no background cleanup runs.</p>
            <div className="enqueue-row">
              <label>Retention days <input type="number" min="1" value={retentionDays} onChange={(e) => setRetentionDays(e.target.value)} /></label>
              <button onClick={exportCostProofData}>Export proof data</button>
              {can('job:create') && <button onClick={applyRetention}>Apply retention</button>}
            </div>

            <h3>Postgres / RLS scaffold</h3>
            {migrationPlan && (
              <pre className="details">{JSON.stringify({
                path: migrationPlan.path,
                checksum_sha256: migrationPlan.checksum_sha256,
                applied: migrationPlan.applied,
                requires_copy_first: migrationPlan.requires_copy_first,
                valid: migrationPlan.verification?.valid
              }, null, 2)}</pre>
            )}
            {persistenceStatus && <pre className="details">{JSON.stringify(persistenceStatus, null, 2)}</pre>}
            {rbacPolicies && <pre className="details">{JSON.stringify(rbacPolicies, null, 2)}</pre>}
            {identityResult && <pre className="details">{JSON.stringify(identityResult, null, 2)}</pre>}
          </section>
        )}

        {page === 'Settings' && (
          <section>
            <div className="title"><h2>Connection</h2></div>
            <label className="field">Bearer token (production)
              <div className="token-row">
                <input type="password" value={token} placeholder="Leave empty to use dev headers" onChange={(e) => updateToken(e.target.value)} />
                {token && <button onClick={() => updateToken('')}><LogOut size={14} /> Clear</button>}
              </div>
            </label>
            <p className="hint"><KeyRound size={14} /> In production, set <code>PEACLOUD_JWT_SECRET</code> on the server and paste a signed JWT here. Dev headers are rejected unless <code>PEACLOUD_DEV_MODE=true</code>.</p>
            <p className="hint">Role: <b>{role}</b> · Tenant: <b>{tenant}</b> · Version: <b>0.34.0</b></p>
          </section>
        )}
      </main>
    </div>
  );
}

const root = createRoot(document.getElementById('root')!);
root.render(<App />);
