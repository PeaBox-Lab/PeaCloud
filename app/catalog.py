"""Offline self-service catalog of safe, approval-gated workflow plans.

The catalog only *describes* workflows.  Rendering a template resolves inputs
and placeholders into a plain workflow plan; it never executes a handler,
contacts a cloud provider or provisions anything.  Quotas are process-local
configuration checked before a plan is handed back to a caller.
"""

from __future__ import annotations

import copy
import math
import re
import threading
from dataclasses import dataclass, fields
from typing import Optional

DEFAULT_MAX_ENVIRONMENTS = 5
DEFAULT_MAX_MONTHLY_USD = 200.0

_PLACEHOLDER_RE = re.compile(r'\{\s*input\.([A-Za-z_][A-Za-z0-9_]*)\s*\}')
_FULL_PLACEHOLDER_RE = re.compile(r'^\s*\{\s*input\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\s*$')


def _to_float(value, default: float = 0.0) -> float:
    """Best-effort finite float conversion, with a safe fallback."""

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


def _to_int(value, field: str = 'value') -> int:
    """Strict integer conversion with a useful error message."""

    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError):
            raise ValueError(f"Input '{field}' must be an integer, got {value!r}") from None


def _safe_int(value, default: int = 0) -> int:
    try:
        return _to_int(value)
    except ValueError:
        return default


def _coerce_input_value(name: str, spec: dict, value):
    """Coerce a resolved input according to its declared type."""

    kind = str(spec.get('type') or 'string').strip().lower()
    if kind in ('int', 'integer'):
        return _to_int(value, name)
    if kind in ('float', 'number', 'decimal'):
        return _to_float(value)
    if kind in ('bool', 'boolean'):
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ('true', '1', 'yes', 'on'):
                return True
            if lowered in ('false', '0', 'no', 'off'):
                return False
        return bool(value)
    return value


@dataclass
class Template:
    """A reusable, declarative workflow definition.

    ``inputs`` maps input names to their schema
    (``type``/``default``/``required``/``description``).  ``steps`` is a list
    of plain job descriptions using ``{input.<name>}`` placeholders.
    """

    name: str
    description: str = ''
    inputs: Optional[dict] = None
    steps: Optional[list] = None
    estimated_monthly_usd: float = 0.0
    tags: Optional[dict] = None

    def __post_init__(self) -> None:
        self.name = str(self.name or '').strip()
        self.description = str(self.description or '')
        self.inputs = copy.deepcopy(self.inputs) if isinstance(self.inputs, dict) else {}
        self.steps = copy.deepcopy(self.steps) if isinstance(self.steps, (list, tuple)) else []
        self.tags = copy.deepcopy(self.tags) if isinstance(self.tags, dict) else {}
        self.estimated_monthly_usd = round(max(0.0, _to_float(self.estimated_monthly_usd)), 2)

    def to_dict(self) -> dict:
        """Return a JSON-friendly, independent copy of the definition."""

        return {
            'name': self.name,
            'description': self.description,
            'inputs': copy.deepcopy(self.inputs),
            'steps': copy.deepcopy(self.steps),
            'estimated_monthly_usd': self.estimated_monthly_usd,
            'tags': copy.deepcopy(self.tags),
        }

    def __getitem__(self, key: str):
        """Allow dict-style reads (``template['name']``) for API-style callers."""

        return self.to_dict()[key]

    def get(self, key: str, default=None):
        return self.to_dict().get(key, default)


_TEMPLATE_FIELDS = {field.name for field in fields(Template)}


def _coerce_template(value) -> Template:
    if isinstance(value, Template):
        return value
    if isinstance(value, dict):
        kwargs = {key: item for key, item in value.items() if key in _TEMPLATE_FIELDS}
        if not kwargs.get('name'):
            raise ValueError('Template dicts require a name')
        return Template(**kwargs)
    raise TypeError(f'Expected Template or dict, got {type(value).__name__}')


# Registry keyed by template name.  Values are Template objects that also
# support dict-style reads for convenience.
templates: dict[str, Template] = {}
_registry_lock = threading.Lock()


def register_template(template) -> Template:
    """Register a template once; repeat registrations are no-ops.

    The first definition for a name wins, so re-registering a built-in cannot
    silently replace its approval gates or rollback configuration.
    """

    parsed = _coerce_template(template)
    if not parsed.name:
        raise ValueError('Template requires a non-empty name')

    with _registry_lock:
        existing = templates.get(parsed.name)
        if existing is not None:
            return copy.deepcopy(existing)
        stored = copy.deepcopy(parsed)
        templates[parsed.name] = stored
        return copy.deepcopy(stored)


def get_template(name: str) -> Optional[Template]:
    """Return an independent copy of a registered template, or ``None``."""

    with _registry_lock:
        found = templates.get(str(name))
    return copy.deepcopy(found) if found is not None else None


def list_templates() -> list[dict]:
    """Return lightweight summaries of every registered template."""

    with _registry_lock:
        registered = [copy.deepcopy(item) for item in templates.values()]
    registered.sort(key=lambda item: item.name)
    return [
        {
            'name': item.name,
            'description': item.description,
            'inputs': copy.deepcopy(item.inputs),
            'estimated_monthly_usd': item.estimated_monthly_usd,
            'tags': copy.deepcopy(item.tags),
        }
        for item in registered
    ]


def _render_string(text: str, values: dict):
    whole = _FULL_PLACEHOLDER_RE.match(text)
    if whole and whole.group(1) in values:
        # Preserve the resolved type (notably the integer ttl_hours).
        return copy.deepcopy(values[whole.group(1)])

    def replace(match: re.Match) -> str:
        name = match.group(1)
        if name not in values:
            return match.group(0)
        return str(values[name])

    return _PLACEHOLDER_RE.sub(replace, text)


def _render_value(value, resolved_inputs: dict):
    """Recursively render ``{input.*}`` placeholders in payload values."""

    if isinstance(value, str):
        return _render_string(value, resolved_inputs)
    if isinstance(value, dict):
        return {
            str(_render_value(key, resolved_inputs)): _render_value(item, resolved_inputs)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_render_value(item, resolved_inputs) for item in value]
    if isinstance(value, tuple):
        return tuple(_render_value(item, resolved_inputs) for item in value)
    return value


def render_template(name: str, inputs: Optional[dict] = None) -> dict:
    """Render a registered template into a plain, non-executing workflow plan.

    Required inputs are enforced, unknown inputs are rejected, declared
    defaults are applied and ``{input.*}`` placeholders in step payloads are
    resolved recursively.  The registered template is never modified.
    """

    supplied = inputs if inputs is not None else {}
    if not isinstance(supplied, dict):
        raise ValueError('inputs must be a dict')

    template = get_template(name)
    if template is None:
        raise ValueError(f'Unknown template: {name}')

    specs = template.inputs
    unknown = sorted(str(key) for key in supplied if key not in specs)
    if unknown:
        raise ValueError(
            f"Unknown input(s) for template '{template.name}': {', '.join(unknown)}"
        )

    resolved: dict = {}
    for input_name, raw_spec in specs.items():
        spec = raw_spec if isinstance(raw_spec, dict) else {}
        value = supplied.get(input_name)
        if value is None or (isinstance(value, str) and not value.strip()):
            if spec.get('required'):
                raise ValueError(f"Missing required input for template '{template.name}': {input_name}")
            value = spec.get('default')
        resolved[input_name] = _coerce_input_value(input_name, spec, value)

    steps = copy.deepcopy(template.steps)
    for step in steps:
        if not isinstance(step, dict):
            continue
        for key in ('payload', 'rollback_payload', 'rollback'):
            if key in step:
                step[key] = _render_value(step[key], resolved)

    return {
        'name': template.name,
        'description': template.description,
        'inputs': resolved,
        'steps': steps,
        'estimated_monthly_usd': template.estimated_monthly_usd,
        'tags': copy.deepcopy(template.tags),
    }


@dataclass
class Quota:
    """Per-tenant limits for self-service environments."""

    tenant: str
    max_environments: int = DEFAULT_MAX_ENVIRONMENTS
    max_monthly_usd: float = DEFAULT_MAX_MONTHLY_USD
    enabled: bool = True

    def __post_init__(self) -> None:
        self.tenant = str(self.tenant or '').strip()
        self.max_environments = max(0, _safe_int(self.max_environments, DEFAULT_MAX_ENVIRONMENTS))
        self.max_monthly_usd = round(max(0.0, _to_float(self.max_monthly_usd)), 2)
        self.enabled = bool(self.enabled)

    def to_dict(self) -> dict:
        return {
            'tenant': self.tenant,
            'max_environments': self.max_environments,
            'max_monthly_usd': self.max_monthly_usd,
            'enabled': self.enabled,
        }

    def __getitem__(self, key: str):
        return self.to_dict()[key]

    def get(self, key: str, default=None):
        return self.to_dict().get(key, default)


_QUOTA_FIELDS = {field.name for field in fields(Quota)}


def _coerce_quota(value) -> Quota:
    if isinstance(value, Quota):
        return value
    if isinstance(value, dict):
        kwargs = {key: item for key, item in value.items() if key in _QUOTA_FIELDS}
        if not kwargs.get('tenant'):
            raise ValueError('Quota dicts require a tenant')
        return Quota(**kwargs)
    raise TypeError(f'Expected Quota or dict, got {type(value).__name__}')


class QuotaStore:
    """In-memory quotas keyed by tenant."""

    def __init__(self) -> None:
        self._by_tenant: dict[str, Quota] = {}
        self._lock = threading.Lock()

    def add(self, quota) -> Quota:
        """Add (or replace) a tenant's quota; return an independent copy."""

        parsed = _coerce_quota(quota)
        if not parsed.tenant:
            raise ValueError('Quota requires a non-empty tenant')
        stored = copy.deepcopy(parsed)
        with self._lock:
            self._by_tenant[parsed.tenant] = stored
        return copy.deepcopy(stored)

    def for_tenant(self, tenant: str) -> Optional[Quota]:
        """Return a copy of one tenant's quota, or ``None`` when absent."""

        with self._lock:
            found = self._by_tenant.get(str(tenant))
        return copy.deepcopy(found) if found is not None else None

    def clear(self, tenant: Optional[str] = None) -> None:
        """Remove one tenant's quota, or all quotas when ``tenant`` is None."""

        with self._lock:
            if tenant is None:
                self._by_tenant.clear()
            else:
                self._by_tenant.pop(str(tenant), None)


quota_store = QuotaStore()
# Alias for callers that prefer a constant-style name.
QUOTA_STORE = quota_store


def check_quota(tenant: str, active_environments: int, estimated_monthly_usd: float) -> dict:
    """Evaluate a tenant's quota against a (post-request) environment count.

    ``active_environments`` is the count *after* the requested environment is
    added; callers therefore pass ``current + 1``.  A disabled quota always
    allows the request, while an unconfigured tenant gets the default limits.
    """

    quota = quota_store.for_tenant(tenant) or Quota(tenant=str(tenant))
    active = max(0, _safe_int(active_environments))
    estimate = max(0.0, _to_float(estimated_monthly_usd))
    reasons: list[str] = []

    if quota.enabled:
        if active > quota.max_environments:
            reasons.append(
                f'active environments {active} exceeds max {quota.max_environments}'
            )
        if estimate > quota.max_monthly_usd:
            reasons.append(
                f'estimated monthly USD {estimate:.2f} exceeds max {quota.max_monthly_usd:.2f}'
            )

    return {
        'allowed': not reasons,
        'tenant': str(tenant),
        'active_environments': active,
        'max_environments': quota.max_environments,
        'estimated_monthly_usd': round(estimate, 2),
        'max_monthly_usd': quota.max_monthly_usd,
        'reasons': reasons,
    }


def request_environment(
    tenant: str,
    template_name: str,
    inputs: Optional[dict] = None,
    active_environments: int = 0,
) -> dict:
    """Build an approval-gated plan and check its tenant quota.

    Nothing is executed.  Even when the quota denies the request, the fully
    rendered plan is returned so callers can show what was requested and why
    it was rejected.
    """

    rendered = render_template(template_name, inputs)
    decision = check_quota(
        tenant,
        _safe_int(active_environments) + 1,
        rendered['estimated_monthly_usd'],
    )

    context = {'tenant': tenant}
    context.update(rendered['inputs'])
    workflow = {
        'name': rendered['name'],
        'steps': copy.deepcopy(rendered['steps']),
        'context': context,
    }

    return {
        'allowed': decision['allowed'],
        'reason': '; '.join(decision['reasons']) if decision['reasons'] else 'within tenant quota',
        'quota': decision,
        'template': rendered,
        'workflow': workflow,
    }


# ---------------------------------------------------------------------------
# Built-in templates.  Every mutating step is approval-gated and has a
# diagnostic rollback; no step performs a real provisioning action.
# ---------------------------------------------------------------------------

register_template(Template(
    name='preview-env',
    description='Approval-gated preview environment for a service branch.',
    inputs={
        'service': {
            'type': 'string', 'default': None, 'required': True,
            'description': 'Service name to preview',
        },
        'branch': {
            'type': 'string', 'default': 'main', 'required': False,
            'description': 'Git branch to build',
        },
        'ttl_hours': {
            'type': 'integer', 'default': 24, 'required': False,
            'description': 'Hours before the preview is torn down',
        },
        'region': {
            'type': 'string', 'default': 'ap-south-1', 'required': False,
            'description': 'Region label for the preview plan',
        },
    },
    steps=[
        {
            'id': 'validate-inputs',
            'kind': 'discovery',
            'read_only': True,
            'payload': {
                'action': 'validate-preview-inputs',
                'service': '{input.service}',
                'branch': '{input.branch}',
                'ttl_hours': '{input.ttl_hours}',
                'region': '{input.region}',
            },
        },
        {
            'id': 'create-preview',
            'kind': 'diagnostic',
            'approval_required': True,
            'read_only': False,
            'payload': {
                'action': 'create-preview',
                'service': '{input.service}',
                'branch': '{input.branch}',
                'ttl_hours': '{input.ttl_hours}',
                'region': '{input.region}',
            },
            'rollback_kind': 'diagnostic',
            'rollback_payload': {'action': 'destroy-preview'},
            'rollback': {'action': 'destroy-preview'},
        },
        {
            'id': 'smoke-test',
            'kind': 'diagnostic',
            'depends_on': ['create-preview'],
            'payload': {
                'action': 'smoke-test',
                'service': '{input.service}',
            },
        },
    ],
    estimated_monthly_usd=25,
    tags={'purpose': 'preview', 'managed-by': 'peacloud'},
))

register_template(Template(
    name='sandbox',
    description='Short-lived, approval-gated sandbox owned by a developer.',
    inputs={
        'owner': {
            'type': 'string', 'default': None, 'required': True,
            'description': 'Developer or team owning the sandbox',
        },
        'size': {
            'type': 'string', 'default': 'small', 'required': False,
            'description': 'Sandbox size label',
        },
    },
    steps=[
        {
            'id': 'create-sandbox',
            'kind': 'diagnostic',
            'approval_required': True,
            'read_only': False,
            'payload': {
                'action': 'create-sandbox',
                'owner': '{input.owner}',
                'size': '{input.size}',
            },
            'rollback_kind': 'diagnostic',
            'rollback_payload': {'action': 'destroy-sandbox'},
            'rollback': {'action': 'destroy-sandbox'},
        },
    ],
    estimated_monthly_usd=10,
    tags={'purpose': 'sandbox', 'managed-by': 'peacloud'},
))

register_template(Template(
    name='cost-review',
    description='Read-only cost estimate and report for a provider.',
    inputs={
        'provider': {
            'type': 'string', 'default': 'all', 'required': False,
            'description': 'Provider label to review, or all',
        },
    },
    steps=[
        {
            'id': 'estimate-cost',
            'kind': 'cost_estimate',
            'read_only': True,
            'payload': {
                'provider': '{input.provider}',
                'resources': [
                    {
                        'id': 'review-{input.provider}',
                        'type': 'virtual machine',
                        'provider': '{input.provider}',
                        'count': 1,
                    },
                ],
            },
        },
        {
            'id': 'report',
            'kind': 'diagnostic',
            'read_only': True,
            'depends_on': ['estimate-cost'],
            'payload': {
                'action': 'cost-report',
                'provider': '{input.provider}',
            },
        },
    ],
    estimated_monthly_usd=0,
    tags={'purpose': 'cost-review', 'managed-by': 'peacloud'},
))
