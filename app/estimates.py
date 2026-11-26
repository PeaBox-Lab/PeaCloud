"""Offline cost estimates for resources, plans and jobs.

The rate card and job heuristics are deliberately static: they give operators
an order-of-magnitude number without contacting a cloud provider or billing
API.  All results carry an explicit ``basis`` so they are never mistaken for
actual provider invoices.
"""

from __future__ import annotations

import math

# Illustrative USD/month values for local tooling only.
RATE_CARD = {
    'virtual machine': 100.0,
    'vm': 100.0,
    'database': 80.0,
    'db': 80.0,
    'object storage': 10.0,
    'storage': 10.0,
    'pod': 12.0,
    'namespace': 0.0,
}
UNRATED_MONTHLY_USD = 5.0

JOB_BASE_USD = {
    'hash': 0.01,
    'uuid': 0.01,
    'json_validate': 0.01,
    'jwt_decode': 0.01,
    'cron_parse': 0.02,
    'json_diff': 0.02,
    'log_redact': 0.05,
    'tag_audit': 0.05,
    'idle_check': 0.05,
    'cost_estimate': 0.05,
    'discovery': 0.10,
    'inventory-refresh': 0.10,
    'diagnostic': 0.10,
    'test-fail': 0.50,
}
JOB_PER_ITEM_USD = 0.01
MAX_JOB_ESTIMATE_USD = 0.50
JOB_BASIS = 'job-heuristic-v1'
COUNT_KEYS = ('items', 'resources', 'count', 'records', 'entries', 'lines',
              'findings', 'projects', 'jobs')


def _to_float(value, default: float = 0.0) -> float:
    """Best-effort numeric conversion, including Infracost's string costs."""

    if isinstance(value, bool):
        return float(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        try:
            number = float(str(value).replace('$', '').replace(',', '').strip())
        except (TypeError, ValueError):
            return default
    return number if math.isfinite(number) else default


def _count(value) -> int:
    return max(0, int(_to_float(value)))


def _label(resource: dict, index: int, *keys) -> str:
    for key in keys:
        if resource.get(key) not in (None, ''):
            return str(resource[key])
    return f'resource-{index}'


def estimate_resources(resources: list[dict]) -> dict:
    """Estimate monthly USD for a list of resources using the static rate card.

    Unknown types use a conservative ``$5``/month placeholder.  An optional
    ``count`` field multiplies the per-resource rate.
    """

    items = []
    total = 0.0
    for index, raw_resource in enumerate(resources or []):
        resource = raw_resource if isinstance(raw_resource, dict) else {}
        resource_type = str(resource.get('type') or resource.get('name') or 'unknown')
        key = resource_type.strip().lower()
        rate = RATE_CARD.get(key, UNRATED_MONTHLY_USD)
        count = _count(resource.get('count', 1))
        monthly = round(rate * count, 2)
        total += monthly
        items.append({
            'id': _label(resource, index, 'id', 'name'),
            'type': resource_type,
            'count': count,
            'rate_usd': round(rate, 2),
            'monthly_usd': monthly,
            'note': (
                'static rate card'
                if key in RATE_CARD
                else 'unrated type; conservative default'
            ),
        })
    return {
        'currency': 'USD',
        'monthly_usd': round(total, 2),
        'basis': 'static-rate-card-v3',
        'items': items,
    }


def _cost_fields(resource: dict) -> tuple[float, str]:
    """Read a monthly cost from an Infracost-style resource dict."""

    if 'monthlyCost' in resource:
        return _to_float(resource.get('monthlyCost')), 'monthlyCost from Infracost breakdown'
    if 'monthly_usd' in resource:
        return _to_float(resource.get('monthly_usd')), 'monthly_usd from plan resource'
    if 'monthly_cost' in resource:
        return _to_float(resource.get('monthly_cost')), 'monthly_cost from plan resource'

    components = resource.get('costComponents')
    if isinstance(components, list) and components:
        valid = [component for component in components if isinstance(component, dict)]
        found = [
            component
            for component in valid
            if any(
                key in component
                for key in ('monthlyCost', 'monthly_usd', 'monthly_cost')
            )
        ]
        if found:
            amount = sum(
                _to_float(
                    component.get(
                        'monthlyCost',
                        component.get('monthly_usd', component.get('monthly_cost', 0.0)),
                    )
                )
                for component in found
            )
            return amount, 'sum of Infracost costComponents'
        return 0.0, 'costComponents present but monthly cost missing; counted as 0'
    return 0.0, 'missing monthly cost; counted as 0'


def _plan_items(resources, project_name: str) -> list[dict]:
    items = []
    if not isinstance(resources, list):
        return items
    for index, raw_resource in enumerate(resources):
        resource = raw_resource if isinstance(raw_resource, dict) else {}
        amount, note = _cost_fields(resource)
        count = _count(resource.get('count', 1))
        items.append({
            'project': project_name,
            'name': _label(resource, index, 'name', 'address', 'id'),
            'type': str(resource.get('type') or resource.get('resource_type') or ''),
            'count': count,
            'monthly_usd': round(amount * count, 2),
            'note': note,
        })
    return items


def estimate_plan(plan: dict) -> dict:
    """Estimate monthly USD from an Infracost JSON plan or a simple resource list.

    Infracost plans are read from ``projects[].breakdown.resources[]`` (with
    ``monthlyCost`` or ``costComponents[].monthlyCost``).  PeaCloud/Terraform-like
    plans are read from ``resources[]`` with ``type``, ``count`` and
    ``monthly_usd``.  Missing or unrecognized cost fields contribute zero with
    an explanatory note.  Only a non-dict ``plan`` raises ``ValueError``.
    """

    if not isinstance(plan, dict):
        raise ValueError('plan must be a dict')

    items: list[dict] = []
    projects: list[dict] = []
    basis = 'unknown-plan-v1'

    raw_projects = plan.get('projects')
    if isinstance(raw_projects, list):
        basis = 'infracost-breakdown-v1'
        for index, raw_project in enumerate(raw_projects):
            project = raw_project if isinstance(raw_project, dict) else {}
            name = str(project.get('name') or f'project-{index}')
            breakdown = project.get('breakdown')
            if not isinstance(breakdown, dict):
                breakdown = {}
            resources = breakdown.get('resources')
            if not isinstance(resources, list):
                resources = project.get('resources')
            project_items = _plan_items(resources, name)

            # Some Infracost exports put cost components directly on a project.
            project_items.extend(_plan_items(project.get('costComponents'), name))
            items.extend(project_items)
            projects.append({
                'name': name,
                'monthly_usd': round(sum(item['monthly_usd'] for item in project_items), 2),
                'resources': len(project_items),
            })

    simple_resources = plan.get('resources')
    if isinstance(simple_resources, list):
        if not projects:
            basis = 'peacloud-resource-list-v1'
        simple_items = _plan_items(simple_resources, 'default')
        items.extend(simple_items)
        projects.append({
            'name': 'default',
            'monthly_usd': round(sum(item['monthly_usd'] for item in simple_items), 2),
            'resources': len(simple_items),
        })

    if not items and not projects:
        items.append({
            'project': 'default',
            'name': 'unknown',
            'type': '',
            'count': 0,
            'monthly_usd': 0.0,
            'note': 'no recognized cost fields; counted as 0',
        })

    return {
        'currency': 'USD',
        'monthly_usd': round(sum(item['monthly_usd'] for item in items), 2),
        'basis': basis,
        'projects': projects,
        'items': items,
    }


def estimate_job(kind, metadata=None) -> dict:
    """Return a deterministic, offline heuristic estimate for a job kind."""

    label = str(kind)
    key = label.strip().lower().replace('_', '-')
    meta = metadata if isinstance(metadata, dict) else {}
    base = JOB_BASE_USD.get(key)
    if base is None:
        return {
            'kind': label,
            'estimated_usd': 0.01,
            'currency': 'USD',
            'basis': JOB_BASIS,
            'note': 'unrated; conservative default',
        }

    count = 0
    for field in COUNT_KEYS:
        if field in meta:
            count = _count(meta[field])
            break
    amount = min(MAX_JOB_ESTIMATE_USD, base + count * JOB_PER_ITEM_USD)
    note = f'heuristic base ${base:.2f}'
    if count:
        note += f' + {count} item(s)'
    note += '; offline estimate'
    return {
        'kind': label,
        'estimated_usd': round(amount, 2),
        'currency': 'USD',
        'basis': JOB_BASIS,
        'note': note,
    }


def compare_estimate(estimated_usd, actual_usd) -> dict:
    """Compare an estimate with the actual amount, with safe zero handling."""

    estimated = max(0.0, _to_float(estimated_usd))
    actual = max(0.0, _to_float(actual_usd))
    delta = actual - estimated
    percent = (delta / estimated * 100.0) if estimated > 0 else 0.0
    rounded = round(delta, 2)
    return {
        'estimated_usd': round(estimated, 2),
        'actual_usd': round(actual, 2),
        'delta_usd': rounded,
        'delta': rounded,  # alias for callers that don't use the _usd suffix
        'percent': round(percent, 2),
    }
