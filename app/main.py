import csv
import io
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel

from app import alerts as alert_module
from app import apply as apply_module
from app import ask as ask_module
from app import attestation
from app import audit_chain
from app import budgets as cost_budgets
from app import catalog
from app import cost as cost_module
from app import cost_proof
from app import deployment_modes
from app import discovery
from app import drift_rules
from app import estimates
from app import evidence
from app import governed_intelligence
from app import identity
from app import integrations
from app import marketplace
from app import mcp
from app import ownership
from app import policy_bundles
from app import persistence
from app import policy_engines
from app import postgres
from app import provider_apply
from app import rbac
from app import rightsizing
from app import relationships
from app import runbooks
from app import scheduler
from app import snapshots
from app import tenants
from app import view_sharing
from app import sbom
from app import trust
from app import workflows
from app.auth import Principal, require_permission
from app.handlers import get_handler, list_handlers
from app.handlers.builtin import register_builtin_handlers
from app.inventory import (
    last_errors as inventory_errors,
    refresh as refresh_inventory,
    resource_dicts,
    sources as inventory_sources,
)
from app.jobs import queue
from app.observability import setup_logging, get_metrics, get_audit_log, log_event
from app.plugins import load_plugins_from_env
from app.policy import evaluate_resources, finding_store, list_rules as list_policy_rules
from app.policy import builtin as policy_builtin  # registers the built-in rules
from app.query import EXAMPLE_QUERIES, QueryError, run_query
from app.ratelimit import rate_limit_middleware

VERSION = '0.35.0'

# Cost data and budget config are loaded once per process/tenant. Tests reset
# these guards explicitly; production deployments can point at a real FOCUS
# export via PEACLOUD_COST_FILE.
_cost_ready: set[str] = set()
_budgets_ready = False
_quotas_ready = False

# The API process needs the same handler catalog as the worker process. These
# calls are idempotent and safe at import time (TestClient does not always run
# lifespan handlers), so /api/handlers and enqueue validation stay accurate.
register_builtin_handlers()
PLUGIN_REPORT = load_plugins_from_env()


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    yield


app = FastAPI(title='PeaCloud', version=VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=['http://localhost:5173'], allow_methods=['*'], allow_headers=['*'])


@app.middleware("http")
async def rate_limit_middleware_wrapper(request: Request, call_next):
    return await rate_limit_middleware(request, call_next)


def _cost_rows(tenant: str) -> list[dict]:
    return [record.to_dict() for record in cost_module.costs_for(tenant)]


def _ensure_cost_data(tenant: str) -> None:
    """Load configured billing data, falling back to deterministic demo costs."""
    if tenant in _cost_ready:
        return
    path = os.getenv(cost_module.COST_FILE_ENV, '').strip()
    if path:
        try:
            cost_module.load_costs(path)
        except cost_module.CostError as exc:
            log_event(
                user='system',
                action='cost_ingest_error',
                resource=path,
                details={'error': str(exc)},
                tenant=tenant,
            )
    if not cost_module.costs_for(tenant):
        cost_module.record_costs(cost_module.demo_costs(tenant, resource_dicts(tenant)))
    _cost_ready.add(tenant)


def _ensure_budgets() -> None:
    """Load optional monthly budgets from PEACLOUD_BUDGETS."""
    global _budgets_ready
    if _budgets_ready:
        return
    raw = os.getenv('PEACLOUD_BUDGETS', '').strip()
    if raw:
        try:
            specs = json.loads(raw)
        except (TypeError, ValueError):
            specs = []
        if isinstance(specs, list):
            for spec in specs:
                if not isinstance(spec, dict):
                    continue
                try:
                    cost_budgets.budget_store.add(spec)
                except (TypeError, ValueError):
                    continue
    _budgets_ready = True


def _budget_statuses(tenant: str) -> list[dict]:
    _ensure_cost_data(tenant)
    _ensure_budgets()
    return cost_budgets.evaluate(tenant, _cost_rows(tenant))


def _cost_approval(tenant: str, estimated_usd: float) -> dict:
    return cost_budgets.approval_decision(tenant, estimated_usd, _budget_statuses(tenant))


def _ensure_quotas() -> None:
    """Load optional self-service quotas from PEACLOUD_QUOTAS."""
    global _quotas_ready
    if _quotas_ready:
        return
    raw = os.getenv('PEACLOUD_QUOTAS', '').strip()
    if raw:
        try:
            specs = json.loads(raw)
        except (TypeError, ValueError):
            specs = []
        if isinstance(specs, list):
            for spec in specs:
                if not isinstance(spec, dict):
                    continue
                try:
                    catalog.quota_store.add(spec)
                except (TypeError, ValueError):
                    continue
    _quotas_ready = True


@app.get('/api/health')
def health():
    return {'status': 'ok', 'version': VERSION}


@app.get('/api/metrics')
def metrics(principal: Principal = Depends(require_permission('metrics:read'))):
    return Response(content=get_metrics(), media_type='text/plain')


@app.get('/api/audit')
def audit(principal: Principal = Depends(require_permission('audit:read'))):
    return get_audit_log(principal.tenant)


@app.get('/api/audit/export')
def audit_export(request: Request,
                 format: str = 'json',
                 principal: Principal = Depends(require_permission('audit:read'))):
    entries = get_audit_log(principal.tenant)
    if format == 'json':
        return entries
    if format == 'csv':
        buffer = io.StringIO()
        fields = ['timestamp', 'user', 'action', 'resource', 'tenant', 'details', 'ip']
        writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for entry in entries:
            row = dict(entry)
            if isinstance(row.get('details'), (dict, list)):
                row['details'] = json.dumps(row['details'], default=str)
            writer.writerow(row)
        log_event(
            user=principal.subject,
            action='audit_export',
            resource='csv',
            details={'entries': len(entries)},
            tenant=principal.tenant,
            request=request,
        )
        return Response(content=buffer.getvalue(), media_type='text/csv')
    raise HTTPException(400, "format must be 'json' or 'csv'")


def _chained_audit(principal: Principal, action: str, resource: str,
                   details: dict, request: Optional[Request] = None) -> None:
    """Write both the normal audit trail and the hash-chained audit log."""
    log_event(
        user=principal.subject,
        action=action,
        resource=resource,
        details=details,
        tenant=principal.tenant,
        request=request,
    )
    event = {
        'timestamp': time.time(),
        'user': principal.subject,
        'action': action,
        'resource': resource,
        'details': details,
        'tenant': principal.tenant,
        'ip': request.client.host if request and request.client else None,
    }
    try:
        audit_chain.append_event(event, principal.tenant)
    except audit_chain.AuditChainError:
        # The regular audit trail remains authoritative if the chain refuses an
        # event (for example, a secret-like field slipped into details).
        pass


def _audit_tool_attempt(request: Optional[Request], principal: Principal,
                        tool: str, arguments: dict, outcome: str,
                        approval_token: Optional[str] = None,
                        read_only: Optional[bool] = None) -> None:
    """Append a chained event without raw prompts, arguments or tokens."""

    details = {
        'tool': tool,
        'arguments_hash': mcp._arguments_hash(arguments),
        'outcome': outcome,
    }
    if read_only is None:
        try:
            read_only = mcp.tool_registry.describe(tool).get('read_only')
        except mcp.ToolError:
            read_only = None
    if read_only is not None:
        details['read_only'] = read_only
    if approval_token:
        details['approval_present'] = True
    _chained_audit(principal, 'mcp_tool_call', tool, details, request)


def _audit_tool_call(request: Optional[Request], principal: Principal,
                     arguments: dict, result: dict,
                     approval_token: Optional[str] = None) -> None:
    _audit_tool_attempt(
        request, principal, str(result.get('tool') or 'mcp'), arguments,
        'ok', approval_token, result.get('read_only'),
    )


def _audit_intelligence_route(request: Request, principal: Principal,
                              action: str, resource: str = 'intelligence',
                              details: Optional[dict] = None) -> None:
    """Audit safe read metadata for Phase 16 API routes."""

    payload = {'read_only': True, 'outcome': 'ok'}
    if details:
        payload.update(details)
    _chained_audit(principal, action, resource, payload, request)


@app.get('/api/audit/chain')
def audit_chain_get(principal: Principal = Depends(require_permission('audit:read'))):
    return {'version': 1, 'algorithm': 'sha256',
            'entries': audit_chain.chain.entries(principal.tenant)}


@app.post('/api/audit/chain/verify')
def audit_chain_verify(principal: Principal = Depends(require_permission('audit:read'))):
    return audit_chain.verify_chain(principal.tenant)


@app.get('/api/audit/chain/export')
def audit_chain_export(principal: Principal = Depends(require_permission('audit:read'))):
    return audit_chain.export_chain(principal.tenant)


class QueryRequest(BaseModel):
    sql: str
    limit: int = 200


class CostEstimateRequest(BaseModel):
    resources: Optional[list[dict]] = None
    plan: Optional[dict] = None
    kind: Optional[str] = None
    metadata: Optional[dict] = None
    estimated_usd: Optional[float] = None
    actual_usd: Optional[float] = None


class WorkflowCreateRequest(BaseModel):
    name: str
    steps: list[dict]
    context: dict = {}


class ApprovalRequest(BaseModel):
    step_id: str
    approver: str = 'user'


class WorkflowExecuteRequest(BaseModel):
    dry_run: bool = True
    approved: bool = False


class CatalogRequest(BaseModel):
    template_name: str
    inputs: dict = {}
    active_environments: int = 0
    create_workflow: bool = False


class IntegrationRequest(BaseModel):
    kind: str
    spec: dict = {}


class McpApprovalRequest(BaseModel):
    tool: str
    arguments: dict = {}
    ttl_seconds: int = 300


class McpCallRequest(BaseModel):
    tool: str
    arguments: dict = {}
    approval_token: Optional[str] = None


class AskRequest(BaseModel):
    question: str


class RunbookProposeRequest(BaseModel):
    evidence: dict = {}


class MarketplaceInstallRequest(BaseModel):
    name: str


class ApplyPlanRequest(BaseModel):
    name: str
    steps: list[dict] = []
    context: dict = {}


class ApplyApprovalRequest(BaseModel):
    plan_id: str
    ttl_seconds: int = 300


class ApplyConfirmRequest(BaseModel):
    approval_token: str
    confirm: bool = False


class ApplyExecuteRequest(BaseModel):
    adapter: str = 'dry-run'


class SnapshotRequest(BaseModel):
    name: str = 'manual'


class SnapshotDiffRequest(BaseModel):
    from_id: str = ''
    to_id: str = ''


class ViewSaveRequest(BaseModel):
    name: str
    filters: dict = {}
    description: str = ''


class AttestationVerifyRequest(BaseModel):
    token: dict = {}


class ScheduleCreateRequest(BaseModel):
    kind: str
    interval_seconds: float
    sinks: Optional[list[str]] = None
    severity_threshold: str = 'medium'
    description: str = ''


class ScheduleEnableRequest(BaseModel):
    enabled: bool


class SchedulerStartRequest(BaseModel):
    poll_seconds: float = 5


class DiscoverySourceRequest(BaseModel):
    name: str
    kind: str
    scope: dict = {}
    description: str = ''


class ViewShareRequest(BaseModel):
    visibility: str
    shared_with: Optional[list[str]] = None
    owner: Optional[str] = None


class TrustKeyRequest(BaseModel):
    kid: str
    public_key_pem: str
    status: str = 'active'
    checksum: Optional[str] = None


class BundleSignRequest(BaseModel):
    kid: str
    private_key_pem: str


class SignatureVerifyRequest(BaseModel):
    token: dict = {}


class EngineRegisterRequest(BaseModel):
    name: str
    kind: str
    endpoint: str
    enabled: bool = False
    description: str = ''


class EngineEvaluateRequest(BaseModel):
    resources: Optional[list[dict]] = None


class CostReconcileRequest(BaseModel):
    rows: list[dict] = []
    source: dict = {}
    cost_basis: str = 'billed'
    threshold_pct: float = 10.0
    expected: Optional[dict] = None


class RightsizingAcceptRequest(BaseModel):
    recommendation_id: str
    idempotency_key: str


class PreviewPlanRequest(BaseModel):
    name: str
    resources: list[dict] = []
    idempotency_key: str
    max_monthly_usd: float
    ttl_seconds: int = 600


class PreviewVerifyRequest(BaseModel):
    proof_id: str
    observed_states: dict = {}


class CaseStudyRequest(BaseModel):
    reconciliation_id: str
    assumptions: list[str] = []
    verified_savings_usd: Optional[float] = None


class IdentityVerifyRequest(BaseModel):
    provider: str
    token: str


class ScimProvisionRequest(BaseModel):
    provider: str
    resource: dict
    tenant: Optional[str] = None


class TenantCreateRequest(BaseModel):
    name: str
    metadata: dict = {}


class TenantStateRequest(BaseModel):
    enabled: bool


class RbacDecisionRequest(BaseModel):
    resource: str
    action: str
    metadata: dict = {}


class RetentionRequest(BaseModel):
    retention_days: float


class IntelligenceQueryRequest(BaseModel):
    question: str
    sources: Optional[list[str]] = None


class IntelligenceProposalRequest(BaseModel):
    name: str
    steps: list[dict] = []
    context: dict = {}
    question_hash: Optional[str] = None
    approval_token: Optional[str] = None


@app.get('/api/resources')
def resources(principal: Principal = Depends(require_permission('resources:read'))):
    return resource_dicts(principal.tenant)


@app.get('/api/inventory/sources')
def inventory_sources_view(principal: Principal = Depends(require_permission('resources:read'))):
    return inventory_sources()


@app.post('/api/inventory/refresh')
def inventory_refresh(request: Request,
                      principal: Principal = Depends(require_permission('job:create'))):
    resources = refresh_inventory(principal.tenant)
    findings = evaluate_resources([resource.to_dict() for resource in resources], principal.tenant)
    errors = inventory_errors(principal.tenant)
    log_event(
        user=principal.subject,
        action='inventory_refresh',
        resource=principal.tenant,
        details={'resources': len(resources), 'findings': len(findings), 'errors': errors},
        tenant=principal.tenant,
        request=request,
    )
    return {
        'tenant': principal.tenant,
        'resources': len(resources),
        'findings': len(findings),
        'errors': errors,
    }


@app.get('/api/findings')
def findings(principal: Principal = Depends(require_permission('resources:read'))):
    return finding_store.for_tenant(principal.tenant)


@app.get('/api/policies')
def policies(principal: Principal = Depends(require_permission('resources:read'))):
    return list_policy_rules()


@app.get('/api/query/examples')
def query_examples(principal: Principal = Depends(require_permission('resources:read'))):
    return EXAMPLE_QUERIES


@app.post('/api/query')
def query(body: QueryRequest,
          principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return run_query(body.sql, resource_dicts(principal.tenant), principal.tenant, body.limit)
    except QueryError as exc:
        raise HTTPException(400, str(exc))


@app.get('/api/costs/summary')
def cost_summary(principal: Principal = Depends(require_permission('resources:read'))):
    _ensure_cost_data(principal.tenant)
    return cost_module.summarize(principal.tenant)


@app.get('/api/costs/anomalies')
def cost_anomalies(threshold_pct: float = 30.0,
                   principal: Principal = Depends(require_permission('resources:read'))):
    _ensure_cost_data(principal.tenant)
    try:
        return cost_module.detect_anomalies(principal.tenant, threshold_pct)
    except cost_module.CostError as exc:
        raise HTTPException(400, str(exc))


@app.get('/api/costs/allocation')
def cost_allocation(principal: Principal = Depends(require_permission('resources:read'))):
    _ensure_cost_data(principal.tenant)
    return cost_module.allocation(principal.tenant)


@app.get('/api/costs/ledger')
def cost_ledger(principal: Principal = Depends(require_permission('resources:read'))):
    return cost_budgets.cost_ledger.for_tenant(principal.tenant)


@app.get('/api/costs/ledger/totals')
def cost_ledger_totals(principal: Principal = Depends(require_permission('resources:read'))):
    return cost_budgets.cost_ledger.totals(principal.tenant)


@app.get('/api/budgets')
def budgets(principal: Principal = Depends(require_permission('resources:read'))):
    return _budget_statuses(principal.tenant)


@app.get('/api/budgets/config')
def budget_config(principal: Principal = Depends(require_permission('resources:read'))):
    _ensure_budgets()
    return [budget.to_dict() for budget in cost_budgets.budget_store.for_tenant(principal.tenant)]


@app.post('/api/costs/estimate')
def cost_estimate(body: CostEstimateRequest,
                  principal: Principal = Depends(require_permission('resources:read'))):
    tenant_resources = body.resources if body.resources is not None else resource_dicts(principal.tenant)
    resources_estimate = estimates.estimate_resources(tenant_resources)
    plan_estimate = estimates.estimate_plan(body.plan) if body.plan is not None else None
    job_estimate = (
        estimates.estimate_job(body.kind, body.metadata) if body.kind else None
    )
    comparison = (
        estimates.compare_estimate(body.estimated_usd, body.actual_usd)
        if body.estimated_usd is not None and body.actual_usd is not None
        else None
    )
    estimate_for_approval = (job_estimate or {}).get('estimated_usd')
    if estimate_for_approval is None:
        estimate_for_approval = (plan_estimate or resources_estimate).get('monthly_usd', 0.0)
    return {
        'tenant': principal.tenant,
        'resources': resources_estimate,
        'plan': plan_estimate,
        'job': job_estimate,
        'comparison': comparison,
        'approval': _cost_approval(principal.tenant, float(estimate_for_approval)),
    }


@app.get('/api/rightsizing')
def rightsizing_list(principal: Principal = Depends(require_permission('resources:read'))):
    return rightsizing.recommendation_store.for_tenant(principal.tenant)


@app.post('/api/rightsizing/refresh')
def rightsizing_refresh(principal: Principal = Depends(require_permission('job:create'))):
    recommendations = rightsizing.evaluate(resource_dicts(principal.tenant), principal.tenant)
    summary = rightsizing.summarize(recommendations)
    return {
        'tenant': principal.tenant,
        'count': summary['count'],
        'summary': summary,
        'recommendations': [item.to_dict() for item in recommendations],
    }


@app.get('/api/catalog/templates')
def catalog_templates(principal: Principal = Depends(require_permission('resources:read'))):
    return catalog.list_templates()


@app.post('/api/catalog/request')
def catalog_request(body: CatalogRequest,
                    principal: Principal = Depends(require_permission('job:create'))):
    _ensure_quotas()
    try:
        result = catalog.request_environment(
            principal.tenant,
            body.template_name,
            body.inputs,
            body.active_environments,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if body.create_workflow and result['allowed']:
        workflow = workflows.create_workflow(
            principal.tenant,
            result['workflow']['name'],
            result['workflow']['steps'],
            result['workflow']['context'],
        )
        result['workflow_id'] = workflow.id
    return result


@app.get('/api/workflows')
def workflow_list(principal: Principal = Depends(require_permission('job:read'))):
    return [item.to_dict() for item in workflows.workflow_store.for_tenant(principal.tenant)]


@app.post('/api/workflows')
def workflow_create(body: WorkflowCreateRequest,
                    principal: Principal = Depends(require_permission('job:create'))):
    try:
        workflow = workflows.create_workflow(
            principal.tenant, body.name, body.steps, body.context
        )
    except workflows.WorkflowError as exc:
        raise HTTPException(400, str(exc))
    return workflow.to_dict()


@app.get('/api/workflows/{wid}')
def workflow_get(wid: str, principal: Principal = Depends(require_permission('job:read'))):
    workflow = workflows.workflow_store.get(wid, principal.tenant)
    if workflow is None:
        raise HTTPException(404, 'Workflow not found')
    return workflow.to_dict()


@app.get('/api/workflows/{wid}/status')
def workflow_get_status(wid: str,
                        principal: Principal = Depends(require_permission('job:read'))):
    try:
        return workflows.workflow_status(wid, principal.tenant)
    except workflows.WorkflowError:
        raise HTTPException(404, 'Workflow not found')


@app.post('/api/workflows/{wid}/approve')
def workflow_approve(wid: str, body: ApprovalRequest,
                     principal: Principal = Depends(require_permission('job:create'))):
    try:
        workflow = workflows.approve_step(
            wid, principal.tenant, body.step_id, body.approver
        )
    except workflows.WorkflowError as exc:
        raise HTTPException(400, str(exc))
    return workflow.to_dict()


@app.post('/api/workflows/{wid}/execute')
def workflow_execute(wid: str, body: WorkflowExecuteRequest,
                     principal: Principal = Depends(require_permission('job:create'))):
    try:
        workflow = workflows.execute_workflow(
            wid,
            principal.tenant,
            dry_run=body.dry_run,
            approved=bool(principal.role == 'admin' and body.approved),
        )
    except workflows.WorkflowError as exc:
        raise HTTPException(400, str(exc))
    return workflow.to_dict()


@app.get('/api/integrations')
def integration_catalog(principal: Principal = Depends(require_permission('resources:read'))):
    return integrations.INTEGRATIONS


@app.post('/api/integrations/generate')
def integration_generate(body: IntegrationRequest,
                         principal: Principal = Depends(require_permission('resources:read'))):
    generators = {
        'github_actions': integrations.generate_github_workflow,
        'gitlab_ci': integrations.generate_gitlab_ci,
        'argocd': integrations.argocd_app_spec,
        'kubernetes': integrations.kubernetes_manifest,
    }
    try:
        if body.kind in generators:
            result = generators[body.kind](body.spec)
        elif body.kind == 'terraform':
            result = integrations.terraform_command(
                body.spec.get('action', 'plan'), body.spec.get('workspace', 'default')
            )
        elif body.kind == 'opentofu':
            result = integrations.opentofu_command(
                body.spec.get('action', 'plan'), body.spec.get('workspace', 'default')
            )
        elif body.kind == 'pulumi':
            result = integrations.pulumi_preview_command(body.spec.get('stack', 'dev'))
        else:
            raise ValueError(f'Unknown integration: {body.kind}')
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc))
    return {'kind': body.kind, 'result': result}


@app.post('/api/webhooks/{provider}')
async def webhook(provider: str, request: Request,
                  tenant: str = 'default'):
    body = await request.body()
    secret = os.getenv('PEACLOUD_WEBHOOK_SECRET', '')
    header = (
        request.headers.get('x-hub-signature-256')
        or request.headers.get('x-gitlab-token')
        or ''
    )
    if not secret:
        raise HTTPException(503, 'Webhook secret is not configured')
    if not integrations.verify_webhook_signature(body, header, secret, provider):
        raise HTTPException(401, 'Invalid webhook signature')
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        raise HTTPException(400, 'Webhook body must be JSON')
    event = integrations.normalize_webhook_event(provider, payload)
    log_event(
        user=f'webhook:{provider}',
        action='webhook_accepted',
        resource=event.get('repository') or provider,
        details=event,
        tenant=tenant,
        request=request,
    )
    return {'status': 'accepted', 'event': event}


@app.get('/api/mcp/tools')
def mcp_tools(principal: Principal = Depends(require_permission('resources:read'))):
    return mcp.tool_registry.list_tools(principal.permissions)


@app.post('/api/mcp/approvals')
def mcp_approvals(body: McpApprovalRequest, request: Request,
                  principal: Principal = Depends(require_permission('job:create'))):
    try:
        token = mcp.issue_approval_token(
            body.tool, body.arguments, principal, ttl_seconds=body.ttl_seconds
        )
    except mcp.ToolError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'mcp_approval_issued', body.tool,
        {
            'tool': body.tool,
            'arguments_hash': mcp._arguments_hash(body.arguments),
            'read_only': True,
            'outcome': 'ok',
            'expires_at': token.get('expires_at'),
        },
        request,
    )
    return token


@app.post('/api/mcp/call')
def mcp_call(body: McpCallRequest, request: Request,
             principal: Principal = Depends(require_permission('resources:read'))):
    try:
        result = mcp.call_tool(
            body.tool, body.arguments, principal, approval_token=body.approval_token
        )
    except mcp.ApprovalRequired as exc:
        _audit_tool_attempt(
            request, principal, body.tool, body.arguments,
            'approval_required', body.approval_token,
        )
        raise HTTPException(428, {
            'detail': str(exc),
            'requirements': exc.requirements,
        })
    except mcp.ToolError as exc:
        _audit_tool_attempt(
            request, principal, body.tool, body.arguments, 'error',
            body.approval_token,
        )
        status = 403 if 'permission' in str(exc).lower() else 400
        raise HTTPException(status, str(exc))
    _audit_tool_call(request, principal, body.arguments, result, body.approval_token)
    return result


@app.post('/api/ask')
def ask(body: AskRequest, principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return ask_module.answer(body.question, principal.tenant)
    except ask_module.AskError as exc:
        raise HTTPException(400, str(exc))


@app.get('/api/runbooks')
def runbook_list(principal: Principal = Depends(require_permission('resources:read'))):
    return runbooks.list_runbooks()


@app.post('/api/runbooks/propose')
def runbook_propose(body: RunbookProposeRequest, request: Request,
                    principal: Principal = Depends(require_permission('job:create'))):
    try:
        proposal = runbooks.propose_remediation(body.evidence, principal.tenant)
    except runbooks.RunbookError as exc:
        raise HTTPException(400, str(exc))
    log_event(
        user=principal.subject,
        action='runbook_proposed',
        resource=proposal['runbook']['name'],
        details={'approval_required': proposal['approval_required']},
        tenant=principal.tenant,
        request=request,
    )
    return proposal


@app.get('/api/marketplace')
def marketplace_list(principal: Principal = Depends(require_permission('resources:read'))):
    return marketplace.list_manifests()


@app.post('/api/marketplace/install-plan')
def marketplace_install(body: MarketplaceInstallRequest, request: Request,
                        principal: Principal = Depends(require_permission('job:create'))):
    try:
        plan = marketplace.install_plan(body.name, principal.tenant)
    except marketplace.MarketplaceError as exc:
        status = 404 if 'unknown plugin' in str(exc).lower() else 400
        raise HTTPException(status, str(exc))
    log_event(
        user=principal.subject,
        action='plugin_install_plan',
        resource=body.name,
        details={'executed': plan['executed']},
        tenant=principal.tenant,
        request=request,
    )
    return plan


@app.get('/api/deployment-modes')
def deployment_mode_list(principal: Principal = Depends(require_permission('resources:read'))):
    return deployment_modes.list_modes()


@app.get('/api/deployment-modes/{name}')
def deployment_mode_render(name: str,
                           principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return deployment_modes.render_mode(name, principal.tenant)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@app.get('/api/sbom')
def sbom_get(principal: Principal = Depends(require_permission('resources:read'))):
    return sbom.generate_sbom()


@app.post('/api/apply/plans')
def apply_plan_create(body: ApplyPlanRequest, request: Request,
                      principal: Principal = Depends(require_permission('job:create'))):
    try:
        plan = apply_module.create_plan(
            principal.tenant, body.name, body.steps, body.context
        )
    except apply_module.ApplyError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'apply_plan_created', plan.id,
        {'name': plan.name, 'steps': len(plan.steps), 'fingerprint': apply_module.plan_fingerprint(plan)},
        request,
    )
    return plan.to_dict()


@app.get('/api/apply/plans')
def apply_plan_list(principal: Principal = Depends(require_permission('job:read'))):
    return apply_module.list_plans(principal.tenant)


@app.get('/api/apply/plans/{plan_id}')
def apply_plan_get(plan_id: str,
                   principal: Principal = Depends(require_permission('job:read'))):
    try:
        return apply_module.plan_status(plan_id, principal.tenant)
    except apply_module.PlanNotFound as exc:
        raise HTTPException(404, str(exc))


@app.post('/api/apply/approvals')
def apply_approval_issue(body: ApplyApprovalRequest, request: Request,
                         principal: Principal = Depends(require_permission('job:create'))):
    try:
        token = apply_module.issue_apply_token(
            body.plan_id, principal, ttl_seconds=body.ttl_seconds
        )
    except apply_module.PlanNotFound as exc:
        raise HTTPException(404, str(exc))
    except apply_module.ApplyError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'apply_approval_issued', body.plan_id,
        {'tool': token.get('tool'), 'expires_at': token.get('expires_at')},
        request,
    )
    return token


@app.post('/api/apply/plans/{plan_id}/approve')
def apply_plan_approve(plan_id: str, body: ApplyConfirmRequest, request: Request,
                       principal: Principal = Depends(require_permission('job:create'))):
    before = apply_module.apply_store.get(plan_id, principal.tenant)
    fingerprint = apply_module.plan_fingerprint(before) if before else None
    try:
        plan = apply_module.approve_plan(
            plan_id, principal, body.approval_token, confirm=body.confirm
        )
    except apply_module.PlanNotFound as exc:
        raise HTTPException(404, str(exc))
    except apply_module.ApplyApprovalRequired as exc:
        raise HTTPException(428, {
            'detail': str(exc), 'requirements': exc.requirements,
        })
    except apply_module.ApplyError as exc:
        message = str(exc)
        status = 403 if ('permission' in message or 'admin' in message) else 400
        raise HTTPException(status, message)
    _chained_audit(
        principal, 'apply_plan_approved', plan_id,
        {'status': plan['status'], 'fingerprint': fingerprint},
        request,
    )
    return plan


@app.post('/api/apply/plans/{plan_id}/execute')
def apply_plan_execute(plan_id: str, body: ApplyExecuteRequest, request: Request,
                       principal: Principal = Depends(require_permission('job:create'))):
    try:
        result = apply_module.execute_plan(
            plan_id, principal, adapter_name=body.adapter
        )
    except apply_module.PlanNotFound as exc:
        raise HTTPException(404, str(exc))
    except apply_module.ApplyError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'apply_plan_executed', plan_id,
        {
            'status': result['status'], 'adapter': result['adapter'],
            'mutating': result['mutating'], 'fingerprint': result['fingerprint'],
        },
        request,
    )
    return result


@app.get('/api/apply/adapters')
def apply_adapters(principal: Principal = Depends(require_permission('job:read'))):
    return apply_module.adapter_registry.list_adapters()


@app.get('/api/provider-apply/capabilities')
def provider_apply_capabilities(
    principal: Principal = Depends(require_permission('resources:read')),
):
    body = provider_apply.capability_matrix()
    body['gates'] = provider_apply.gate_status()
    return body


@app.get('/api/provider-apply/credential-plan')
def provider_apply_credential_plan(
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return provider_apply.credential_plan(principal.tenant)
    except provider_apply.ProviderApplyError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post('/api/provider-apply/adapters/register')
def provider_apply_register(
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    adapters = provider_apply.register_adapters()
    _chained_audit(
        principal, 'provider_apply_adapters_registered', 'provider-apply',
        {'adapters': [item['name'] for item in adapters]}, request,
    )
    return {'registered': [item['name'] for item in adapters], 'adapters': adapters}


@app.get('/api/provider-apply/records')
def provider_apply_records(
    principal: Principal = Depends(require_permission('job:read')),
):
    return provider_apply.records()


@app.post('/api/provider-apply/records/clear')
def provider_apply_records_clear(
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    result = provider_apply.clear_records()
    _chained_audit(
        principal, 'provider_apply_records_cleared', 'provider-apply', {}, request
    )
    return result


@app.post('/api/cost-proof/reconcile')
def cost_proof_reconcile(
    body: CostReconcileRequest,
    request: Request,
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        report = cost_proof.reconcile_focus(
            principal.tenant, body.rows, body.source, body.cost_basis,
            body.threshold_pct, body.expected,
        )
    except cost_proof.CostProofError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'cost_reconciled', 'cost-proof',
        {'id': report['id'], 'passed': report['gate']['passed']}, request,
    )
    return report


@app.get('/api/cost-proof/reconciliations')
def cost_proof_reconciliations(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return cost_proof.reconciliations(principal.tenant)


@app.post('/api/cost-proof/rightsizing/accept')
def cost_proof_rightsizing_accept(
    body: RightsizingAcceptRequest,
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        result = cost_proof.accept_rightsizing(
            principal.tenant, body.recommendation_id, body.idempotency_key,
        )
    except cost_proof.CostProofError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'rightsizing_accepted', 'cost-proof',
        {'plan_id': result['plan']['id'], 'recommendation_id': body.recommendation_id},
        request,
    )
    return result


@app.post('/api/cost-proof/preview/plan')
def cost_proof_preview_plan(
    body: PreviewPlanRequest,
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        result = cost_proof.plan_preview(
            principal.tenant, body.name, body.resources, body.idempotency_key,
            body.max_monthly_usd, body.ttl_seconds,
        )
    except cost_proof.CostProofError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'preview_environment_planned', 'cost-proof',
        {'proof_id': result['proof']['id'], 'plan_id': result['plan']['id']}, request,
    )
    return result


@app.post('/api/cost-proof/preview/verify')
def cost_proof_preview_verify(
    body: PreviewVerifyRequest,
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        proof = cost_proof.verify_preview(
            principal.tenant, body.proof_id, body.observed_states,
        )
    except cost_proof.CostProofError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'preview_environment_verified', 'cost-proof',
        {'proof_id': proof['id'], 'passed': proof['passed']}, request,
    )
    return proof


@app.post('/api/cost-proof/case-study')
def cost_proof_case_study(
    body: CaseStudyRequest,
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        study = cost_proof.build_case_study(
            principal.tenant, body.reconciliation_id, body.assumptions,
            body.verified_savings_usd,
        )
    except cost_proof.CostProofError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'cost_case_study_published', 'cost-proof',
        {'id': study['id'], 'reconciliation_id': body.reconciliation_id}, request,
    )
    return study


@app.get('/api/cost-proof/case-studies')
def cost_proof_case_studies(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return cost_proof.case_studies(principal.tenant)


# ---------------------------------------------------------------------------
# Phase 15 — enterprise identity and persistence
# ---------------------------------------------------------------------------

@app.get('/api/identity/providers')
def identity_providers(
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return identity.provider_plan()
    except identity.IdentityError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post('/api/identity/verify')
def identity_verify(
    body: IdentityVerifyRequest,
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return identity.verify_token(body.provider, body.token)
    except identity.IdentityError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post('/api/identity/scim/provision')
def identity_scim_provision(
    body: ScimProvisionRequest,
    request: Request,
    principal: Principal = Depends(require_permission('tenant:read')),
):
    try:
        result = identity.provision_scim(body.provider, body.resource, body.tenant)
    except identity.IdentityError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'identity_provisioned', 'identity',
        {'id': result['id'], 'tenant': result['tenant'], 'role': result['role']}, request,
    )
    return result


@app.get('/api/identity/users')
def identity_users(
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return identity.users(principal.tenant)
    except identity.IdentityError as exc:
        raise HTTPException(exc.status, str(exc))


@app.get('/api/postgres/migration-plan')
def postgres_migration_plan(
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return postgres.migration_plan()
    except postgres.PostgresError as exc:
        raise HTTPException(500, str(exc))


@app.post('/api/postgres/migration/verify')
def postgres_migration_verify(
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return postgres.verify_sql()
    except postgres.PostgresError as exc:
        raise HTTPException(500, str(exc))


@app.get('/api/persistence/status')
def persistence_status(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return persistence.status({
        'identity': identity.store,
        'tenants': tenants.store,
        'cost_proof': cost_proof._store,
        'intelligence': governed_intelligence.store,
    })


@app.get('/api/tenants')
def tenant_list(
    principal: Principal = Depends(require_permission('tenant:read')),
):
    return tenants.tenants()


@app.post('/api/tenants')
def tenant_create(
    body: TenantCreateRequest,
    request: Request,
    principal: Principal = Depends(require_permission('tenant:read')),
):
    try:
        record = tenants.create(body.name, body.metadata)
    except tenants.TenantError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'tenant_created', 'tenant', {'tenant': record['name']}, request,
    )
    return record


@app.post('/api/tenants/{name}/state')
def tenant_state(
    name: str,
    body: TenantStateRequest,
    request: Request,
    principal: Principal = Depends(require_permission('tenant:read')),
):
    try:
        record = tenants.set_state(name, body.enabled)
    except tenants.TenantError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'tenant_state_changed', 'tenant',
        {'tenant': record['name'], 'status': record['status']}, request,
    )
    return record


@app.get('/api/tenants/{name}/export')
def tenant_export(
    name: str,
    principal: Principal = Depends(require_permission('tenant:read')),
):
    try:
        return tenants.archive_export(name)
    except tenants.TenantError as exc:
        raise HTTPException(exc.status, str(exc))


@app.delete('/api/tenants/{name}')
def tenant_delete(
    name: str,
    request: Request,
    confirm: bool = False,
    principal: Principal = Depends(require_permission('tenant:read')),
):
    try:
        result = tenants.delete(name, confirm=confirm)
    except tenants.TenantError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'tenant_deleted', 'tenant',
        {'tenant': result['tenant'], 'export_hash': result['export']['content_hash']}, request,
    )
    return result


@app.get('/api/rbac/policies')
def rbac_policies(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return rbac.policies()


@app.post('/api/rbac/decisions')
def rbac_decision(
    body: RbacDecisionRequest,
    principal: Principal = Depends(require_permission('resources:read')),
):
    return rbac.decision(principal, body.resource, body.action, body.metadata)


@app.post('/api/cost-proof/export')
def cost_proof_export(
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return cost_proof.export_bundle(principal.tenant)
    except cost_proof.CostProofError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post('/api/cost-proof/retention')
def cost_proof_retention(
    body: RetentionRequest,
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        result = cost_proof.apply_retention(principal.tenant, body.retention_days)
    except cost_proof.CostProofError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'cost_proof_retention_applied', 'cost-proof',
        {'tenant': result['tenant'], 'removed': result['removed']}, request,
    )
    return result


# Phase 16 — governed intelligence
@app.get('/api/intelligence/status')
def intelligence_status(
    request: Request,
    principal: Principal = Depends(require_permission('resources:read')),
):
    result = governed_intelligence.status(principal.tenant)
    _audit_intelligence_route(
        request, principal, 'intelligence_status_read',
        details={'tool_count': len(result.get('tools', []))},
    )
    return result


@app.get('/api/intelligence/sources')
def intelligence_sources(
    request: Request,
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        result = governed_intelligence.source_descriptors(principal.tenant)
    except governed_intelligence.IntelligenceError as exc:
        raise HTTPException(exc.status, str(exc))
    _audit_intelligence_route(
        request, principal, 'intelligence_sources_read',
        details={'source_count': len(result)},
    )
    return result


@app.get('/api/intelligence/tools')
def intelligence_tools(
    request: Request,
    principal: Principal = Depends(require_permission('resources:read')),
):
    tools = []
    for name in governed_intelligence.TOOL_NAMES:
        tool = mcp.tool_registry.describe(name)
        if tool['permission'] in principal.permissions:
            tools.append(tool)
    _audit_intelligence_route(
        request, principal, 'intelligence_tools_read',
        details={'tool_count': len(tools)},
    )
    return tools


@app.post('/api/intelligence/query')
def intelligence_query(
    body: IntelligenceQueryRequest,
    request: Request,
    principal: Principal = Depends(require_permission('resources:read')),
):
    arguments = {'question': body.question, 'sources': body.sources}
    try:
        result = mcp.call_tool('intelligence_query', arguments, principal)
    except mcp.ApprovalRequired as exc:
        _audit_tool_attempt(
            request, principal, 'intelligence_query', arguments,
            'approval_required',
        )
        raise HTTPException(428, {
            'detail': str(exc),
            'requirements': exc.requirements,
        })
    except mcp.ToolError as exc:
        _audit_tool_attempt(
            request, principal, 'intelligence_query', arguments, 'error'
        )
        status = 403 if 'permission' in str(exc).lower() else 400
        raise HTTPException(status, str(exc))
    _audit_tool_call(request, principal, arguments, result)
    return result['result']


@app.post('/api/intelligence/propose')
def intelligence_propose(
    body: IntelligenceProposalRequest,
    request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    arguments = {
        'name': body.name,
        'steps': body.steps,
        'context': body.context,
        'question_hash': body.question_hash,
    }
    try:
        result = mcp.call_tool(
            'intelligence_propose', arguments, principal,
            approval_token=body.approval_token,
        )
    except mcp.ApprovalRequired as exc:
        _audit_tool_attempt(
            request, principal, governed_intelligence.PROPOSE_TOOL, arguments,
            'approval_required', body.approval_token,
        )
        raise HTTPException(428, {
            'detail': str(exc),
            'requirements': exc.requirements,
        })
    except mcp.ToolError as exc:
        _audit_tool_attempt(
            request, principal, governed_intelligence.PROPOSE_TOOL, arguments, 'error',
            body.approval_token,
        )
        status = 403 if 'permission' in str(exc).lower() else 400
        raise HTTPException(status, str(exc))
    _audit_tool_call(request, principal, arguments, result, body.approval_token)
    return result['result']


@app.get('/api/intelligence/eval')
def intelligence_eval(
    request: Request,
    principal: Principal = Depends(require_permission('audit:read')),
):
    result = governed_intelligence.last_eval(principal.tenant)
    if result is None:
        payload = {
            'format': governed_intelligence.FORMAT,
            'tenant': principal.tenant,
            'suite': 'phase16-offline-governance-v1',
            'status': 'not_run',
            'read_only': True,
        }
        _audit_intelligence_route(
            request, principal, 'intelligence_eval_read',
            details={'status': 'not_run'},
        )
        return payload
    _audit_intelligence_route(
        request, principal, 'intelligence_eval_read',
        details={'status': 'available', 'passed': result.get('passed')},
    )
    return result


@app.post('/api/intelligence/eval/run')
def intelligence_eval_run(
    request: Request,
    principal: Principal = Depends(require_permission('audit:read')),
):
    try:
        result = governed_intelligence.evaluate(principal.tenant)
    except governed_intelligence.IntelligenceError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'intelligence_eval_run', 'intelligence',
        {
            'passed': result['passed'],
            'case_count': result['case_count'],
            'failed_count': result['failed_count'],
        },
        request,
    )
    return result


def _not_found_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return 'not found' in message or 'unknown' in message or 'no such' in message


@app.post('/api/snapshots')
def snapshot_create(body: SnapshotRequest, request: Request,
                    principal: Principal = Depends(require_permission('resources:read'))):
    try:
        snapshot = snapshots.create_snapshot(principal.tenant, name=body.name)
    except snapshots.SnapshotError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'snapshot_created', snapshot.id,
        {'name': snapshot.name, 'resource_count': len(snapshot.resources)}, request,
    )
    return snapshot.to_dict()


@app.get('/api/snapshots')
def snapshot_list(principal: Principal = Depends(require_permission('resources:read'))):
    return snapshots.list_snapshots(principal.tenant)


@app.get('/api/snapshots/latest')
def snapshot_latest(principal: Principal = Depends(require_permission('resources:read'))):
    snapshot = snapshots.latest(principal.tenant)
    if snapshot is None:
        raise HTTPException(404, 'no snapshots for this tenant')
    return snapshot.to_dict()


@app.get('/api/snapshots/diff-latest')
def snapshot_diff_latest(principal: Principal = Depends(require_permission('resources:read'))):
    return snapshots.diff_latest(principal.tenant)


@app.post('/api/snapshots/diff')
def snapshot_diff(body: SnapshotDiffRequest,
                  principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return snapshots.diff_snapshots(
            principal.tenant,
            from_id=body.from_id or None,
            to_id=body.to_id or None,
        )
    except snapshots.SnapshotError as exc:
        raise HTTPException(404 if _not_found_error(exc) else 400, str(exc))


@app.get('/api/snapshots/{snapshot_id}')
def snapshot_get(snapshot_id: str,
                 principal: Principal = Depends(require_permission('resources:read'))):
    snapshot = snapshots.get_snapshot(snapshot_id, principal.tenant)
    if snapshot is None:
        raise HTTPException(404, 'snapshot not found')
    return snapshot.to_dict()


@app.get('/api/ownership')
def ownership_get(principal: Principal = Depends(require_permission('resources:read'))):
    return ownership.ownership_map(principal.tenant)


@app.get('/api/ownership/costs')
def ownership_costs(principal: Principal = Depends(require_permission('resources:read'))):
    return ownership.cost_by_owner(principal.tenant)


@app.get('/api/views')
def view_list(principal: Principal = Depends(require_permission('resources:read'))):
    return view_sharing.visible_views(
        principal.tenant, principal.subject, principal.role
    )


@app.post('/api/views')
def view_save(body: ViewSaveRequest, request: Request,
              principal: Principal = Depends(require_permission('job:create'))):
    try:
        view = ownership.save_view(
            principal.tenant, body.name, body.filters, body.description
        )
    except ownership.OwnershipError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'view_saved', body.name,
        {'filters': sorted(body.filters.keys())}, request,
    )
    return view


@app.get('/api/views/{name}/run')
def view_run(name: str, principal: Principal = Depends(require_permission('resources:read'))):
    try:
        view_sharing.ensure_read(
            principal.tenant, name, principal.subject, principal.role
        )
        return ownership.run_view(principal.tenant, name)
    except view_sharing.SharingError as exc:
        raise HTTPException(exc.status, str(exc))
    except ownership.OwnershipError as exc:
        raise HTTPException(404 if _not_found_error(exc) else 400, str(exc))


@app.delete('/api/views/{name}')
def view_delete(name: str, request: Request,
                principal: Principal = Depends(require_permission('job:create'))):
    try:
        view_sharing.ensure_write(
            principal.tenant, name, principal.subject, principal.role
        )
    except view_sharing.SharingError as exc:
        raise HTTPException(exc.status, str(exc))
    if not ownership.delete_view(principal.tenant, name):
        raise HTTPException(404, 'view not found')
    _chained_audit(principal, 'view_deleted', name, {}, request)
    return {'deleted': name, 'tenant': principal.tenant}


@app.get('/api/views/{name}/access')
def view_access(name: str,
                principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return view_sharing.access(
            principal.tenant, name, principal.subject, principal.role
        )
    except view_sharing.SharingError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post('/api/views/{name}/share')
def view_share(name: str, body: ViewShareRequest, request: Request,
               principal: Principal = Depends(require_permission('job:create'))):
    try:
        result = view_sharing.share_view(
            principal.tenant, name, body.visibility,
            shared_with=body.shared_with, owner=body.owner,
            subject=principal.subject, role=principal.role,
        )
    except view_sharing.SharingError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'view_shared', name,
        {'visibility': body.visibility, 'roles': body.shared_with or []}, request,
    )
    return result


@app.post('/api/views/{name}/claim')
def view_claim(name: str, request: Request,
               principal: Principal = Depends(require_permission('job:create'))):
    try:
        result = view_sharing.claim_view(
            principal.tenant, name, principal.subject, principal.role
        )
    except view_sharing.SharingError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(principal, 'view_claimed', name, {}, request)
    return result


@app.get('/api/relationships')
def relationship_graph(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return relationships.build_graph(principal.tenant)


@app.get('/api/relationships/neighbors/{resource_id}')
def relationship_neighbors(
    resource_id: str,
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return relationships.neighbors(principal.tenant, resource_id)
    except relationships.RelationshipsError as exc:
        raise HTTPException(exc.status, str(exc))


@app.get('/api/relationships/paths')
def relationship_paths(
    source: str, target: str, max_depth: int = 8,
    principal: Principal = Depends(require_permission('resources:read')),
):
    try:
        return relationships.paths(
            principal.tenant, source, target, max_depth=max_depth
        )
    except relationships.RelationshipsError as exc:
        raise HTTPException(exc.status, str(exc))


@app.get('/api/relationships/cycles')
def relationship_cycles(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return relationships.cycles(principal.tenant)


@app.get('/api/discovery/sources')
def discovery_source_list(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return discovery.list_sources(principal.tenant)


@app.post('/api/discovery/sources')
def discovery_source_create(
    body: DiscoverySourceRequest, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        source = discovery.create_source(
            principal.tenant, body.name, body.kind,
            scope=body.scope, description=body.description,
            admin=(principal.role == 'admin'),
        )
    except discovery.DiscoveryError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'discovery_source_created', body.name,
        {'kind': body.kind}, request,
    )
    return source


@app.delete('/api/discovery/sources/{name}')
def discovery_source_delete(
    name: str, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        deleted = discovery.delete_source(
            name, principal.tenant, admin=(principal.role == 'admin')
        )
    except discovery.DiscoveryError as exc:
        raise HTTPException(exc.status, str(exc))
    if not deleted:
        raise HTTPException(404, 'discovery source not found')
    _chained_audit(principal, 'discovery_source_deleted', name, {}, request)
    return {'deleted': name, 'tenant': principal.tenant}


@app.post('/api/discovery/plan')
def discovery_plan(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return discovery.plan(principal.tenant)


@app.get('/api/trust/keys')
def trust_key_list(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return trust.list_keys()


@app.post('/api/trust/keys')
def trust_key_register(
    body: TrustKeyRequest, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        key = trust.register_key(
            body.kid, body.public_key_pem, status=body.status,
            checksum=body.checksum,
        )
    except trust.TrustError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(principal, 'trust_key_registered', body.kid, {}, request)
    return key


@app.post('/api/trust/keys/{kid}/revoke')
def trust_key_revoke(
    kid: str, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        result = trust.revoke_key(kid)
    except trust.TrustError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(principal, 'trust_key_revoked', kid, {}, request)
    return result


@app.post('/api/trust/bundles/{name}/sign')
def trust_bundle_sign(
    name: str, body: BundleSignRequest, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        token = trust.sign_bundle(name, body.kid, body.private_key_pem)
    except trust.TrustError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'policy_bundle_signed', name, {'kid': body.kid}, request
    )
    return token


@app.post('/api/trust/bundles/{name}/verify')
def trust_bundle_verify(
    name: str, body: SignatureVerifyRequest,
    principal: Principal = Depends(require_permission('resources:read')),
):
    return trust.verify_bundle_signature(name, body.token)


@app.post('/api/trust/bundles/{name}/apply')
def trust_bundle_apply(
    name: str, body: SignatureVerifyRequest, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        result = trust.apply_signature(name, body.token)
    except trust.TrustError as exc:
        raise HTTPException(exc.status, str(exc))
    policy_bundles.set_bundle_trust(name, 'signed')
    _chained_audit(
        principal, 'policy_bundle_signature_applied', name,
        {'kid': result.get('kid', '')}, request,
    )
    return result


@app.get('/api/trust/bundles/{name}/status')
def trust_bundle_status(
    name: str,
    principal: Principal = Depends(require_permission('resources:read')),
):
    return trust.effective_tier(
        name, attested=(name in attestation.ATTESTED)
    )


@app.post('/api/trust/authority/fetch-plan')
def trust_authority_plan(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return trust.authority_plan()


@app.get('/api/policy-engines')
def policy_engine_list(
    principal: Principal = Depends(require_permission('resources:read')),
):
    return policy_engines.list_engines()


@app.post('/api/policy-engines')
def policy_engine_register(
    body: EngineRegisterRequest, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        engine = policy_engines.register_engine(
            body.name, body.kind, body.endpoint,
            enabled=body.enabled, description=body.description,
        )
    except policy_engines.EngineError as exc:
        raise HTTPException(exc.status, str(exc))
    _chained_audit(
        principal, 'policy_engine_registered', body.name,
        {'kind': body.kind, 'enabled': body.enabled}, request,
    )
    return engine


@app.delete('/api/policy-engines/{name}')
def policy_engine_delete(
    name: str, request: Request,
    principal: Principal = Depends(require_permission('job:create')),
):
    if not policy_engines.delete_engine(name):
        raise HTTPException(404, 'policy engine not found')
    _chained_audit(principal, 'policy_engine_deleted', name, {}, request)
    return {'deleted': name, 'tenant': principal.tenant}


@app.post('/api/policy-engines/{name}/evaluate')
def policy_engine_evaluate(
    name: str, body: EngineEvaluateRequest,
    principal: Principal = Depends(require_permission('job:create')),
):
    try:
        return policy_engines.evaluate(
            principal.tenant, name, resources=body.resources
        )
    except policy_engines.EngineError as exc:
        raise HTTPException(exc.status, str(exc))


@app.get('/api/drift-rules')
def drift_rule_list(principal: Principal = Depends(require_permission('resources:read'))):
    return drift_rules.drift_rule_registry.list_rules()


@app.post('/api/drift/check')
def drift_check(principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return drift_rules.run_drift_check(principal.tenant)
    except drift_rules.DriftRuleError as exc:
        raise HTTPException(400, str(exc))


@app.get('/api/policy-bundles')
def policy_bundle_list(principal: Principal = Depends(require_permission('resources:read'))):
    return policy_bundles.list_bundles()


@app.post('/api/policy-bundles')
def policy_bundle_register(body: dict, request: Request,
                           principal: Principal = Depends(require_permission('job:create'))):
    try:
        bundle = policy_bundles.register_bundle(body)
    except policy_bundles.BundleError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'policy_bundle_registered', bundle.name,
        {'version': bundle.version, 'trust': bundle.trust}, request,
    )
    return bundle.to_dict()


@app.get('/api/policy-bundles/{name}')
def policy_bundle_get(name: str,
                      principal: Principal = Depends(require_permission('resources:read'))):
    bundle = policy_bundles.get_bundle(name)
    if bundle is None:
        raise HTTPException(404, 'policy bundle not found')
    return bundle.to_dict()


@app.post('/api/policy-bundles/{name}/evaluate')
def policy_bundle_evaluate(name: str,
                           principal: Principal = Depends(require_permission('resources:read'))):
    try:
        attestation.require_attested(name)
        trust.require_tier(
            name, trust.required_tier(),
            attested=(name in attestation.ATTESTED),
        )
        return policy_bundles.evaluate_bundle(name, principal.tenant)
    except (attestation.AttestationError, trust.TrustError) as exc:
        raise HTTPException(403, str(exc))
    except policy_bundles.BundleError as exc:
        raise HTTPException(404 if _not_found_error(exc) else 400, str(exc))


@app.get('/api/policy-bundles/{name}/export')
def policy_bundle_export(name: str,
                         principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return policy_bundles.export_bundle(name)
    except policy_bundles.BundleError as exc:
        raise HTTPException(404 if _not_found_error(exc) else 400, str(exc))


@app.delete('/api/policy-bundles/{name}')
def policy_bundle_delete(name: str, request: Request,
                         principal: Principal = Depends(require_permission('job:create'))):
    if not policy_bundles.delete_bundle(name):
        raise HTTPException(404, 'policy bundle not found')
    _chained_audit(principal, 'policy_bundle_deleted', name, {}, request)
    return {'deleted': name, 'tenant': principal.tenant}


@app.post('/api/policy-bundles/{name}/attest')
def policy_bundle_attest(name: str, request: Request,
                         principal: Principal = Depends(require_permission('job:create'))):
    try:
        token = attestation.attest_bundle(name)
    except attestation.AttestationError as exc:
        raise HTTPException(404 if _not_found_error(exc) else 400, str(exc))
    _chained_audit(principal, 'policy_bundle_attested', name,
                   {'tier': token['tier']}, request)
    return token


@app.post('/api/policy-bundles/{name}/apply-attestation')
def policy_bundle_apply_attestation(name: str, body: AttestationVerifyRequest,
                                    request: Request,
                                    principal: Principal = Depends(require_permission('job:create'))):
    try:
        attestation.apply_attestation(name, body.token)
    except attestation.AttestationError as exc:
        raise HTTPException(404 if _not_found_error(exc) else 400, str(exc))
    _chained_audit(principal, 'policy_bundle_attestation_applied', name, {}, request)
    return {'applied': True, 'bundle': name}


@app.post('/api/policy-bundles/{name}/verify-attestation')
def policy_bundle_verify_attestation(
    name: str, body: AttestationVerifyRequest,
    principal: Principal = Depends(require_permission('resources:read')),
):
    return attestation.verify_bundle_attestation(name, body.token)


@app.get('/api/evidence/pack')
def evidence_pack_get(principal: Principal = Depends(require_permission('resources:read'))):
    try:
        return evidence.build_evidence_pack(principal.tenant)
    except evidence.EvidenceError as exc:
        raise HTTPException(400, str(exc))


@app.post('/api/evidence/verify')
def evidence_pack_verify(body: dict,
                         principal: Principal = Depends(require_permission('resources:read'))):
    return evidence.verify_evidence_pack(body)


@app.get('/api/schedules')
def schedule_list(principal: Principal = Depends(require_permission('job:read'))):
    return scheduler.list_schedules(principal.tenant)


@app.post('/api/schedules')
def schedule_create(body: ScheduleCreateRequest, request: Request,
                    principal: Principal = Depends(require_permission('job:create'))):
    try:
        item = scheduler.create_schedule(
            principal.tenant, body.kind, body.interval_seconds,
            sinks=body.sinks, severity_threshold=body.severity_threshold,
            description=body.description,
        )
    except scheduler.SchedulerError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(
        principal, 'schedule_created', item.id,
        {'kind': item.kind, 'interval_seconds': item.interval_seconds}, request,
    )
    return item.to_dict()


@app.get('/api/schedules/{schedule_id}')
def schedule_get(schedule_id: str,
                 principal: Principal = Depends(require_permission('job:read'))):
    item = scheduler.get_schedule(schedule_id, principal.tenant)
    if item is None:
        raise HTTPException(404, 'schedule not found')
    return item.to_dict()


@app.delete('/api/schedules/{schedule_id}')
def schedule_delete(schedule_id: str, request: Request,
                    principal: Principal = Depends(require_permission('job:create'))):
    if not scheduler.delete_schedule(schedule_id, principal.tenant):
        raise HTTPException(404, 'schedule not found')
    _chained_audit(principal, 'schedule_deleted', schedule_id, {}, request)
    return {'deleted': schedule_id, 'tenant': principal.tenant}


@app.post('/api/schedules/{schedule_id}/enable')
def schedule_enable(schedule_id: str, body: ScheduleEnableRequest, request: Request,
                    principal: Principal = Depends(require_permission('job:create'))):
    try:
        item = scheduler.set_enabled(schedule_id, principal.tenant, body.enabled)
    except scheduler.SchedulerError as exc:
        raise HTTPException(404 if _not_found_error(exc) else 400, str(exc))
    _chained_audit(
        principal, 'schedule_enabled', schedule_id, {'enabled': body.enabled}, request
    )
    return item.to_dict()


@app.get('/api/schedules/{schedule_id}/runs')
def schedule_runs(schedule_id: str,
                  principal: Principal = Depends(require_permission('job:read'))):
    return scheduler.list_runs(principal.tenant, schedule_id=schedule_id)


@app.get('/api/scheduler/status')
def scheduler_status(principal: Principal = Depends(require_permission('job:read'))):
    return scheduler.status()


@app.post('/api/scheduler/tick')
def scheduler_tick(principal: Principal = Depends(require_permission('job:create'))):
    return scheduler.process_due()


@app.post('/api/scheduler/start')
def scheduler_start(body: SchedulerStartRequest, request: Request,
                    principal: Principal = Depends(require_permission('job:create'))):
    try:
        scheduler.start(poll_seconds=body.poll_seconds)
    except scheduler.SchedulerError as exc:
        raise HTTPException(400, str(exc))
    _chained_audit(principal, 'scheduler_started', 'scheduler', {}, request)
    return scheduler.status()


@app.post('/api/scheduler/stop')
def scheduler_stop(request: Request,
                   principal: Principal = Depends(require_permission('job:create'))):
    scheduler.stop()
    _chained_audit(principal, 'scheduler_stopped', 'scheduler', {}, request)
    return scheduler.status()


@app.get('/api/alerts')
def alert_list(principal: Principal = Depends(require_permission('job:read'))):
    return alert_module.recent_alerts(principal.tenant)


@app.get('/api/handlers')
def handlers(principal: Principal = Depends(require_permission('job:read'))):
    return list_handlers()


def _parse_metadata(raw: Optional[str]) -> dict:
    """Parse the JSON metadata query param into a dict.

    FastAPI does not decode a JSON object from a single query value here, so we
    parse it explicitly. Metadata doubles as handler input: it is stored on the
    job metadata (for flags like ``dry_run``) and merged into the job payload
    (where the handler reads its arguments).
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise HTTPException(400, 'metadata must be a JSON object')
    if not isinstance(value, dict):
        raise HTTPException(400, 'metadata must be a JSON object')
    return value


@app.get('/api/jobs')
def jobs(principal: Principal = Depends(require_permission('job:read'))):
    return queue.list(principal.tenant)


@app.post('/api/jobs/{kind}')
def enqueue(kind: str, request: Request,
            principal: Principal = Depends(require_permission('job:create')),
            max_attempts: int = 3, idempotency_key: Optional[str] = None,
            priority: str = 'normal', metadata: Optional[str] = None):
    if max_attempts < 1 or max_attempts > 10:
        raise HTTPException(400, 'max_attempts must be 1..10')
    if get_handler(kind) is None:
        raise HTTPException(400, 'Unsupported job type')
    parsed_metadata = _parse_metadata(metadata)
    preview = estimates.estimate_job(kind, parsed_metadata)
    approval = _cost_approval(principal.tenant, float(preview['estimated_usd']))
    if approval['requires_approval'] and not bool(parsed_metadata.get('cost_approved')):
        raise HTTPException(428, {**approval, 'cost_preview': preview})
    payload = {'tenant': principal.tenant, **parsed_metadata}
    j = queue.enqueue(kind, payload, max_attempts, idempotency_key, priority, parsed_metadata)
    log_event(
        user=principal.subject,
        action='job_enqueue',
        resource=j['id'],
        details={'kind': kind, 'tenant': principal.tenant, 'priority': priority},
        tenant=principal.tenant,
        request=request,
    )
    response = dict(j)
    response['cost_preview'] = preview
    response['cost_approval'] = approval
    return response


@app.get('/api/jobs/{jid}')
def job(jid: str, principal: Principal = Depends(require_permission('job:read'))):
    j = queue.get(jid)
    if not j:
        raise HTTPException(404, 'Job not found')
    if j['payload']['tenant'] != principal.tenant:
        raise HTTPException(403, 'Cross-tenant access denied')
    return j


@app.post('/api/jobs/{jid}/cancel')
def cancel(jid: str, request: Request,
           principal: Principal = Depends(require_permission('job:cancel'))):
    j = queue.get(jid)
    if not j:
        raise HTTPException(404, 'Job not found')
    if j['payload']['tenant'] != principal.tenant:
        raise HTTPException(403, 'Cross-tenant access denied')
    j = queue.cancel(jid)
    log_event(
        user=principal.subject,
        action='job_cancel',
        resource=jid,
        details={'tenant': principal.tenant},
        tenant=principal.tenant,
        request=request,
    )
    return j


@app.post('/api/jobs/{jid}/retry')
def retry(jid: str, request: Request,
          principal: Principal = Depends(require_permission('job:retry'))):
    j = queue.get(jid)
    if not j:
        raise HTTPException(404, 'Job not found')
    if j['payload']['tenant'] != principal.tenant:
        raise HTTPException(403, 'Cross-tenant access denied')
    try:
        j = queue.retry(jid)
    except ValueError:
        raise HTTPException(400, 'Job not in dead_letter state')
    log_event(
        user=principal.subject,
        action='job_retry',
        resource=jid,
        details={'tenant': principal.tenant},
        tenant=principal.tenant,
        request=request,
    )
    return j


@app.post('/api/worker/run-one')
def run_one(principal: Principal = Depends(require_permission('worker:control'))):
    from app.workers.worker import process_one
    return process_one() or {'status': 'idle'}


@app.get('/api/worker/status')
def worker_status(principal: Principal = Depends(require_permission('worker:status'))):
    from app.workers.worker import get_status
    return get_status()
