"""Governed, offline MCP-style tool server for PeaCloud.

Tools are explicit, tenant-scoped callables. Every built-in tool is read-only by
default; the only mutation is ``create_workflow``, which creates an offline
*planned* workflow and never executes steps or contacts a provider. Mutating
tools require a short-lived HMAC approval token bound to the tool, the exact
arguments, the tenant and the subject.

This module performs no network calls and has no LLM dependency.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from app import budgets, cost, estimates, inventory, policy, query, rightsizing, workflows

APPROVAL_ENV = 'PEACLOUD_APPROVAL_SECRET'
_DEFAULT_TTL_SECONDS = 300
_PUBLIC_TOKEN_FIELDS = (
    'token', 'tool', 'arguments_hash', 'tenant', 'subject', 'expires_at',
)
_TOKEN_PAYLOAD_FIELDS = (
    'tool', 'arguments_hash', 'tenant', 'subject', 'expires_at',
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class ToolError(Exception):
    """Base error for tool registration, validation and execution."""


class ApprovalRequired(ToolError):
    """A governed tool call needs (or failed to verify) an approval token."""

    def __init__(self, message: Any = 'approval required', requirements=None) -> None:
        # Accept either ``ApprovalRequired(requirements)`` or
        # ``ApprovalRequired(message, requirements)`` so callers can stay terse.
        if isinstance(message, dict) and requirements is None:
            requirements, message = message, 'approval required'
        elif isinstance(message, dict) and isinstance(requirements, str):
            message, requirements = requirements, message
        super().__init__(message)
        supplied = requirements if isinstance(requirements, dict) else {}
        self.requirements = {
            'tool': supplied.get('tool'),
            'arguments_hash': supplied.get('arguments_hash'),
            'expires_at': supplied.get('expires_at'),
        }


# ---------------------------------------------------------------------------
# Tool definitions and registry
# ---------------------------------------------------------------------------

@dataclass
class Tool:
    """One callable exposed by the MCP-style server."""

    name: str
    description: str
    permission: str
    handler: Callable
    read_only: bool = True
    allowlist_reason: str = ''

    def to_dict(self) -> dict:
        """Return a JSON-friendly description; the callable is never exposed."""
        return {
            'name': self.name,
            'description': self.description,
            'permission': self.permission,
            'read_only': self.read_only,
            'allowlist_reason': self.allowlist_reason,
        }


class ToolRegistry:
    """In-memory catalog of built-in and custom tools."""

    _FIELDS = (
        'name', 'description', 'permission', 'handler', 'read_only',
        'allowlist_reason',
    )

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._builtins: dict[str, Tool] = {}

    @classmethod
    def _coerce(cls, tool: Any) -> Tool:
        if isinstance(tool, Tool):
            parsed = tool
        elif isinstance(tool, dict):
            kwargs = {key: tool[key] for key in cls._FIELDS if key in tool}
            kwargs.setdefault('description', '')
            parsed = Tool(**kwargs)
        else:
            raise ToolError('tool must be a Tool instance or a dict')
        if not isinstance(parsed.name, str) or not parsed.name.strip():
            raise ToolError('tool requires a non-empty name')
        if not isinstance(parsed.permission, str) or not parsed.permission.strip():
            raise ToolError(f'tool {parsed.name!r} requires a non-empty permission')
        if not callable(parsed.handler):
            raise ToolError(f'tool {parsed.name!r} requires a callable handler')
        parsed.read_only = bool(parsed.read_only)
        return parsed

    def register(self, tool: Any, replace: bool = False) -> Tool:
        """Register a Tool (or tool dict); duplicates require ``replace=True``."""
        parsed = self._coerce(tool)
        if parsed.name in self._tools and not replace:
            raise ToolError(f'tool already registered: {parsed.name}')
        self._tools[parsed.name] = parsed
        return parsed

    def _register_builtin(self, tool: Tool) -> None:
        """Install a built-in and remember its original for ``clear()``."""
        parsed = self._coerce(tool)
        self._tools[parsed.name] = parsed
        self._builtins[parsed.name] = parsed

    def get(self, name: str) -> Optional[Tool]:
        """Return the registered tool, or ``None`` when the name is unknown."""
        return self._tools.get(name)

    def list_tools(self, permissions: Optional[Iterable[str]] = None) -> list[dict]:
        """List tool descriptions, optionally filtered by principal permissions."""
        if permissions is None:
            allowed = None
        elif isinstance(permissions, str):
            allowed = {permissions}
        else:
            allowed = set(permissions)
        tools = list(self._tools.values())
        if allowed is not None:
            tools = [tool for tool in tools if tool.permission in allowed]
        return [tool.to_dict() for tool in tools]

    def describe(self, name: str) -> dict:
        """Describe one tool by name; the handler is never included."""
        tool = self.get(name)
        if tool is None:
            raise ToolError(f'unknown tool: {name}')
        return tool.to_dict()

    def clear(self) -> None:
        """Drop custom tools, restoring the original built-in definitions."""
        self._tools = dict(self._builtins)


tool_registry = ToolRegistry()


# ---------------------------------------------------------------------------
# Built-in handlers (all offline; no provider/network writes)
# ---------------------------------------------------------------------------

def _as_dicts(items: Any) -> list[dict]:
    """Normalize stores that yield objects or already-serialized dicts."""
    result = []
    for item in items or []:
        if isinstance(item, dict):
            result.append(dict(item))
        elif hasattr(item, 'to_dict') and callable(item.to_dict):
            result.append(item.to_dict())
        else:
            try:
                result.append(dict(item))
            except (TypeError, ValueError):
                result.append({'value': item})
    return result


def _inventory_list(arguments: dict, tenant: str, principal) -> list[dict]:
    return inventory.resource_dicts(tenant)


def _findings_list(arguments: dict, tenant: str, principal) -> list[dict]:
    store = getattr(policy, 'finding_store', None)
    if store is None:
        return []
    return _as_dicts(store.for_tenant(tenant))


def _query_inventory(arguments: dict, tenant: str, principal) -> dict:
    # run_query owns SELECT-only validation and raises app.query.QueryError
    # for writes, comments and unsafe statements.
    return query.run_query(
        arguments.get('sql'),
        inventory.resource_dicts(tenant),
        tenant,
        arguments.get('limit', 100),
    )


def _cost_summary(arguments: dict, tenant: str, principal) -> dict:
    # summarize() folds only ingested records; it never generates demo costs.
    return cost.summarize(tenant)


def _budget_status(arguments: dict, tenant: str, principal) -> list[dict]:
    records = _as_dicts(cost.costs_for(tenant))
    return budgets.evaluate(tenant, records)


def _rightsizing_list(arguments: dict, tenant: str, principal) -> list[dict]:
    store = getattr(rightsizing, 'recommendation_store', None)
    if store is None:
        return []
    return _as_dicts(store.for_tenant(tenant))


def _estimate_plan(arguments: dict, tenant: str, principal) -> dict:
    return estimates.estimate_plan(arguments.get('plan'))


def _create_workflow(arguments: dict, tenant: str, principal) -> dict:
    workflow = workflows.create_workflow(
        tenant,
        arguments.get('name'),
        arguments.get('steps'),
        arguments.get('context', {}),
    )
    return workflow.to_dict() if hasattr(workflow, 'to_dict') else dict(workflow)


def _intelligence_sources(arguments: dict, tenant: str, principal) -> list[dict]:
    # Imported lazily so the governed-intelligence module can reuse apply/mcp.
    from app import governed_intelligence
    return governed_intelligence.source_descriptors(
        tenant, arguments.get('sources')
    )


def _intelligence_query(arguments: dict, tenant: str, principal) -> dict:
    from app import governed_intelligence
    return governed_intelligence.query(
        arguments.get('question', ''), tenant, arguments.get('sources')
    )


def _intelligence_evaluate(arguments: dict, tenant: str, principal) -> dict:
    from app import governed_intelligence
    return governed_intelligence.evaluate(tenant)


def _intelligence_propose(arguments: dict, tenant: str, principal) -> dict:
    from app import governed_intelligence
    return governed_intelligence.propose(
        tenant,
        arguments.get('name', ''),
        arguments.get('steps', []),
        arguments.get('context', {}),
        arguments.get('question_hash'),
    )


_BUILTIN_TOOLS = (
    Tool(
        name='inventory_list',
        description="List the tenant's normalized inventory resources.",
        permission='resources:read',
        handler=_inventory_list,
    ),
    Tool(
        name='findings_list',
        description='List tenant-scoped policy findings and proposed actions.',
        permission='resources:read',
        handler=_findings_list,
    ),
    Tool(
        name='query_inventory',
        description="Run a read-only SELECT query over the tenant's inventory.",
        permission='resources:read',
        handler=_query_inventory,
    ),
    Tool(
        name='cost_summary',
        description='Summarize ingested tenant costs (no demo data is generated).',
        permission='resources:read',
        handler=_cost_summary,
    ),
    Tool(
        name='budget_status',
        description='Evaluate tenant budgets against ingested cost records.',
        permission='resources:read',
        handler=_budget_status,
    ),
    Tool(
        name='rightsizing_list',
        description='List stored offline rightsizing recommendations for the tenant.',
        permission='resources:read',
        handler=_rightsizing_list,
    ),
    Tool(
        name='estimate_plan',
        description='Estimate monthly cost from an offline plan document.',
        permission='resources:read',
        handler=_estimate_plan,
    ),
    Tool(
        name='create_workflow',
        description='Create an offline planned workflow; steps are not executed.',
        permission='job:create',
        handler=_create_workflow,
        read_only=False,
        allowlist_reason='creates an offline planned workflow; no provider writes',
    ),
    Tool(
        name='intelligence_sources',
        description='List tenant-allowlisted local documents without returning contents.',
        permission='resources:read',
        handler=_intelligence_sources,
    ),
    Tool(
        name='intelligence_query',
        description='Answer a read-only question from tenant-allowlisted local documents.',
        permission='resources:read',
        handler=_intelligence_query,
    ),
    Tool(
        name='intelligence_evaluate',
        description='Run the deterministic offline governance and red-team eval suite.',
        permission='audit:read',
        handler=_intelligence_evaluate,
    ),
    Tool(
        name='intelligence_propose',
        description='Create an offline apply plan from an intelligence proposal; never executes.',
        permission='job:create',
        handler=_intelligence_propose,
        read_only=False,
        allowlist_reason='creates a planned apply proposal; normal approval and risk gates still apply',
    ),
)
BUILTIN_TOOL_NAMES = frozenset(tool.name for tool in _BUILTIN_TOOLS)
for _builtin in _BUILTIN_TOOLS:
    tool_registry._register_builtin(_builtin)


# ---------------------------------------------------------------------------
# Approval tokens
# ---------------------------------------------------------------------------

# {token: public metadata}. Tokens are HMAC-SHA256 digests, so the map key is
# also the signature to compare against.
_APPROVALS: dict[str, dict] = {}
# Kept separately so token metadata stays exactly the public field set.
_APPROVAL_SECRETS: dict[str, bytes] = {}
_FALLBACK_SECRET: bytes = secrets.token_urlsafe(32).encode('utf-8')


def _secret() -> bytes:
    """Use a configured approval secret, else a random per-process secret."""
    configured = os.getenv(APPROVAL_ENV)
    return configured.encode('utf-8') if configured else _FALLBACK_SECRET


def _now() -> float:
    return time.time()


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'))
    except (TypeError, ValueError) as exc:
        raise ToolError(f'value must be JSON-serializable: {exc}') from exc


def _arguments_hash(arguments: Any) -> str:
    """SHA-256 of canonical JSON for the supplied arguments."""
    return hashlib.sha256(_canonical(arguments).encode('utf-8')).hexdigest()


def _token_payload(metadata: dict) -> dict:
    return {key: metadata.get(key) for key in _TOKEN_PAYLOAD_FIELDS}


def _sign(payload: dict, secret: bytes) -> str:
    message = _canonical(payload).encode('utf-8')
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _principal_value(principal: Any, field: str, default: Any = '') -> Any:
    value = getattr(principal, field, None)
    if value is None and isinstance(principal, dict):
        value = principal.get(field)
    return default if value is None else value


def _public_metadata(metadata: dict) -> dict:
    return {key: metadata.get(key) for key in _PUBLIC_TOKEN_FIELDS}


def _requirements(tool: Any, arguments: Any, expires_at: Any = None) -> dict:
    return {
        'tool': tool,
        'arguments_hash': _arguments_hash(arguments),
        'expires_at': expires_at,
    }


def issue_approval_token(
    tool: str,
    arguments: dict,
    principal: Any,
    ttl_seconds: int = _DEFAULT_TTL_SECONDS,
) -> dict:
    """Issue a token bound to tool, arguments, tenant, subject and expiry."""
    if not isinstance(tool, str) or not tool.strip():
        raise ToolError('tool must be a non-empty string')
    if not isinstance(arguments, dict):
        raise ToolError('arguments must be a dict')
    try:
        ttl = int(ttl_seconds)
    except (TypeError, ValueError):
        raise ToolError('ttl_seconds must be an integer') from None

    payload = {
        'tool': tool,
        'arguments_hash': _arguments_hash(arguments),
        'tenant': _principal_value(principal, 'tenant'),
        'subject': _principal_value(principal, 'subject'),
        'expires_at': _now() + ttl,
    }
    secret = _secret()
    token = _sign(payload, secret)
    metadata = dict(payload)
    metadata['token'] = token
    _APPROVALS[token] = metadata
    _APPROVAL_SECRETS[token] = secret
    return _public_metadata(metadata)


def verify_approval_token(
    token: Optional[str],
    tool: str,
    arguments: dict,
    principal: Any,
) -> dict:
    """Verify an approval token or raise :class:`ApprovalRequired`."""
    requirements = _requirements(tool, arguments)
    if not isinstance(token, str) or not token:
        raise ApprovalRequired('approval token required', requirements)
    metadata = _APPROVALS.get(token)
    if metadata is None:
        raise ApprovalRequired('approval token is not recognized', requirements)

    requirements['expires_at'] = metadata.get('expires_at')
    secret = _APPROVAL_SECRETS.get(token, _secret())
    try:
        matches = hmac.compare_digest(token, _sign(_token_payload(metadata), secret))
    except (TypeError, ValueError):
        matches = False
    if not matches:
        raise ApprovalRequired('approval token signature is invalid', requirements)
    if metadata.get('tool') != tool:
        raise ApprovalRequired('approval token is for a different tool', requirements)
    if metadata.get('arguments_hash') != requirements['arguments_hash']:
        raise ApprovalRequired('approval token does not match arguments', requirements)
    if (
        metadata.get('tenant') != _principal_value(principal, 'tenant')
        or metadata.get('subject') != _principal_value(principal, 'subject')
    ):
        raise ApprovalRequired('approval token is for a different principal', requirements)
    if _now() >= metadata.get('expires_at', 0):
        raise ApprovalRequired('approval token expired', requirements)
    return _public_metadata(metadata)


def revoke_approval_token(token: Optional[str]) -> bool:
    """Revoke a token; return ``True`` only when it was present."""
    if not isinstance(token, str):
        return False
    _APPROVAL_SECRETS.pop(token, None)
    return _APPROVALS.pop(token, None) is not None


def clear_approvals() -> None:
    """Drop every issued approval token (used to isolate tests)."""
    _APPROVALS.clear()
    _APPROVAL_SECRETS.clear()


# ---------------------------------------------------------------------------
# Invocation
# ---------------------------------------------------------------------------

def call_tool(
    name: str,
    arguments: dict,
    principal: Any,
    approval_token: Optional[str] = None,
) -> dict:
    """Call a registered tool under explicit permission and approval controls."""
    tool = tool_registry.get(name)
    if tool is None:
        raise ToolError(f'unknown tool: {name}')
    permissions = _principal_value(principal, 'permissions', ())
    if tool.permission not in permissions:
        raise ToolError(f'permission {tool.permission} required')
    if not isinstance(arguments, dict):
        raise ToolError('arguments must be a dict')
    if not tool.read_only:
        verify_approval_token(approval_token, name, arguments, principal)

    try:
        result = tool.handler(arguments, _principal_value(principal, 'tenant'), principal)
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(f'tool failed: {exc}') from exc
    if not isinstance(result, dict):
        result = {'value': result}
    return {
        'tool': name,
        'tenant': _principal_value(principal, 'tenant'),
        'read_only': tool.read_only,
        'result': result,
    }


def reset() -> None:
    """Clear approvals and custom tools; restore the built-in catalog."""
    clear_approvals()
    tool_registry.clear()


__all__ = [
    'APPROVAL_ENV',
    'ApprovalRequired',
    'BUILTIN_TOOL_NAMES',
    'Tool',
    'ToolError',
    'ToolRegistry',
    'call_tool',
    'clear_approvals',
    'issue_approval_token',
    'reset',
    'revoke_approval_token',
    'tool_registry',
    'verify_approval_token',
]
