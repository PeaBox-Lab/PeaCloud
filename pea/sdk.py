"""Synchronous Python client for the PeaCloud HTTP API.

Authentication is explicit: either a bearer ``token`` (production) or *both*
``role`` and ``tenant`` (dev mode).  No credentials are ever invented.
"""

import json
from typing import Any, Dict, List, Optional, Union

import httpx

DEFAULT_BASE_URL = 'http://localhost:8000'


class PeaCloudError(Exception):
    """Raised when the PeaCloud API returns an error response."""

    def __init__(self, status_code: int, detail: Any) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f'PeaCloud API error {status_code}: {detail}')


class PeaCloudClient:
    """Small wrapper around :class:`httpx.Client` for the PeaCloud API.

    ``client`` may be supplied to customise transport or pooling (tests can
    pass an ``httpx.Client`` using ``httpx.MockTransport``).  Authentication
    headers are applied to every request by this wrapper, regardless of the
    headers configured on an injected client.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: Optional[str] = None,
        role: Optional[str] = None,
        tenant: Optional[str] = None,
        client: Optional[httpx.Client] = None,
    ) -> None:
        self.base_url = base_url.rstrip('/')
        self.headers: Dict[str, str] = {'Accept': 'application/json'}
        if token:
            self.headers['Authorization'] = f'Bearer {token}'
        elif role and tenant:
            self.headers['X-Role'] = role
            self.headers['X-Tenant'] = tenant
        self._client = client if client is not None else httpx.Client(timeout=10.0)

    # ------------------------------------------------------------------
    # Plumbing
    # ------------------------------------------------------------------
    @property
    def client(self) -> httpx.Client:
        return self._client

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> 'PeaCloudClient':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _url(self, path: str) -> str:
        return f'{self.base_url}/api/{path.lstrip("/")}'

    @staticmethod
    def _error_detail(response: httpx.Response) -> Any:
        try:
            payload = response.json()
        except ValueError:
            return response.text
        if isinstance(payload, dict) and 'detail' in payload:
            return payload['detail']
        return payload

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        raw: bool = False,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Any:
        response = self._client.request(
            method, self._url(path), headers=self.headers, params=params, json=json_body
        )
        if response.status_code >= 400:
            raise PeaCloudError(response.status_code, self._error_detail(response))
        if raw:
            return response.text
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return response.text

    # ------------------------------------------------------------------
    # API surface
    # ------------------------------------------------------------------
    def health(self) -> Dict[str, Any]:
        return self._request('GET', 'health')

    def resources(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'resources')

    def handlers(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'handlers')

    def inventory_sources(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'inventory/sources')

    def refresh_inventory(self) -> Dict[str, Any]:
        return self._request('POST', 'inventory/refresh')

    def findings(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'findings')

    def policies(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'policies')

    def query(self, sql: str, limit: int = 200) -> Dict[str, Any]:
        return self._request('POST', 'query', json_body={'sql': sql, 'limit': limit})

    def query_examples(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'query/examples')

    def cost_summary(self) -> Dict[str, Any]:
        return self._request('GET', 'costs/summary')

    def cost_anomalies(self, threshold_pct: float = 30.0) -> List[Dict[str, Any]]:
        return self._request('GET', 'costs/anomalies', params={'threshold_pct': threshold_pct})

    def cost_allocation(self) -> Dict[str, Any]:
        return self._request('GET', 'costs/allocation')

    def cost_ledger(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'costs/ledger')

    def cost_ledger_totals(self) -> Dict[str, Any]:
        return self._request('GET', 'costs/ledger/totals')

    def budgets(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'budgets')

    def budget_config(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'budgets/config')

    def cost_estimate(self, **payload: Any) -> Dict[str, Any]:
        return self._request('POST', 'costs/estimate', json_body=payload)

    def rightsizing(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'rightsizing')

    def refresh_rightsizing(self) -> Dict[str, Any]:
        return self._request('POST', 'rightsizing/refresh')

    def jobs(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'jobs')

    def job(self, job_id: str) -> Dict[str, Any]:
        return self._request('GET', f'jobs/{job_id}')

    def enqueue(
        self,
        kind: str,
        max_attempts: int = 3,
        idempotency_key: Optional[str] = None,
        priority: str = 'normal',
        metadata: Optional[Union[Dict[str, Any], List[Any], str]] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            'max_attempts': max_attempts,
            'priority': priority,
        }
        if idempotency_key is not None:
            params['idempotency_key'] = idempotency_key
        if metadata is not None:
            params['metadata'] = (
                json.dumps(metadata) if isinstance(metadata, (dict, list)) else metadata
            )
        return self._request('POST', f'jobs/{kind}', params=params)

    def cancel(self, job_id: str) -> Dict[str, Any]:
        return self._request('POST', f'jobs/{job_id}/cancel')

    def retry(self, job_id: str) -> Dict[str, Any]:
        return self._request('POST', f'jobs/{job_id}/retry')

    def worker_status(self) -> Dict[str, Any]:
        return self._request('GET', 'worker/status')

    def run_one(self) -> Dict[str, Any]:
        return self._request('POST', 'worker/run-one')

    def metrics(self) -> str:
        """Return the raw Prometheus text exposition (not parsed JSON)."""
        return self._request('GET', 'metrics', raw=True)

    def audit(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'audit')

    def audit_export(self, format: str = 'json') -> Any:
        return self._request('GET', 'audit/export', params={'format': format}, raw=format != 'json')

    def catalog_templates(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'catalog/templates')

    def request_environment(self, **payload: Any) -> Dict[str, Any]:
        return self._request('POST', 'catalog/request', json_body=payload)

    def workflows(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'workflows')

    def create_workflow(self, name: str, steps: List[Dict[str, Any]],
                        context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._request(
            'POST', 'workflows',
            json_body={'name': name, 'steps': steps, 'context': context or {}},
        )

    def workflow(self, workflow_id: str) -> Dict[str, Any]:
        return self._request('GET', f'workflows/{workflow_id}')

    def workflow_status(self, workflow_id: str) -> Dict[str, Any]:
        return self._request('GET', f'workflows/{workflow_id}/status')

    def approve_step(self, workflow_id: str, step_id: str,
                     approver: str = 'user') -> Dict[str, Any]:
        return self._request(
            'POST', f'workflows/{workflow_id}/approve',
            json_body={'step_id': step_id, 'approver': approver},
        )

    def execute_workflow(self, workflow_id: str, dry_run: bool = True,
                         approved: bool = False) -> Dict[str, Any]:
        return self._request(
            'POST', f'workflows/{workflow_id}/execute',
            json_body={'dry_run': dry_run, 'approved': approved},
        )

    def integrations(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'integrations')

    def generate_integration(self, kind: str, spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._request('POST', 'integrations/generate', json_body={'kind': kind, 'spec': spec or {}})

    def mcp_tools(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'mcp/tools')

    def issue_mcp_approval(self, tool: str, arguments: Optional[Dict[str, Any]] = None,
                           ttl_seconds: int = 300) -> Dict[str, Any]:
        return self._request(
            'POST', 'mcp/approvals',
            json_body={'tool': tool, 'arguments': arguments or {}, 'ttl_seconds': ttl_seconds},
        )

    def call_mcp_tool(self, tool: str, arguments: Optional[Dict[str, Any]] = None,
                      approval_token: Optional[str] = None) -> Dict[str, Any]:
        return self._request(
            'POST', 'mcp/call',
            json_body={
                'tool': tool,
                'arguments': arguments or {},
                'approval_token': approval_token,
            },
        )

    def ask(self, question: str) -> Dict[str, Any]:
        return self._request('POST', 'ask', json_body={'question': question})

    def runbooks(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'runbooks')

    def propose_remediation(self, evidence: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._request('POST', 'runbooks/propose', json_body={'evidence': evidence or {}})

    def marketplace(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'marketplace')

    def install_plan(self, name: str) -> Dict[str, Any]:
        return self._request('POST', 'marketplace/install-plan', json_body={'name': name})

    def deployment_modes(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'deployment-modes')

    def deployment_mode(self, name: str) -> Dict[str, Any]:
        return self._request('GET', f'deployment-modes/{name}')

    def sbom(self) -> Dict[str, Any]:
        return self._request('GET', 'sbom')

    def create_apply_plan(self, name: str, steps: List[Dict[str, Any]],
                          context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._request(
            'POST', 'apply/plans',
            json_body={'name': name, 'steps': steps, 'context': context or {}},
        )

    def issue_apply_approval(self, plan_id: str, ttl_seconds: int = 300) -> Dict[str, Any]:
        return self._request(
            'POST', 'apply/approvals',
            json_body={'plan_id': plan_id, 'ttl_seconds': ttl_seconds},
        )

    def approve_apply_plan(self, plan_id: str, approval_token: str,
                           confirm: bool = False) -> Dict[str, Any]:
        return self._request(
            'POST', f'apply/plans/{plan_id}/approve',
            json_body={'approval_token': approval_token, 'confirm': confirm},
        )

    def execute_apply_plan(self, plan_id: str, adapter: str = 'dry-run') -> Dict[str, Any]:
        return self._request(
            'POST', f'apply/plans/{plan_id}/execute', json_body={'adapter': adapter}
        )

    def apply_plan(self, plan_id: str) -> Dict[str, Any]:
        return self._request('GET', f'apply/plans/{plan_id}')

    def apply_plans(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'apply/plans')

    def apply_adapters(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'apply/adapters')

    def audit_chain(self) -> Dict[str, Any]:
        return self._request('GET', 'audit/chain')

    def verify_audit_chain(self) -> Dict[str, Any]:
        return self._request('POST', 'audit/chain/verify', json_body={})

    def export_audit_chain(self) -> Dict[str, Any]:
        return self._request('GET', 'audit/chain/export')

    def create_snapshot(self, name: str = 'manual') -> Dict[str, Any]:
        return self._request('POST', 'snapshots', json_body={'name': name})

    def snapshots(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'snapshots')

    def latest_snapshot(self) -> Dict[str, Any]:
        return self._request('GET', 'snapshots/latest')

    def snapshot(self, snapshot_id: str) -> Dict[str, Any]:
        return self._request('GET', f'snapshots/{snapshot_id}')

    def diff_snapshots(self, from_id: str = '', to_id: str = '') -> Dict[str, Any]:
        return self._request(
            'POST', 'snapshots/diff',
            json_body={'from_id': from_id, 'to_id': to_id},
        )

    def diff_latest(self) -> Dict[str, Any]:
        return self._request('GET', 'snapshots/diff-latest')

    def ownership_map(self) -> Dict[str, Any]:
        return self._request('GET', 'ownership')

    def ownership_costs(self) -> Dict[str, Any]:
        return self._request('GET', 'ownership/costs')

    def views(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'views')

    def save_view(self, name: str, filters: Dict[str, Any],
                  description: str = '') -> Dict[str, Any]:
        return self._request(
            'POST', 'views',
            json_body={'name': name, 'filters': filters, 'description': description},
        )

    def run_view(self, name: str) -> Dict[str, Any]:
        return self._request('GET', f'views/{name}/run')

    def delete_view(self, name: str) -> Dict[str, Any]:
        return self._request('DELETE', f'views/{name}')

    def drift_rules(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'drift-rules')

    def run_drift_check(self) -> Dict[str, Any]:
        return self._request('POST', 'drift/check', json_body={})

    def policy_bundles(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'policy-bundles')

    def register_policy_bundle(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        return self._request('POST', 'policy-bundles', json_body=spec)

    def policy_bundle(self, name: str) -> Dict[str, Any]:
        return self._request('GET', f'policy-bundles/{name}')

    def evaluate_policy_bundle(self, name: str) -> Dict[str, Any]:
        return self._request('POST', f'policy-bundles/{name}/evaluate', json_body={})

    def export_policy_bundle(self, name: str) -> Dict[str, Any]:
        return self._request('GET', f'policy-bundles/{name}/export')

    def delete_policy_bundle(self, name: str) -> Dict[str, Any]:
        return self._request('DELETE', f'policy-bundles/{name}')

    def attest_policy_bundle(self, name: str) -> Dict[str, Any]:
        return self._request('POST', f'policy-bundles/{name}/attest', json_body={})

    def apply_policy_bundle_attestation(
        self, name: str, token: Dict[str, Any]
    ) -> Dict[str, Any]:
        return self._request(
            'POST', f'policy-bundles/{name}/apply-attestation',
            json_body={'token': token},
        )

    def verify_policy_bundle_attestation(
        self, name: str, token: Dict[str, Any]
    ) -> Dict[str, Any]:
        return self._request(
            'POST', f'policy-bundles/{name}/verify-attestation',
            json_body={'token': token},
        )

    def evidence_pack(self) -> Dict[str, Any]:
        return self._request('GET', 'evidence/pack')

    def verify_evidence_pack(self, pack: Dict[str, Any]) -> Dict[str, Any]:
        return self._request('POST', 'evidence/verify', json_body=pack)

    def schedules(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'schedules')

    def create_schedule(
        self, kind: str, interval_seconds: float, sinks: Optional[List[str]] = None,
        severity_threshold: str = 'medium', description: str = '',
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            'kind': kind,
            'interval_seconds': interval_seconds,
            'severity_threshold': severity_threshold,
            'description': description,
        }
        if sinks is not None:
            body['sinks'] = sinks
        return self._request('POST', 'schedules', json_body=body)

    def schedule(self, schedule_id: str) -> Dict[str, Any]:
        return self._request('GET', f'schedules/{schedule_id}')

    def delete_schedule(self, schedule_id: str) -> Dict[str, Any]:
        return self._request('DELETE', f'schedules/{schedule_id}')

    def set_schedule_enabled(self, schedule_id: str, enabled: bool) -> Dict[str, Any]:
        return self._request(
            'POST', f'schedules/{schedule_id}/enable',
            json_body={'enabled': enabled},
        )

    def schedule_runs(self, schedule_id: str) -> List[Dict[str, Any]]:
        return self._request('GET', f'schedules/{schedule_id}/runs')

    def scheduler_status(self) -> Dict[str, Any]:
        return self._request('GET', 'scheduler/status')

    def scheduler_tick(self) -> List[Dict[str, Any]]:
        return self._request('POST', 'scheduler/tick', json_body={})

    def scheduler_start(self, poll_seconds: float = 5) -> Dict[str, Any]:
        return self._request(
            'POST', 'scheduler/start', json_body={'poll_seconds': poll_seconds}
        )

    def scheduler_stop(self) -> Dict[str, Any]:
        return self._request('POST', 'scheduler/stop', json_body={})

    def alerts(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'alerts')

    def relationship_graph(self) -> Dict[str, Any]:
        return self._request('GET', 'relationships')

    def relationship_neighbors(self, resource_id: str) -> Dict[str, Any]:
        return self._request(
            'GET', f'relationships/neighbors/{resource_id}'
        )

    def relationship_paths(
        self, source: str, target: str, max_depth: int = 8
    ) -> List[List[str]]:
        return self._request('GET', 'relationships/paths', params={
            'source': source, 'target': target, 'max_depth': max_depth,
        })

    def relationship_cycles(self) -> List[List[str]]:
        return self._request('GET', 'relationships/cycles')

    def discovery_sources(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'discovery/sources')

    def create_discovery_source(
        self, name: str, kind: str, **fields: Any
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {'name': name, 'kind': kind}
        body.update(fields)
        return self._request('POST', 'discovery/sources', json_body=body)

    def delete_discovery_source(self, name: str) -> Dict[str, Any]:
        return self._request('DELETE', f'discovery/sources/{name}')

    def discovery_plan(self) -> Dict[str, Any]:
        return self._request('POST', 'discovery/plan', json_body={})

    def view_access(self, name: str) -> Dict[str, Any]:
        return self._request('GET', f'views/{name}/access')

    def share_view(
        self, name: str, visibility: str, shared_with: Optional[List[str]] = None,
        owner: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {'visibility': visibility}
        if shared_with is not None:
            body['shared_with'] = shared_with
        if owner is not None:
            body['owner'] = owner
        return self._request('POST', f'views/{name}/share', json_body=body)

    def claim_view(self, name: str) -> Dict[str, Any]:
        return self._request('POST', f'views/{name}/claim', json_body={})

    def trust_keys(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'trust/keys')

    def register_trust_key(
        self, kid: str, public_key_pem: str, status: str = 'active',
        checksum: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            'kid': kid, 'public_key_pem': public_key_pem, 'status': status,
        }
        if checksum is not None:
            body['checksum'] = checksum
        return self._request('POST', 'trust/keys', json_body=body)

    def revoke_trust_key(self, kid: str) -> Dict[str, Any]:
        return self._request('POST', f'trust/keys/{kid}/revoke', json_body={})

    def sign_bundle(
        self, name: str, kid: str, private_key_pem: str
    ) -> Dict[str, Any]:
        return self._request('POST', f'trust/bundles/{name}/sign', json_body={
            'kid': kid, 'private_key_pem': private_key_pem,
        })

    def verify_bundle_signature(
        self, name: str, token: Dict[str, Any]
    ) -> Dict[str, Any]:
        return self._request('POST', f'trust/bundles/{name}/verify', json_body={
            'token': token,
        })

    def apply_bundle_signature(
        self, name: str, token: Dict[str, Any]
    ) -> Dict[str, Any]:
        return self._request('POST', f'trust/bundles/{name}/apply', json_body={
            'token': token,
        })

    def bundle_trust_status(self, name: str) -> Dict[str, Any]:
        return self._request('GET', f'trust/bundles/{name}/status')

    def trust_authority_plan(self) -> Dict[str, Any]:
        return self._request('POST', 'trust/authority/fetch-plan', json_body={})

    def policy_engines(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'policy-engines')

    def register_policy_engine(
        self, name: str, kind: str, endpoint: str,
        enabled: bool = False, description: str = '',
    ) -> Dict[str, Any]:
        return self._request('POST', 'policy-engines', json_body={
            'name': name, 'kind': kind, 'endpoint': endpoint,
            'enabled': enabled, 'description': description,
        })

    def delete_policy_engine(self, name: str) -> Dict[str, Any]:
        return self._request('DELETE', f'policy-engines/{name}')

    def evaluate_with_engine(
        self, name: str, resources: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if resources is not None:
            body['resources'] = resources
        return self._request('POST', f'policy-engines/{name}/evaluate', json_body=body)

    def provider_capabilities(self) -> Dict[str, Any]:
        return self._request('GET', 'provider-apply/capabilities')

    def provider_credential_plan(self) -> Dict[str, Any]:
        return self._request('GET', 'provider-apply/credential-plan')

    def register_provider_adapters(self) -> Dict[str, Any]:
        return self._request('POST', 'provider-apply/adapters/register', json_body={})

    def provider_apply_records(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'provider-apply/records')

    def clear_provider_apply_records(self) -> Dict[str, Any]:
        return self._request('POST', 'provider-apply/records/clear', json_body={})

    def reconcile_focus(
        self,
        rows: List[Dict[str, Any]],
        source: Optional[Dict[str, Any]] = None,
        cost_basis: str = 'billed',
        threshold_pct: float = 10.0,
        expected: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            'rows': rows,
            'source': source or {},
            'cost_basis': cost_basis,
            'threshold_pct': threshold_pct,
        }
        if expected is not None:
            body['expected'] = expected
        return self._request('POST', 'cost-proof/reconcile', json_body=body)

    def reconciliations(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'cost-proof/reconciliations')

    def accept_rightsizing(
        self, recommendation_id: str, idempotency_key: str
    ) -> Dict[str, Any]:
        return self._request('POST', 'cost-proof/rightsizing/accept', json_body={
            'recommendation_id': recommendation_id,
            'idempotency_key': idempotency_key,
        })

    def plan_preview(
        self,
        name: str,
        resources: List[Dict[str, Any]],
        idempotency_key: str,
        max_monthly_usd: float,
        ttl_seconds: int = 600,
    ) -> Dict[str, Any]:
        return self._request('POST', 'cost-proof/preview/plan', json_body={
            'name': name,
            'resources': resources,
            'idempotency_key': idempotency_key,
            'max_monthly_usd': max_monthly_usd,
            'ttl_seconds': ttl_seconds,
        })

    def verify_preview(
        self, proof_id: str, observed_states: Dict[str, str]
    ) -> Dict[str, Any]:
        return self._request('POST', 'cost-proof/preview/verify', json_body={
            'proof_id': proof_id,
            'observed_states': observed_states,
        })

    def publish_case_study(
        self,
        reconciliation_id: str,
        assumptions: List[str],
        verified_savings_usd: Optional[float] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            'reconciliation_id': reconciliation_id,
            'assumptions': assumptions,
        }
        if verified_savings_usd is not None:
            body['verified_savings_usd'] = verified_savings_usd
        return self._request('POST', 'cost-proof/case-study', json_body=body)

    def case_studies(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'cost-proof/case-studies')

    def identity_providers(self) -> Dict[str, Any]:
        return self._request('GET', 'identity/providers')

    def identity_verify(self, provider: str, token: str) -> Dict[str, Any]:
        return self._request('POST', 'identity/verify', json_body={
            'provider': provider,
            'token': token,
        })

    def provision_scim(
        self, provider: str, resource: Dict[str, Any], tenant: Optional[str] = None
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {'provider': provider, 'resource': resource}
        if tenant is not None:
            body['tenant'] = tenant
        return self._request('POST', 'identity/scim/provision', json_body=body)

    def identity_users(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'identity/users')

    def postgres_migration_plan(self) -> Dict[str, Any]:
        return self._request('GET', 'postgres/migration-plan')

    def verify_postgres_migration(self) -> Dict[str, Any]:
        return self._request('POST', 'postgres/migration/verify', json_body={})

    def persistence_status(self) -> Dict[str, Any]:
        return self._request('GET', 'persistence/status')

    def tenants(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'tenants')

    def create_tenant(
        self, name: str, metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return self._request('POST', 'tenants', json_body={
            'name': name,
            'metadata': metadata or {},
        })

    def set_tenant_state(self, name: str, enabled: bool) -> Dict[str, Any]:
        return self._request('POST', f'tenants/{name}/state', json_body={
            'enabled': enabled,
        })

    def export_tenant(self, name: str) -> Dict[str, Any]:
        return self._request('GET', f'tenants/{name}/export')

    def delete_tenant(self, name: str, confirm: bool = False) -> Dict[str, Any]:
        suffix = '?confirm=true' if confirm else ''
        return self._request('DELETE', f'tenants/{name}{suffix}')

    def rbac_policies(self) -> Dict[str, Any]:
        return self._request('GET', 'rbac/policies')

    def rbac_decision(
        self, resource: str, action: str, metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return self._request('POST', 'rbac/decisions', json_body={
            'resource': resource,
            'action': action,
            'metadata': metadata or {},
        })

    def export_cost_proof(self) -> Dict[str, Any]:
        return self._request('POST', 'cost-proof/export', json_body={})

    def apply_cost_proof_retention(self, retention_days: float) -> Dict[str, Any]:
        return self._request('POST', 'cost-proof/retention', json_body={
            'retention_days': retention_days,
        })

    def intelligence_status(self) -> Dict[str, Any]:
        return self._request('GET', 'intelligence/status')

    def intelligence_sources(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'intelligence/sources')

    def intelligence_tools(self) -> List[Dict[str, Any]]:
        return self._request('GET', 'intelligence/tools')

    def intelligence_query(
        self, question: str, sources: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {'question': question}
        if sources is not None:
            body['sources'] = sources
        return self._request('POST', 'intelligence/query', json_body=body)

    def intelligence_proposal(
        self,
        name: str,
        steps: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
        question_hash: Optional[str] = None,
        approval_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            'name': name,
            'steps': steps,
            'context': context or {},
        }
        if question_hash:
            body['question_hash'] = question_hash
        if approval_token:
            body['approval_token'] = approval_token
        return self._request('POST', 'intelligence/propose', json_body=body)

    def issue_intelligence_approval(
        self,
        name: str,
        steps: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
        question_hash: Optional[str] = None,
        ttl_seconds: int = 300,
    ) -> Dict[str, Any]:
        arguments: Dict[str, Any] = {
            'name': name,
            'steps': steps,
            'context': context or {},
            'question_hash': question_hash,
        }
        return self.issue_mcp_approval(
            'intelligence_propose', arguments, ttl_seconds=ttl_seconds,
        )

    def intelligence_eval(self) -> Dict[str, Any]:
        return self._request('GET', 'intelligence/eval')

    def run_intelligence_eval(self) -> Dict[str, Any]:
        return self._request('POST', 'intelligence/eval/run', json_body={})
