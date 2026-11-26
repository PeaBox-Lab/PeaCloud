"""Command-line interface for PeaCloud.

Uses only the standard library plus ``httpx`` (via :mod:`pea.sdk`).
"""

import argparse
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
    return 0


if __name__ == '__main__':
    sys.exit(main())
