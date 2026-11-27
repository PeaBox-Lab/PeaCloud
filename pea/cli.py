"""Command-line interface for PeaCloud.

Uses only the standard library plus ``httpx`` (via :mod:`pea.sdk`).
"""

import argparse
import csv
import io
import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence

import httpx

from pea.sdk import PeaCloudClient, PeaCloudError

EPILOG = """examples:
  pea health
  pea --role operator --tenant demo handlers
  pea --json jobs --status queued
  pea --role operator --tenant demo refresh
  pea --role operator --tenant demo findings
  pea --role operator --tenant demo query "SELECT provider, count(*) AS n FROM resources GROUP BY provider"
  pea --role operator --tenant demo cost
  pea --role operator --tenant demo budgets
  pea --role operator --tenant demo estimate --plan infracost.json
  pea --role operator --tenant demo templates
  pea --role operator --tenant demo request-env --template preview-env --input service=api
  pea --role operator --tenant demo workflows
  pea --role operator --tenant demo mcp-tools
  pea --role operator --tenant demo ask "what did we spend by team?"
  pea --role operator --tenant demo runbooks
  pea --role operator --tenant demo sbom
  pea --role operator --tenant demo apply-adapters
  pea --role operator --tenant demo apply-plan rotate-tags --steps '[{"id":"s1","kind":"tag_resource","target":"vm-1","payload":{"owner":"api"}}]'
  pea --role admin --tenant demo audit-chain-verify
  pea --role operator --tenant demo snapshot-create --name before
  pea --role operator --tenant demo diff-latest
  pea --role operator --tenant demo ownership
  pea --role operator --tenant demo view-save aws --filters '{"provider":"AWS"}'
  pea --role operator --tenant demo view-run aws
  pea --role operator --tenant demo drift-check
  pea --role operator --tenant demo policy-bundles
  pea --role operator --tenant demo bundle-evaluate baseline-v1
  pea --role admin --tenant demo bundle-attest baseline-v1
  pea --role operator --tenant demo evidence-pack
  pea --role operator --tenant demo cost-reconcile --file focus.csv --period-start 2026-01-01 --period-end 2026-01-31 --max-variance 10
  pea --role operator --tenant demo cost-reconciliations
  pea --role operator --tenant demo rightsizing-accept t1:stop_idle:i-1 --idempotency-key idem-1
  pea --role operator --tenant demo case-studies
  pea --role operator --tenant demo identity-providers
  pea --role admin --tenant demo scim-provision acme --resource '{"userName":"alice","groups":["ops"]}'
  pea --role admin --tenant demo tenants
  pea --role admin --tenant demo tenant-export demo-team
  pea --role operator --tenant demo migration-verify
  pea --role admin --tenant demo schedule-create drift_check --interval 3600
  pea --role operator --tenant demo scheduler-status
  pea --role operator --tenant demo alerts
  pea --role operator --tenant demo enqueue diagnostic --priority high
  pea --token "$PEACLOUD_TOKEN" enqueue inventory-refresh --metadata '{"region":"ap-south-1"}'
  pea --role admin --tenant demo run-one
"""


def format_table(rows: Sequence[Any], headers: Sequence[str]) -> str:
    """Render rows as a simple, aligned plain-text table.

    ``rows`` may be mappings (looked up by header name) or sequences
    (indexed by column position); missing values render as empty strings.
    """
    table: List[List[str]] = []
    for row in rows:
        if isinstance(row, dict):
            table.append([_stringify(row.get(header, '')) for header in headers])
        else:
            values = list(row)
            table.append([
                _stringify(values[i]) if i < len(values) else ''
                for i in range(len(headers))
            ])

    widths = [len(str(header)) for header in headers]
    for cells in table:
        for i, cell in enumerate(cells):
            widths[i] = max(widths[i], len(cell))

    def line(cells: Sequence[str]) -> str:
        return '  '.join(cell.ljust(widths[i]) for i, cell in enumerate(cells)).rstrip()

    lines = [line([str(header) for header in headers])]
    lines.append('  '.join('-' * width for width in widths))
    lines.extend(line(cells) for cells in table)
    return '\n'.join(lines)


def _stringify(value: Any) -> str:
    """Compact, readable representation of a cell value."""
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(',', ':'))
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='pea',
        description='PeaCloud CLI: inspect resources, jobs, workers and audit events.',
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--url', default=os.getenv('PEACLOUD_URL', 'http://localhost:8000'),
                        help='API base URL (env: PEACLOUD_URL)')
    parser.add_argument('--token', default=os.getenv('PEACLOUD_TOKEN'),
                        help='Bearer token for production auth (env: PEACLOUD_TOKEN)')
    parser.add_argument('--role', default=os.getenv('PEACLOUD_ROLE'),
                        help='Dev-mode role, used with --tenant (env: PEACLOUD_ROLE)')
    parser.add_argument('--tenant', default=os.getenv('PEACLOUD_TENANT'),
                        help='Dev-mode tenant, used with --role (env: PEACLOUD_TENANT)')
    parser.add_argument('--json', action='store_true', dest='as_json',
                        help='Emit machine-readable JSON instead of tables')
    parser.add_argument('--verbose', action='store_true',
                        help='Print connection details to stderr')

    sub = parser.add_subparsers(dest='command', metavar='COMMAND')
    sub.add_parser('health', help='Check API health and version')
    sub.add_parser('resources', help='List cloud resources for the tenant')
    sub.add_parser('handlers', help='List registered job handlers')
    sub.add_parser('sources', help='List configured read-only inventory sources')
    sub.add_parser('refresh', help='Refresh the tenant inventory and re-evaluate policies')
    sub.add_parser('findings', help='List policy findings for the tenant')
    sub.add_parser('policies', help='List registered policy rules')

    query_cmd = sub.add_parser('query', help='Run a read-only SQL query over the inventory')
    query_cmd.add_argument('sql', help='SELECT or WITH ... SELECT statement')
    query_cmd.add_argument('--limit', type=int, default=200, help='Maximum rows (1..1000)')
    sub.add_parser('query-examples', help='Show example queries')

    sub.add_parser('cost', help='Show tenant cost summary and unit costs')
    sub.add_parser('cost-anomalies', help='List cost anomalies')
    sub.add_parser('cost-allocation', help='Show cost allocation by team, tag and resource')
    sub.add_parser('cost-ledger', help='List estimated vs actual job costs')
    sub.add_parser('budgets', help='Show budget statuses')
    sub.add_parser('budget-config', help='Show configured budgets')
    sub.add_parser('rightsizing', help='List rightsizing recommendations')
    sub.add_parser('rightsizing-refresh', help='Re-evaluate rightsizing rules')

    estimate_cmd = sub.add_parser('estimate', help='Estimate cost from resources, plan or job kind')
    estimate_cmd.add_argument('--plan', help='Path to an Infracost/PeaCloud plan JSON file')
    estimate_cmd.add_argument('--kind', help='Job kind to estimate')
    estimate_cmd.add_argument('--metadata', help='JSON metadata used by the job estimator')

    sub.add_parser('templates', help='List self-service catalog templates')
    request_cmd = sub.add_parser('request-env', help='Render a catalog template and check quota')
    request_cmd.add_argument('--template', required=True, help='Template name')
    request_cmd.add_argument('--input', action='append', default=[], help='Input key=value (repeatable)')
    request_cmd.add_argument('--active', type=int, default=0, help='Currently active environments')
    request_cmd.add_argument('--create', action='store_true', help='Create the planned workflow if allowed')
    sub.add_parser('workflows', help='List tenant workflows')
    workflow_cmd = sub.add_parser('workflow', help='Show one workflow')
    workflow_cmd.add_argument('id')
    status_cmd = sub.add_parser('workflow-status', help='Show a workflow summary')
    status_cmd.add_argument('id')
    approve_cmd = sub.add_parser('approve', help='Approve a workflow step')
    approve_cmd.add_argument('id')
    approve_cmd.add_argument('step')
    approve_cmd.add_argument('--approver', default='user')
    execute_cmd = sub.add_parser('execute-workflow', help='Execute a workflow (dry-run by default)')
    execute_cmd.add_argument('id')
    execute_cmd.add_argument('--apply', action='store_true', dest='approved', help='Admin-only approval bypass')
    execute_cmd.add_argument('--live', action='store_false', dest='dry_run', help='Disable dry-run')
    sub.add_parser('integrations', help='List CI/IaC integration adapters')
    generate_cmd = sub.add_parser('generate-integration', help='Generate CI/IaC configuration')
    generate_cmd.add_argument('kind')
    generate_cmd.add_argument('--spec', help='JSON object passed to the generator')
    export_cmd = sub.add_parser('audit-export', help='Export tenant audit events')
    export_cmd.add_argument('--format', choices=('json', 'csv'), default='json')

    sub.add_parser('mcp-tools', help='List governed MCP-style tools')
    approve_tool_cmd = sub.add_parser('mcp-approve', help='Issue an MCP approval token')
    approve_tool_cmd.add_argument('tool')
    approve_tool_cmd.add_argument('--arguments', help='JSON object matching the planned tool call')
    approve_tool_cmd.add_argument('--ttl', type=int, default=300)
    call_tool_cmd = sub.add_parser('mcp-call', help='Call a governed MCP-style tool')
    call_tool_cmd.add_argument('tool')
    call_tool_cmd.add_argument('--arguments', help='JSON object passed to the tool')
    call_tool_cmd.add_argument('--token', help='Approval token for non-read-only tools')
    ask_cmd = sub.add_parser('ask', help='Ask a deterministic tenant-scoped question')
    ask_cmd.add_argument('question', nargs='+')
    sub.add_parser('runbooks', help='List offline runbooks')
    propose_cmd = sub.add_parser('propose', help='Propose an unexecuted remediation workflow')
    propose_cmd.add_argument('--evidence', help='JSON evidence object')
    sub.add_parser('marketplace', help='List plugin manifests')
    install_plan_cmd = sub.add_parser('install-plan', help='Build an offline plugin install plan')
    install_plan_cmd.add_argument('name')
    sub.add_parser('modes', help='List deployment modes')
    mode_cmd = sub.add_parser('mode', help='Render a deployment mode')
    mode_cmd.add_argument('name')
    sub.add_parser('sbom', help='Generate a CycloneDX-like SBOM')

    apply_plan_cmd = sub.add_parser('apply-plan', help='Create a guarded change plan')
    apply_plan_cmd.add_argument('name')
    apply_plan_cmd.add_argument('--steps', required=True, help='JSON array of step objects')
    apply_plan_cmd.add_argument('--context', help='JSON object of plan context')
    apply_approve_cmd = sub.add_parser('apply-approve', help='Issue an apply approval token')
    apply_approve_cmd.add_argument('plan_id')
    apply_approve_cmd.add_argument('--ttl', type=int, default=300)
    apply_confirm_cmd = sub.add_parser('apply-confirm', help='Approve a plan with explicit confirm')
    apply_confirm_cmd.add_argument('plan_id')
    apply_confirm_cmd.add_argument('--token', required=True)
    apply_execute_cmd = sub.add_parser('apply-execute', help='Execute an approved plan (dry-run default)')
    apply_execute_cmd.add_argument('plan_id')
    apply_execute_cmd.add_argument('--adapter', default='dry-run',
                                   choices=('dry-run', 'local-log', 'provider-stub'))
    apply_status_cmd = sub.add_parser('apply-status', help='Show one change plan')
    apply_status_cmd.add_argument('plan_id')
    sub.add_parser('apply-plans', help='List tenant change plans')
    sub.add_parser('apply-adapters', help='List apply adapters')
    sub.add_parser('audit-chain', help='Show the hash-chained audit log')
    sub.add_parser('audit-chain-verify', help='Verify the audit hash chain')

    snapshot_create_cmd = sub.add_parser('snapshot-create', help='Create an inventory snapshot')
    snapshot_create_cmd.add_argument('--name', default='manual')
    sub.add_parser('snapshots', help='List tenant snapshots')
    sub.add_parser('snapshot-latest', help='Show the newest snapshot')
    snapshot_cmd = sub.add_parser('snapshot', help='Show one snapshot')
    snapshot_cmd.add_argument('id')
    snapshot_diff_cmd = sub.add_parser('snapshot-diff', help='Diff two snapshots')
    snapshot_diff_cmd.add_argument('--from', dest='from_id', default='')
    snapshot_diff_cmd.add_argument('--to', dest='to_id', default='')
    sub.add_parser('diff-latest', help='Diff the last two snapshots')
    sub.add_parser('ownership', help='Show ownership map from resource tags')
    sub.add_parser('ownership-costs', help='Correlate tenant costs with owners')
    sub.add_parser('views', help='List saved read-only views')
    view_save_cmd = sub.add_parser('view-save', help='Save a read-only inventory view')
    view_save_cmd.add_argument('name')
    view_save_cmd.add_argument('--filters', required=True, help='JSON object of allowlisted filters')
    view_save_cmd.add_argument('--description', default='')
    view_run_cmd = sub.add_parser('view-run', help='Run a saved view')
    view_run_cmd.add_argument('name')
    view_delete_cmd = sub.add_parser('view-delete', help='Delete a saved view')
    view_delete_cmd.add_argument('name')

    sub.add_parser('drift-rules', help='List drift rule definitions')
    sub.add_parser('drift-check', help='Run an explicit drift check over the latest snapshots')
    sub.add_parser('policy-bundles', help='List declarative policy bundles')
    bundle_cmd = sub.add_parser('policy-bundle', help='Show one policy bundle')
    bundle_cmd.add_argument('name')
    bundle_register_cmd = sub.add_parser('bundle-register', help='Register a JSON policy bundle spec')
    bundle_register_cmd.add_argument('--spec', required=True, help='JSON bundle object')
    bundle_evaluate_cmd = sub.add_parser('bundle-evaluate', help='Evaluate a bundle against tenant inventory')
    bundle_evaluate_cmd.add_argument('name')
    bundle_export_cmd = sub.add_parser('bundle-export', help='Export a bundle as JSON')
    bundle_export_cmd.add_argument('name')
    bundle_delete_cmd = sub.add_parser('bundle-delete', help='Delete a custom bundle')
    bundle_delete_cmd.add_argument('name')
    bundle_attest_cmd = sub.add_parser('bundle-attest', help='Attest a policy bundle with the local secret')
    bundle_attest_cmd.add_argument('name')
    bundle_apply_cmd = sub.add_parser('bundle-apply-attestation', help='Apply a verified bundle attestation')
    bundle_apply_cmd.add_argument('name')
    bundle_apply_cmd.add_argument('token', help='JSON attestation token')
    bundle_verify_cmd = sub.add_parser('bundle-verify-attestation', help='Verify a bundle attestation token')
    bundle_verify_cmd.add_argument('name')
    bundle_verify_cmd.add_argument('token', help='JSON attestation token')
    sub.add_parser('evidence-pack', help='Build a tenant-scoped evidence pack')
    evidence_verify_cmd = sub.add_parser('evidence-verify', help='Verify an evidence pack')
    evidence_verify_cmd.add_argument('--pack', required=True, help='JSON evidence pack')

    sub.add_parser('schedules', help='List tenant schedules (opt-in automation)')
    schedule_create_cmd = sub.add_parser('schedule-create', help='Create a read-only scheduled check')
    schedule_create_cmd.add_argument('kind', help='drift_check, inventory_refresh or cost_scan')
    schedule_create_cmd.add_argument('--interval', type=float, default=3600, help='Seconds between runs')
    schedule_create_cmd.add_argument('--sinks', default='log', help='Comma-separated sinks: log,file,webhook')
    schedule_create_cmd.add_argument('--threshold', default='medium', help='Minimum alert severity')
    schedule_create_cmd.add_argument('--description', default='')
    schedule_cmd = sub.add_parser('schedule', help='Show one schedule')
    schedule_cmd.add_argument('id')
    schedule_delete_cmd = sub.add_parser('schedule-delete', help='Delete a schedule')
    schedule_delete_cmd.add_argument('id')
    schedule_enable_cmd = sub.add_parser('schedule-enable', help='Enable a schedule')
    schedule_enable_cmd.add_argument('id')
    schedule_disable_cmd = sub.add_parser('schedule-disable', help='Disable a schedule')
    schedule_disable_cmd.add_argument('id')
    schedule_runs_cmd = sub.add_parser('schedule-runs', help='Show recorded runs for a schedule')
    schedule_runs_cmd.add_argument('id')
    sub.add_parser('scheduler-status', help='Show scheduler status')
    sub.add_parser('scheduler-tick', help='Process due schedules once (manual)')
    sub.add_parser('scheduler-start', help='Start the opt-in background loop')
    sub.add_parser('scheduler-stop', help='Stop the background loop')
    sub.add_parser('alerts', help='Show recent delivered alerts')

    sub.add_parser('relationships', help='Show heuristic resource relationship graph')
    rel_neighbors_cmd = sub.add_parser('rel-neighbors', help='Show neighbors of one resource')
    rel_neighbors_cmd.add_argument('id')
    rel_paths_cmd = sub.add_parser('rel-paths', help='Find bounded heuristic paths between resources')
    rel_paths_cmd.add_argument('source')
    rel_paths_cmd.add_argument('target')
    rel_paths_cmd.add_argument('--max-depth', type=int, default=8)
    sub.add_parser('rel-cycles', help='Show detected relationship cycles')
    sub.add_parser('discovery-sources', help='List explicitly configured read-only sources')
    source_create_cmd = sub.add_parser('discovery-source-create', help='Configure a read-only inventory source')
    source_create_cmd.add_argument('name')
    source_create_cmd.add_argument('kind', choices=('aws', 'azure', 'gcp', 'kubernetes'))
    source_create_cmd.add_argument('--account', help='AWS account or organization role')
    source_create_cmd.add_argument('--subscription', help='Azure subscription')
    source_create_cmd.add_argument('--project', help='GCP project')
    source_create_cmd.add_argument('--context', help='Kubernetes context')
    source_create_cmd.add_argument('--region', help='Optional region/location')
    source_delete_cmd = sub.add_parser('discovery-source-delete', help='Remove a configured source')
    source_delete_cmd.add_argument('name')
    sub.add_parser('discovery-plan', help='Build a read-only multi-account discovery plan')
    view_access_cmd = sub.add_parser('view-access', help='Show saved-view ownership and sharing')
    view_access_cmd.add_argument('name')
    view_share_cmd = sub.add_parser('view-share', help='Set saved-view visibility and shared roles')
    view_share_cmd.add_argument('name')
    view_share_cmd.add_argument('--visibility', choices=('private', 'tenant', 'shared'), required=True)
    view_share_cmd.add_argument('--roles', default='', help='Comma-separated roles for shared visibility')
    view_claim_cmd = sub.add_parser('view-claim', help='Claim ownership of a saved view')
    view_claim_cmd.add_argument('name')

    sub.add_parser('trust-keys', help='List registered public verification keys')
    key_add_cmd = sub.add_parser('trust-key-add', help='Register a public Ed25519 verification key')
    key_add_cmd.add_argument('kid')
    key_add_cmd.add_argument('public_key_pem')
    key_add_cmd.add_argument('--status', default='active', choices=('active', 'revoked'))
    key_add_cmd.add_argument('--checksum', help='Pinned SHA-256 checksum from the trust authority')
    key_revoke_cmd = sub.add_parser('trust-key-revoke', help='Revoke a verification key')
    key_revoke_cmd.add_argument('kid')
    bundle_sign_cmd = sub.add_parser('bundle-sign', help='Sign a policy bundle with a private Ed25519 key')
    bundle_sign_cmd.add_argument('name')
    bundle_sign_cmd.add_argument('kid')
    bundle_sign_cmd.add_argument('private_key_pem')
    bundle_sig_verify_cmd = sub.add_parser('bundle-verify-signature', help='Verify a bundle signature offline')
    bundle_sig_verify_cmd.add_argument('name')
    bundle_sig_verify_cmd.add_argument('token', help='JSON signature token')
    bundle_sig_apply_cmd = sub.add_parser('bundle-apply-signature', help='Apply a verified bundle signature')
    bundle_sig_apply_cmd.add_argument('name')
    bundle_sig_apply_cmd.add_argument('token', help='JSON signature token')
    bundle_trust_cmd = sub.add_parser('bundle-trust', help='Show effective trust tier for a bundle')
    bundle_trust_cmd.add_argument('name')
    sub.add_parser('authority-plan', help='Build a read-only external trust authority fetch plan')
    sub.add_parser('engines', help='List opt-in external policy engines')
    engine_add_cmd = sub.add_parser('engine-add', help='Register an opt-in external policy engine')
    engine_add_cmd.add_argument('name')
    engine_add_cmd.add_argument('kind', choices=('opa', 'cedar', 'custodian'))
    engine_add_cmd.add_argument('endpoint')
    engine_add_cmd.add_argument('--enabled', action='store_true', help='Enable the engine explicitly')
    engine_add_cmd.add_argument('--description', default='')
    engine_delete_cmd = sub.add_parser('engine-delete', help='Remove an external policy engine')
    engine_delete_cmd.add_argument('name')
    engine_eval_cmd = sub.add_parser('engine-evaluate', help='Evaluate resources with an enabled external engine')
    engine_eval_cmd.add_argument('name')

    sub.add_parser('provider-capabilities', help='Show guarded provider apply capabilities and gates')
    sub.add_parser('provider-plan', help='Build a read-only guarded-apply credential plan')
    sub.add_parser('provider-adapters-register', help='Explicitly register guarded provider apply adapters')
    sub.add_parser('provider-records', help='List redacted provider apply records')
    sub.add_parser('provider-records-clear', help='Clear local provider apply records and idempotency keys')

    reconcile_cmd = sub.add_parser('cost-reconcile', help='Reconcile a local FOCUS export and gate on variance')
    reconcile_cmd.add_argument('--file', required=True, help='Path to a local FOCUS CSV/JSON export')
    reconcile_cmd.add_argument('--format', choices=('auto', 'csv', 'json'), default='auto')
    reconcile_cmd.add_argument('--source-name', default='')
    reconcile_cmd.add_argument('--period-start', default='')
    reconcile_cmd.add_argument('--period-end', default='')
    reconcile_cmd.add_argument('--cost-basis', choices=('billed', 'effective'), default='billed')
    reconcile_cmd.add_argument('--max-variance', type=float, default=10.0)
    sub.add_parser('cost-reconciliations', help='List stored FOCUS reconciliation reports')

    accept_cmd = sub.add_parser('rightsizing-accept', help='Create a guarded rightsizing acceptance plan')
    accept_cmd.add_argument('recommendation_id')
    accept_cmd.add_argument('--idempotency-key', required=True)

    preview_cmd = sub.add_parser('preview-plan', help='Create a guarded preview environment plan')
    preview_cmd.add_argument('name')
    preview_cmd.add_argument('--resources', required=True, help='JSON list of guarded preview resources')
    preview_cmd.add_argument('--idempotency-key', required=True)
    preview_cmd.add_argument('--max-monthly-usd', type=float, required=True)
    preview_cmd.add_argument('--ttl', type=int, default=600)

    verify_cmd = sub.add_parser('preview-verify', help='Verify preview delivery time and teardown')
    verify_cmd.add_argument('proof_id')
    verify_cmd.add_argument('--states', required=True, help='JSON map of resource id to observed state')

    study_cmd = sub.add_parser('case-study-publish', help='Publish a reproducible case study from a reconciliation')
    study_cmd.add_argument('reconciliation_id')
    study_cmd.add_argument('--assumptions', required=True, help='JSON list of assumptions')
    study_cmd.add_argument('--savings', type=float, default=None)
    sub.add_parser('case-studies', help='List published case studies')

    sub.add_parser('identity-providers', help='List operator-configured identity providers')
    verify_cmd = sub.add_parser('identity-verify', help='Verify and map a federated identity token')
    verify_cmd.add_argument('provider')
    verify_source = verify_cmd.add_mutually_exclusive_group(required=True)
    verify_source.add_argument('--token', help='Token value (prefer --token-file)')
    verify_source.add_argument('--token-file', help='Path to a file containing the token')
    scim_cmd = sub.add_parser('scim-provision', help='Provision an operator-supplied SCIM-like user record')
    scim_cmd.add_argument('provider')
    scim_cmd.add_argument('--resource', required=True, help='JSON SCIM User resource')
    scim_cmd.add_argument('--tenant', help='Explicit tenant override for the provisioning record')
    sub.add_parser('identity-users', help='List provisioned identity users for the current tenant')
    sub.add_parser('migration-plan', help='Show the offline Postgres/RLS migration plan')
    sub.add_parser('migration-verify', help='Statically verify the Postgres/RLS migration scaffold')
    sub.add_parser('persistence-status', help='Show configured optional durable state paths')
    sub.add_parser('tenants', help='List tenant lifecycle records')
    tenant_create_cmd = sub.add_parser('tenant-create', help='Create a tenant lifecycle record')
    tenant_create_cmd.add_argument('name')
    tenant_create_cmd.add_argument('--metadata', default='{}', help='JSON metadata object')
    tenant_state_cmd = sub.add_parser('tenant-state', help='Enable or disable a tenant')
    tenant_state_cmd.add_argument('name')
    tenant_state_cmd.add_argument('--enable', dest='enabled', action='store_true')
    tenant_state_cmd.add_argument('--disable', dest='enabled', action='store_false')
    tenant_state_cmd.set_defaults(enabled=None)
    tenant_export_cmd = sub.add_parser('tenant-export', help='Export and archive one tenant')
    tenant_export_cmd.add_argument('name')
    tenant_delete_cmd = sub.add_parser('tenant-delete', help='Delete a tenant after exporting a durable copy')
    tenant_delete_cmd.add_argument('name')
    tenant_delete_cmd.add_argument('--confirm', action='store_true', help='Confirm the destructive operation')
    sub.add_parser('rbac-policies', help='Show centralized RBAC policy scaffolding')
    decision_cmd = sub.add_parser('rbac-decision', help='Evaluate an RBAC decision for the current principal')
    decision_cmd.add_argument('resource')
    decision_cmd.add_argument('action')
    decision_cmd.add_argument('--metadata', default='{}', help='JSON metadata object')
    sub.add_parser('cost-proof-export', help='Export durable cost-proof records for the current tenant')
    retention_cmd = sub.add_parser('cost-proof-retention', help='Apply explicit cost-proof retention')
    retention_cmd.add_argument('--days', type=float, required=True)

    sub.add_parser('intelligence-status', help='Show governed-intelligence mode and guardrails')
    sub.add_parser('intelligence-sources', help='List tenant-allowlisted local documents')
    sub.add_parser('intelligence-tools', help='List governed-intelligence tool descriptors')
    query_cmd = sub.add_parser('intelligence-query', help='Query allowlisted documents with deterministic fallback')
    query_cmd.add_argument('question', nargs='+', help='Read-only question')
    query_cmd.add_argument('--sources', help='JSON list of allowlisted source names')
    propose_cmd = sub.add_parser('intelligence-propose', help='Create a planned proposal; never executes')
    propose_cmd.add_argument('name')
    propose_cmd.add_argument('--steps', required=True, help='JSON list of allowlisted steps')
    propose_cmd.add_argument('--context', default='{}', help='JSON context object')
    propose_cmd.add_argument('--question-hash', help='Optional hash of the originating question')
    propose_cmd.add_argument('--approval-token', help='MCP approval token for intelligence_propose')
    approval_cmd = sub.add_parser(
        'intelligence-proposal-approval',
        help='Issue an MCP approval token for an intelligence proposal',
    )
    approval_cmd.add_argument('name')
    approval_cmd.add_argument('--steps', required=True, help='JSON list of allowlisted steps')
    approval_cmd.add_argument('--context', default='{}', help='JSON context object')
    approval_cmd.add_argument('--question-hash', help='Optional hash of the originating question')
    approval_cmd.add_argument('--ttl', type=int, default=300)
    sub.add_parser('intelligence-eval', help='Show the last offline evaluation result')
    sub.add_parser('intelligence-eval-run', help='Run the offline eval/red-team gate')

    jobs_cmd = sub.add_parser('jobs', help='List jobs (optionally filter by status)')
    jobs_cmd.add_argument('--status', help='Only show jobs with this status')

    enqueue_cmd = sub.add_parser('enqueue', help='Enqueue a job')
    enqueue_cmd.add_argument('kind', help='Job kind (see `pea handlers` for the full catalog)')
    enqueue_cmd.add_argument('--priority', default='normal', choices=('high', 'normal', 'low'))
    enqueue_cmd.add_argument('--attempts', type=int, default=3, help='Maximum attempts (1..10)')
    enqueue_cmd.add_argument('--key', dest='idempotency_key', help='Idempotency key')
    enqueue_cmd.add_argument('--metadata', help='JSON object or array passed to the job')

    for name in ('cancel', 'retry'):
        cmd = sub.add_parser(name, help=f'{name.capitalize()} a job by id')
        cmd.add_argument('id', help='Job id')

    sub.add_parser('status', help='Show worker status/counts')
    sub.add_parser('run-one', help='Ask a worker to process one job')
    sub.add_parser('metrics', help='Print raw Prometheus metrics text')
    sub.add_parser('audit', help='List audit events for the tenant')
    return parser


def _usage_error(message: str) -> int:
    print(f'pea: error: {message}', file=sys.stderr)
    return 2


def _emit(data: Any, as_json: bool, headers: Optional[Sequence[str]] = None) -> None:
    if as_json:
        print(json.dumps(data, indent=2, default=str))
    elif isinstance(data, str):
        sys.stdout.write(data if data.endswith('\n') else data + '\n')
    elif isinstance(data, dict):
        if headers:
            print(format_table([data], headers))
        else:
            print(format_table(
                [{'field': key, 'value': value} for key, value in data.items()],
                ['field', 'value'],
            ))
    elif isinstance(data, list):
        if data and isinstance(data[0], dict):
            columns = list(headers) if headers else list(data[0].keys())
            print(format_table(data, columns))
        elif data:
            for item in data:
                print(_stringify(item))
        else:
            print('(none)')
    else:
        print(_stringify(data))


def _load_focus_file(path: str, fmt: str) -> tuple[list[dict], dict]:
    """Read an operator-supplied FOCUS export from the local filesystem."""

    with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
        text = handle.read()
    stripped = text.lstrip()
    use_json = fmt == 'json' or (fmt == 'auto' and stripped[:1] in {'[', '{'})
    if use_json:
        parsed = json.loads(text)
        rows = parsed.get('rows') if isinstance(parsed, dict) else parsed
        if not isinstance(rows, list):
            raise ValueError('FOCUS JSON must be a list or an object with a rows list')
    else:
        rows = list(csv.DictReader(io.StringIO(text)))
    return rows, {'name': os.path.basename(path), 'path': path}


def _invoke(client: PeaCloudClient, args: argparse.Namespace) -> Any:
    command = args.command
    if command == 'health':
        return client.health()
    if command == 'resources':
        return client.resources()
    if command == 'handlers':
        return client.handlers()
    if command == 'sources':
        return client.inventory_sources()
    if command == 'refresh':
        return client.refresh_inventory()
    if command == 'findings':
        return client.findings()
    if command == 'policies':
        return client.policies()
    if command == 'query':
        return client.query(args.sql, limit=args.limit)
    if command == 'query-examples':
        return client.query_examples()
    if command == 'cost':
        return client.cost_summary()
    if command == 'cost-anomalies':
        return client.cost_anomalies()
    if command == 'cost-allocation':
        return client.cost_allocation()
    if command == 'cost-ledger':
        return client.cost_ledger()
    if command == 'budgets':
        return client.budgets()
    if command == 'budget-config':
        return client.budget_config()
    if command == 'rightsizing':
        return client.rightsizing()
    if command == 'rightsizing-refresh':
        return client.refresh_rightsizing()
    if command == 'estimate':
        payload: Dict[str, Any] = {}
        if args.plan:
            with open(args.plan, 'r', encoding='utf-8') as handle:
                payload['plan'] = json.load(handle)
        if args.kind:
            payload['kind'] = args.kind
        if args.metadata:
            try:
                payload['metadata'] = json.loads(args.metadata)
            except ValueError as exc:
                raise ValueError(f'--metadata must be valid JSON: {exc}') from exc
        return client.cost_estimate(**payload)
    if command == 'templates':
        return client.catalog_templates()
    if command == 'request-env':
        inputs: Dict[str, Any] = {}
        for item in args.input:
            if '=' not in item:
                raise ValueError('--input must be key=value')
            key, value = item.split('=', 1)
            inputs[key] = value
        return client.request_environment(
            template_name=args.template,
            inputs=inputs,
            active_environments=args.active,
            create_workflow=args.create,
        )
    if command == 'workflows':
        return client.workflows()
    if command == 'workflow':
        return client.workflow(args.id)
    if command == 'workflow-status':
        return client.workflow_status(args.id)
    if command == 'approve':
        return client.approve_step(args.id, args.step, approver=args.approver)
    if command == 'execute-workflow':
        return client.execute_workflow(args.id, dry_run=args.dry_run, approved=args.approved)
    if command == 'integrations':
        return client.integrations()
    if command == 'generate-integration':
        spec = {}
        if args.spec:
            try:
                spec = json.loads(args.spec)
            except ValueError as exc:
                raise ValueError(f'--spec must be valid JSON: {exc}') from exc
            if not isinstance(spec, dict):
                raise ValueError('--spec must be a JSON object')
        return client.generate_integration(args.kind, spec)
    if command == 'audit-export':
        return client.audit_export(args.format)
    if command == 'mcp-tools':
        return client.mcp_tools()
    if command == 'mcp-approve':
        arguments = json.loads(args.arguments) if args.arguments else {}
        if not isinstance(arguments, dict):
            raise ValueError('--arguments must be a JSON object')
        return client.issue_mcp_approval(args.tool, arguments, ttl_seconds=args.ttl)
    if command == 'mcp-call':
        arguments = json.loads(args.arguments) if args.arguments else {}
        if not isinstance(arguments, dict):
            raise ValueError('--arguments must be a JSON object')
        return client.call_mcp_tool(args.tool, arguments, approval_token=args.token)
    if command == 'ask':
        return client.ask(' '.join(args.question))
    if command == 'runbooks':
        return client.runbooks()
    if command == 'propose':
        evidence = json.loads(args.evidence) if args.evidence else {}
        if not isinstance(evidence, dict):
            raise ValueError('--evidence must be a JSON object')
        return client.propose_remediation(evidence)
    if command == 'marketplace':
        return client.marketplace()
    if command == 'install-plan':
        return client.install_plan(args.name)
    if command == 'modes':
        return client.deployment_modes()
    if command == 'mode':
        return client.deployment_mode(args.name)
    if command == 'sbom':
        return client.sbom()
    if command == 'apply-plan':
        steps = json.loads(args.steps)
        if not isinstance(steps, list):
            raise ValueError('--steps must be a JSON array')
        context = json.loads(args.context) if args.context else {}
        if not isinstance(context, dict):
            raise ValueError('--context must be a JSON object')
        return client.create_apply_plan(args.name, steps, context)
    if command == 'apply-approve':
        return client.issue_apply_approval(args.plan_id, ttl_seconds=args.ttl)
    if command == 'apply-confirm':
        return client.approve_apply_plan(args.plan_id, args.token, confirm=True)
    if command == 'apply-execute':
        return client.execute_apply_plan(args.plan_id, adapter=args.adapter)
    if command == 'apply-status':
        return client.apply_plan(args.plan_id)
    if command == 'apply-plans':
        return client.apply_plans()
    if command == 'apply-adapters':
        return client.apply_adapters()
    if command == 'audit-chain':
        return client.audit_chain()
    if command == 'audit-chain-verify':
        return client.verify_audit_chain()
    if command == 'snapshot-create':
        return client.create_snapshot(args.name)
    if command == 'snapshots':
        return client.snapshots()
    if command == 'snapshot-latest':
        return client.latest_snapshot()
    if command == 'snapshot':
        return client.snapshot(args.id)
    if command == 'snapshot-diff':
        return client.diff_snapshots(args.from_id, args.to_id)
    if command == 'diff-latest':
        return client.diff_latest()
    if command == 'ownership':
        return client.ownership_map()
    if command == 'ownership-costs':
        return client.ownership_costs()
    if command == 'views':
        return client.views()
    if command == 'view-save':
        filters = json.loads(args.filters)
        if not isinstance(filters, dict):
            raise ValueError('--filters must be a JSON object')
        return client.save_view(args.name, filters, description=args.description)
    if command == 'view-run':
        return client.run_view(args.name)
    if command == 'view-delete':
        return client.delete_view(args.name)
    if command == 'drift-rules':
        return client.drift_rules()
    if command == 'drift-check':
        return client.run_drift_check()
    if command == 'policy-bundles':
        return client.policy_bundles()
    if command == 'policy-bundle':
        return client.policy_bundle(args.name)
    if command == 'bundle-register':
        spec = json.loads(args.spec)
        if not isinstance(spec, dict):
            raise ValueError('--spec must be a JSON object')
        return client.register_policy_bundle(spec)
    if command == 'bundle-evaluate':
        return client.evaluate_policy_bundle(args.name)
    if command == 'bundle-export':
        return client.export_policy_bundle(args.name)
    if command == 'bundle-delete':
        return client.delete_policy_bundle(args.name)
    if command == 'bundle-attest':
        return client.attest_policy_bundle(args.name)
    if command == 'bundle-apply-attestation':
        token = json.loads(args.token)
        if not isinstance(token, dict):
            raise ValueError('TOKEN must be a JSON object')
        return client.apply_policy_bundle_attestation(args.name, token)
    if command == 'bundle-verify-attestation':
        token = json.loads(args.token)
        if not isinstance(token, dict):
            raise ValueError('TOKEN must be a JSON object')
        return client.verify_policy_bundle_attestation(args.name, token)
    if command == 'evidence-pack':
        return client.evidence_pack()
    if command == 'evidence-verify':
        pack = json.loads(args.pack)
        if not isinstance(pack, dict):
            raise ValueError('--pack must be a JSON object')
        return client.verify_evidence_pack(pack)
    if command == 'schedules':
        return client.schedules()
    if command == 'schedule-create':
        sinks = [item.strip() for item in args.sinks.split(',') if item.strip()]
        return client.create_schedule(
            args.kind, args.interval, sinks=sinks,
            severity_threshold=args.threshold, description=args.description,
        )
    if command == 'schedule':
        return client.schedule(args.id)
    if command == 'schedule-delete':
        return client.delete_schedule(args.id)
    if command == 'schedule-enable':
        return client.set_schedule_enabled(args.id, True)
    if command == 'schedule-disable':
        return client.set_schedule_enabled(args.id, False)
    if command == 'schedule-runs':
        return client.schedule_runs(args.id)
    if command == 'scheduler-status':
        return client.scheduler_status()
    if command == 'scheduler-tick':
        return client.scheduler_tick()
    if command == 'scheduler-start':
        return client.scheduler_start()
    if command == 'scheduler-stop':
        return client.scheduler_stop()
    if command == 'alerts':
        return client.alerts()
    if command == 'relationships':
        return client.relationship_graph()
    if command == 'rel-neighbors':
        return client.relationship_neighbors(args.id)
    if command == 'rel-paths':
        return client.relationship_paths(args.source, args.target, args.max_depth)
    if command == 'rel-cycles':
        return client.relationship_cycles()
    if command == 'discovery-sources':
        return client.discovery_sources()
    if command == 'discovery-source-create':
        fields = {}
        for key in ('account', 'subscription', 'project', 'context', 'region'):
            value = getattr(args, key)
            if value:
                fields[key] = value
        return client.create_discovery_source(args.name, args.kind, **fields)
    if command == 'discovery-source-delete':
        return client.delete_discovery_source(args.name)
    if command == 'discovery-plan':
        return client.discovery_plan()
    if command == 'view-access':
        return client.view_access(args.name)
    if command == 'view-share':
        roles = [item.strip() for item in args.roles.split(',') if item.strip()]
        return client.share_view(args.name, args.visibility, roles)
    if command == 'view-claim':
        return client.claim_view(args.name)
    if command == 'trust-keys':
        return client.trust_keys()
    if command == 'trust-key-add':
        return client.register_trust_key(
            args.kid, args.public_key_pem,
            status=args.status, checksum=args.checksum,
        )
    if command == 'trust-key-revoke':
        return client.revoke_trust_key(args.kid)
    if command == 'bundle-sign':
        return client.sign_bundle(args.name, args.kid, args.private_key_pem)
    if command == 'bundle-verify-signature':
        token = json.loads(args.token)
        if not isinstance(token, dict):
            raise ValueError('TOKEN must be a JSON object')
        return client.verify_bundle_signature(args.name, token)
    if command == 'bundle-apply-signature':
        token = json.loads(args.token)
        if not isinstance(token, dict):
            raise ValueError('TOKEN must be a JSON object')
        return client.apply_bundle_signature(args.name, token)
    if command == 'bundle-trust':
        return client.bundle_trust_status(args.name)
    if command == 'authority-plan':
        return client.trust_authority_plan()
    if command == 'engines':
        return client.policy_engines()
    if command == 'engine-add':
        return client.register_policy_engine(
            args.name, args.kind, args.endpoint,
            enabled=args.enabled, description=args.description,
        )
    if command == 'engine-delete':
        return client.delete_policy_engine(args.name)
    if command == 'engine-evaluate':
        return client.evaluate_with_engine(args.name)
    if command == 'provider-capabilities':
        return client.provider_capabilities()
    if command == 'provider-plan':
        return client.provider_credential_plan()
    if command == 'provider-adapters-register':
        return client.register_provider_adapters()
    if command == 'provider-records':
        return client.provider_apply_records()
    if command == 'provider-records-clear':
        return client.clear_provider_apply_records()
    if command == 'cost-reconcile':
        rows, source = _load_focus_file(args.file, args.format)
        if args.source_name:
            source['name'] = args.source_name
        if args.period_start:
            source['period_start'] = args.period_start
        if args.period_end:
            source['period_end'] = args.period_end
        return client.reconcile_focus(
            rows, source, args.cost_basis, args.max_variance,
        )
    if command == 'cost-reconciliations':
        return client.reconciliations()
    if command == 'rightsizing-accept':
        return client.accept_rightsizing(args.recommendation_id, args.idempotency_key)
    if command == 'preview-plan':
        resources = json.loads(args.resources)
        if not isinstance(resources, list):
            raise ValueError('--resources must be a JSON list')
        return client.plan_preview(
            args.name, resources, args.idempotency_key,
            args.max_monthly_usd, args.ttl,
        )
    if command == 'preview-verify':
        states = json.loads(args.states)
        if not isinstance(states, dict):
            raise ValueError('--states must be a JSON object')
        return client.verify_preview(args.proof_id, states)
    if command == 'case-study-publish':
        assumptions = json.loads(args.assumptions)
        if not isinstance(assumptions, list):
            raise ValueError('--assumptions must be a JSON list')
        return client.publish_case_study(
            args.reconciliation_id, assumptions, args.savings,
        )
    if command == 'case-studies':
        return client.case_studies()
    if command == 'identity-providers':
        return client.identity_providers()
    if command == 'identity-verify':
        token = args.token
        if args.token_file:
            with open(args.token_file, encoding='utf-8') as handle:
                token = handle.read().strip()
        return client.identity_verify(args.provider, token)
    if command == 'scim-provision':
        resource = json.loads(args.resource)
        if not isinstance(resource, dict):
            raise ValueError('--resource must be a JSON object')
        return client.provision_scim(args.provider, resource, args.tenant)
    if command == 'identity-users':
        return client.identity_users()
    if command == 'migration-plan':
        return client.postgres_migration_plan()
    if command == 'migration-verify':
        return client.verify_postgres_migration()
    if command == 'persistence-status':
        return client.persistence_status()
    if command == 'tenants':
        return client.tenants()
    if command == 'tenant-create':
        metadata = json.loads(args.metadata)
        if not isinstance(metadata, dict):
            raise ValueError('--metadata must be a JSON object')
        return client.create_tenant(args.name, metadata)
    if command == 'tenant-state':
        if args.enabled is None:
            raise ValueError('specify exactly one of --enable or --disable')
        return client.set_tenant_state(args.name, args.enabled)
    if command == 'tenant-export':
        return client.export_tenant(args.name)
    if command == 'tenant-delete':
        return client.delete_tenant(args.name, confirm=args.confirm)
    if command == 'rbac-policies':
        return client.rbac_policies()
    if command == 'rbac-decision':
        metadata = json.loads(args.metadata)
        if not isinstance(metadata, dict):
            raise ValueError('--metadata must be a JSON object')
        return client.rbac_decision(args.resource, args.action, metadata)
    if command == 'cost-proof-export':
        return client.export_cost_proof()
    if command == 'cost-proof-retention':
        return client.apply_cost_proof_retention(args.days)
    if command == 'intelligence-status':
        return client.intelligence_status()
    if command == 'intelligence-sources':
        return client.intelligence_sources()
    if command == 'intelligence-tools':
        return client.intelligence_tools()
    if command == 'intelligence-query':
        sources = None
        if args.sources is not None:
            sources = json.loads(args.sources)
            if not isinstance(sources, list):
                raise ValueError('--sources must be a JSON list')
        return client.intelligence_query(' '.join(args.question), sources)
    if command in ('intelligence-propose', 'intelligence-proposal-approval'):
        steps = json.loads(args.steps)
        if not isinstance(steps, list):
            raise ValueError('--steps must be a JSON list')
        context = json.loads(args.context)
        if not isinstance(context, dict):
            raise ValueError('--context must be a JSON object')
        if command == 'intelligence-propose':
            return client.intelligence_proposal(
                args.name, steps, context, args.question_hash,
                args.approval_token,
            )
        return client.issue_intelligence_approval(
            args.name, steps, context, args.question_hash, args.ttl,
        )
    if command == 'intelligence-eval':
        return client.intelligence_eval()
    if command == 'intelligence-eval-run':
        return client.run_intelligence_eval()
    if command == 'jobs':
        jobs = client.jobs()
        if args.status:
            jobs = [job for job in jobs if job.get('status') == args.status]
        return jobs
    if command == 'enqueue':
        metadata = None
        if args.metadata is not None:
            try:
                metadata = json.loads(args.metadata)
            except ValueError as exc:
                raise ValueError(f'--metadata must be valid JSON: {exc}') from exc
            if not isinstance(metadata, (dict, list, str)):
                raise ValueError('--metadata must be a JSON object, array or string')
        return client.enqueue(
            args.kind,
            max_attempts=args.attempts,
            idempotency_key=args.idempotency_key,
            priority=args.priority,
            metadata=metadata,
        )
    if command == 'cancel':
        return client.cancel(args.id)
    if command == 'retry':
        return client.retry(args.id)
    if command == 'status':
        return client.worker_status()
    if command == 'run-one':
        return client.run_one()
    if command == 'metrics':
        return client.metrics()
    if command == 'audit':
        return client.audit()
    raise ValueError(f'Unknown command: {command}')  # pragma: no cover - argparse guards this


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI; return a process exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse handles --help and usage errors itself
        return int(exc.code or 0)

    if not args.command:
        parser.print_usage(sys.stderr)
        return _usage_error('a command is required (see --help)')

    if args.verbose:
        print(f'pea: connecting to {args.url}', file=sys.stderr)

    try:
        with PeaCloudClient(
            base_url=args.url,
            token=args.token,
            role=args.role,
            tenant=args.tenant,
        ) as client:
            data = _invoke(client, args)
    except ValueError as exc:
        return _usage_error(str(exc))
    except PeaCloudError as exc:
        print(f'pea: error: {exc.detail} (HTTP {exc.status_code})', file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f'pea: error: {exc}', file=sys.stderr)
        return 1

    headers = {
        'health': ['status', 'version'],
        'resources': ['id', 'name', 'provider', 'region', 'state'],
        'handlers': ['name', 'description', 'read_only'],
        'sources': ['name', 'type', 'tenant', 'regions'],
        'findings': ['id', 'severity', 'rule', 'resource_name', 'message'],
        'policies': ['name', 'severity', 'enabled', 'description'],
        'cost-anomalies': ['resource_id', 'date', 'actual', 'expected', 'delta_pct', 'severity'],
        'cost-ledger': ['job_id', 'kind', 'estimated_usd', 'actual_usd', 'delta_usd'],
        'budgets': ['name', 'scope', 'spent', 'limit', 'percent', 'status'],
        'budget-config': ['name', 'tenant', 'amount_usd', 'period', 'enabled'],
        'rightsizing': ['rule', 'severity', 'resource_name', 'savings_usd', 'message'],
        'rightsizing-refresh': ['tenant', 'count'],
        'templates': ['name', 'description', 'estimated_monthly_usd'],
        'workflows': ['id', 'name', 'status', 'created_at'],
        'workflow': ['id', 'name', 'status'],
        'workflow-status': ['id', 'name', 'status', 'steps_total', 'steps_completed'],
        'integrations': ['name', 'capability'],
        'mcp-tools': ['name', 'permission', 'read_only', 'description'],
        'runbooks': ['name', 'title', 'severity', 'estimated_monthly_usd'],
        'marketplace': ['name', 'version', 'trust', 'enabled'],
        'modes': ['name', 'description', 'deployment_ready'],
        'apply-plans': ['id', 'name', 'tenant', 'status'],
        'apply-adapters': ['name', 'mutating', 'description'],
        'snapshots': ['id', 'name', 'tenant', 'created_at', 'resource_count'],
        'views': ['name', 'tenant', 'description'],
        'drift-rules': ['name', 'severity', 'description', 'enabled'],
        'policy-bundles': ['name', 'version', 'trust', 'enabled'],
        'schedules': ['id', 'kind', 'interval_seconds', 'enabled', 'next_run_at'],
        'alerts': ['id', 'severity', 'title', 'tenant'],
        'relationships': ['tenant', 'node_count', 'edge_count', 'heuristic'],
        'rel-neighbors': ['id', 'direction', 'kind', 'related_id'],
        'rel-cycles': ['cycle'],
        'discovery-sources': ['name', 'kind', 'tenant', 'scope', 'valid'],
        'discovery-source-create': ['name', 'kind', 'tenant', 'scope', 'valid'],
        'discovery-plan': ['tenant', 'source_count', 'supported', 'unsupported'],
        'view-access': ['name', 'owner', 'visibility', 'shared_with'],
        'trust-keys': ['kid', 'status', 'source', 'checksum'],
        'engines': ['name', 'kind', 'endpoint', 'enabled'],
        'bundle-trust': ['bundle', 'tier', 'signed', 'attested'],
        'provider-plan': ['name', 'provider', 'origin', 'apply_allowed'],
        'cost-reconciliations': ['id', 'created_at', 'actual_usd', 'expected_usd', 'variance_pct'],
        'case-studies': ['id', 'reconciliation_id', 'savings_claim_status', 'created_at'],
        'identity-users': ['id', 'tenant', 'provider', 'subject', 'role', 'active'],
        'intelligence-sources': ['name', 'tenant', 'kind', 'status', 'chunks'],
        'intelligence-tools': ['name', 'permission', 'read_only', 'description'],
        'intelligence-eval': ['tenant', 'suite', 'passed', 'passed_count', 'failed_count'],
        'intelligence-eval-run': ['tenant', 'suite', 'passed', 'passed_count', 'failed_count'],
        'tenants': ['name', 'status', 'created_at'],
        'jobs': ['id', 'kind', 'status', 'priority', 'attempts'],
        'enqueue': ['id', 'kind', 'status', 'priority', 'attempts'],
        'cancel': ['id', 'kind', 'status'],
        'retry': ['id', 'kind', 'status'],
        'audit': ['timestamp', 'user', 'action', 'resource', 'tenant'],
    }.get(args.command)
    if args.command == 'query' and not args.as_json and isinstance(data, dict):
        print(format_table(data.get('rows', []), data.get('columns', [])))
        print(f"\n({data.get('row_count', 0)} rows)")
    else:
        _emit(data, args.as_json, headers)
    if (
        args.command == 'cost-reconcile'
        and isinstance(data, dict)
        and not (data.get('gate') or {}).get('passed', False)
    ):
        reasons = ', '.join((data.get('gate') or {}).get('reasons', [])) or 'unknown variance'
        print(f'pea: cost gate failed: {reasons}', file=sys.stderr)
        return 2
    if (
        args.command == 'intelligence-eval-run'
        and isinstance(data, dict)
        and not data.get('passed', False)
    ):
        failed = data.get('failed_count', 0)
        print(f'pea: intelligence eval gate failed: {failed} case(s)', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
