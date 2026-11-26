"""Read-only adapter interface to explicitly registered external policy engines.

This module is opt-in and isolated: importing it never starts a service, loads
an engine binary, monitors a tenant, contacts a provider or writes findings. No
OPA, Cedar or Cloud Custodian binary is bundled here; compatibility means an
external service's HTTP API contract using the kinds ``opa``, ``cedar`` and
``custodian``. An external service must be explicitly registered and enabled
before an explicit :func:`evaluate` call sends anything to its endpoint.

Results are advisory, read-only finding dicts with no executable proposed
action. This is not compliance monitoring and not a compliance certification;
it is not a claim that PeaCloud implements a policy-as-code engine itself.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from app.policy import SEVERITIES

logger = logging.getLogger(__name__)


class EngineError(Exception):
    """Invalid engine config, a disabled/unknown engine, or a remote failure.

    ``status`` uses HTTP-like codes: 400 invalid config, 403 disabled, 404
    unknown, 409 duplicate and 502 remote failure.
    """

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = int(status)


ENGINES_ENV = 'PEACLOUD_POLICY_ENGINES'
KINDS = ('opa', 'cedar', 'custodian')
MAX_RESPONSE_BYTES = 262144
MAX_FINDINGS = 500
TIMEOUT_SECONDS = 5

_NAME_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}
_LOOPBACK_HOSTS = frozenset({'localhost', '127.0.0.1'})
_SECRET_KEY_PARTS = ('token', 'secret', 'password', 'key')
_NOTE = 'No engine is contacted by this plan.'


@dataclass
class Engine:
    """One explicitly configured external engine endpoint (never a binary)."""

    name: str
    kind: str
    endpoint: str
    enabled: bool = False
    description: str = ''
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Return a detached record without credentials or query parameters."""

        safe = _safe_url(self.endpoint)
        return {
            'name': self.name,
            'kind': self.kind,
            'endpoint': safe,
            'safe_endpoint': safe,
            'valid': _valid_url(self.endpoint),
            'enabled': self.enabled,
            'description': self.description,
            'created_at': self.created_at,
        }


def _text(value: Any) -> str:
    return '' if value is None else str(value)


def _canonical(value: Any) -> str:
    """Return a stable, compact JSON representation of ``value``."""

    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)
    except (TypeError, ValueError) as exc:
        raise EngineError(f'engine value must be JSON-serializable: {exc}') from exc


def _is_secret_key(key: Any) -> bool:
    """Detect credential-like keys, including names such as ``api_key``."""

    lowered = str(key).lower()
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def _sanitize(value: Any) -> Any:
    """Return a detached copy with credential-like keys removed everywhere."""

    if isinstance(value, Mapping):
        return {
            str(key): _sanitize(item)
            for key, item in value.items()
            if not _is_secret_key(key)
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_sanitize(item) for item in value), key=_canonical)
    return value


def _valid_url(value: Any) -> bool:
    """Allow any https host, and http only for loopback; never userinfo."""

    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parts = urlsplit(value.strip())
        host = (parts.hostname or '').lower()
        userinfo = parts.username is not None or parts.password is not None
    except ValueError:
        return False
    if userinfo or not host:
        return False
    if parts.scheme == 'https':
        return True
    if parts.scheme == 'http':
        return host in _LOOPBACK_HOSTS
    return False


def _safe_url(value: Any) -> str:
    """Return a URL without query/fragment or userinfo for reporting."""

    try:
        parts = urlsplit(str(value))
        host = parts.netloc.rsplit('@', 1)[-1]
        return f'{parts.scheme}://{host}{parts.path}'
    except ValueError:
        return '<invalid-url>'


def _validate_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise EngineError('engine name must be a non-empty string', 400)
    clean = name.strip()
    if len(clean) > 64 or not _NAME_RE.match(clean):
        raise EngineError(f'invalid engine name: {name!r}', 400)
    return clean


def _validate_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise EngineError(f'unsupported engine kind: {kind!r}', 400)
    return kind


def _validate_endpoint(endpoint: Any) -> str:
    if not _valid_url(endpoint):
        raise EngineError(f'invalid engine endpoint: {_safe_url(endpoint)}', 400)
    return endpoint.strip()


def _require_tenant(tenant: Any) -> str:
    if not isinstance(tenant, str) or not tenant.strip():
        raise EngineError('tenant must be a non-empty string', 400)
    return tenant.strip()


def _float_or(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if math.isfinite(parsed) else default


def _engine_key(name: Any) -> str:
    return str(name or '').strip()


# The registry is global and process-local; evaluation remains tenant-scoped.
_ENGINES: dict[str, Engine] = {}
_LOCK = threading.RLock()
_LOADED = False
_LOAD_ERRORS: list[str] = []

# Tests and plugins may replace an adapter for one kind. ``reset()`` clears it.
ADAPTERS: dict[str, Callable] = {}

# ``_post`` takes exactly three arguments so tests can inject a fake transport;
# the engine name is exposed to it through this per-request header state.
_REQUEST_HEADERS: dict[str, str] = {}
_POST_LOCK = threading.Lock()


def _coerce_env_engine(raw: Any) -> Engine:
    if not isinstance(raw, Mapping):
        raise EngineError('engine entry must be a dict', 400)
    name = _validate_name(raw.get('name'))
    kind = _validate_kind(raw.get('kind'))
    endpoint = _validate_endpoint(raw.get('endpoint'))
    enabled = raw.get('enabled', False)
    if not isinstance(enabled, bool):
        raise EngineError("engine 'enabled' must be a bool (explicit true to activate)", 400)
    description = raw.get('description', '')
    if not isinstance(description, str):
        raise EngineError("engine 'description' must be a string", 400)
    return Engine(
        name=name,
        kind=kind,
        endpoint=endpoint,
        enabled=enabled,
        description=description.strip(),
        created_at=_float_or(raw.get('created_at'), time.time()),
    )


def _ensure_loaded() -> None:
    """Parse the opt-in env config once, recording bad entries without raising."""

    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        _LOADED = True
        raw = os.getenv(ENGINES_ENV)
        if raw is None or not str(raw).strip():
            return
        try:
            entries = json.loads(raw)
        except (TypeError, ValueError) as exc:
            _LOAD_ERRORS.append(f'{ENGINES_ENV} must be a JSON list: {exc}')
            return
        if not isinstance(entries, list):
            _LOAD_ERRORS.append(f'{ENGINES_ENV} must be a JSON list')
            return
        for index, entry in enumerate(entries):
            try:
                engine = _coerce_env_engine(entry)
            except EngineError as exc:
                _LOAD_ERRORS.append(f'engines[{index}]: {exc} (status {exc.status})')
                continue
            if engine.name in _ENGINES:
                _LOAD_ERRORS.append(f'engines[{index}]: duplicate engine {engine.name!r}')
                continue
            _ENGINES[engine.name] = engine


def load_errors() -> list[str]:
    """Return load-time problems; bad config never raises during import."""

    _ensure_loaded()
    with _LOCK:
        return list(_LOAD_ERRORS)


def register_engine(
    name: str,
    kind: str,
    endpoint: str,
    enabled: bool = False,
    description: str = '',
) -> dict:
    """Register one external engine and return a detached catalog record."""

    _ensure_loaded()
    name = _validate_name(name)
    kind = _validate_kind(kind)
    endpoint = _validate_endpoint(endpoint)
    description = _text(description).strip()
    with _LOCK:
        if name in _ENGINES:
            raise EngineError(f"engine '{name}' is already registered", 409)
        engine = Engine(
            name=name,
            kind=kind,
            endpoint=endpoint,
            enabled=bool(enabled),
            description=description,
            created_at=time.time(),
        )
        _ENGINES[name] = engine
        return engine.to_dict()


def list_engines() -> list[dict]:
    """Return sorted, detached records for every registered engine."""

    _ensure_loaded()
    with _LOCK:
        found = [copy.deepcopy(engine) for engine in _ENGINES.values()]
    found.sort(key=lambda engine: engine.name)
    return [engine.to_dict() for engine in found]


def get_engine(name: str) -> Optional[Engine]:
    """Return an independent copy of one engine, or ``None`` when unknown."""

    _ensure_loaded()
    with _LOCK:
        found = _ENGINES.get(_engine_key(name))
    return copy.deepcopy(found) if found is not None else None


def delete_engine(name: str) -> bool:
    """Remove one engine; return whether it existed."""

    _ensure_loaded()
    with _LOCK:
        return _ENGINES.pop(_engine_key(name), None) is not None


def set_enabled(name: str, enabled: bool) -> dict:
    """Enable or disable one engine; raise 404 when it is unknown."""

    _ensure_loaded()
    with _LOCK:
        engine = _ENGINES.get(_engine_key(name))
        if engine is None:
            raise EngineError(f'unknown engine: {name}', 404)
        engine.enabled = bool(enabled)
        return copy.deepcopy(engine).to_dict()


def register_adapter(kind: str, func: Callable) -> None:
    """Override the transport for one engine kind (used by tests/plugins)."""

    kind = _validate_kind(kind)
    if not callable(func):
        raise EngineError('adapter must be callable', 400)
    ADAPTERS[kind] = func


def _post(url: str, body_bytes: bytes, timeout: int) -> bytes:
    """POST canonical JSON to one endpoint using only the standard library."""

    request = urllib.request.Request(
        url,
        data=body_bytes,
        headers={'Content-Type': 'application/json', **_REQUEST_HEADERS},
        method='POST',
    )
    response = urllib.request.urlopen(request, timeout=timeout)
    close = getattr(response, 'close', None)
    try:
        return response.read(MAX_RESPONSE_BYTES + 1)
    finally:
        if callable(close):
            close()


def _http_adapter(engine: Engine, tenant: str, resources: list[dict]) -> dict:
    """Call an external HTTP service and return findings or a structured error."""

    try:
        body = _canonical({
            'tenant': tenant,
            'resources': _sanitize(resources),
            'kind': engine.kind,
        }).encode('utf-8')
    except Exception as exc:
        return {'error': f'{type(exc).__name__}: {exc}'}

    with _POST_LOCK:
        _REQUEST_HEADERS.clear()
        _REQUEST_HEADERS['X-PeaCloud-Engine'] = engine.name
        try:
            payload = _post(engine.endpoint, body, TIMEOUT_SECONDS)
        except Exception as exc:
            return {'error': f'{type(exc).__name__}: {exc}'}

    if not isinstance(payload, (bytes, bytearray, str)):
        return {'error': 'engine response must be bytes'}
    if len(payload) > MAX_RESPONSE_BYTES:
        return {'error': f'engine response exceeds {MAX_RESPONSE_BYTES} bytes'}
    try:
        decoded = json.loads(payload)
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        return {'error': f'invalid engine response JSON: {exc}'}
    raw = decoded.get('findings', []) if isinstance(decoded, Mapping) else decoded
    if not isinstance(raw, (list, tuple)):
        return {'error': 'engine response must be a list of findings or {"findings": [...]}'}
    return {'findings': list(raw)}


def _normalise_findings(raw: Any, tenant: str, engine_name: str) -> list[dict]:
    """Return capped, sorted, read-only finding dicts; drop malformed items."""

    if isinstance(raw, Mapping):
        raw = raw.get('findings', [])
    if not isinstance(raw, (list, tuple)):
        return []

    findings: list[dict] = []
    for index, item in enumerate(raw):
        if len(findings) >= MAX_FINDINGS:
            break
        if not isinstance(item, Mapping):
            continue
        message = item.get('message')
        if not isinstance(message, str) or not message.strip():
            continue
        message = message.strip()
        severity = item.get('severity')
        if not isinstance(severity, str) or severity.strip().lower() not in SEVERITIES:
            continue
        severity = severity.strip().lower()

        digest = hashlib.sha256(
            f'{tenant}:{engine_name}:{index}:{message}'.encode('utf-8')
        ).hexdigest()[:16]
        evidence = item.get('evidence')
        evidence = _sanitize(dict(evidence)) if isinstance(evidence, Mapping) else {}
        findings.append({
            'id': f'engine:{engine_name}:{digest}',
            'tenant': tenant,
            'rule': _text(item.get('rule')).strip() or engine_name,
            'severity': severity,
            'resource_id': _text(item.get('resource_id') or ''),
            'resource_name': _text(item.get('resource_name') or ''),
            'message': message,
            'proposed_action': None,
            'evidence': evidence,
            'created_at': time.time(),
            'read_only': True,
        })

    findings.sort(key=lambda finding: (
        _SEVERITY_RANK.get(finding['severity'], len(_SEVERITY_RANK)),
        finding['rule'],
        finding['id'],
    ))
    return findings


def evaluate(tenant: str, name: str, resources=None) -> dict:
    """Explicitly evaluate one enabled external engine for one tenant.

    Findings are returned to the caller only: they are never written to a
    finding store, applied, or used to execute a proposed action.
    """

    tenant = _require_tenant(tenant)
    engine = get_engine(name)
    if engine is None:
        raise EngineError(f'unknown engine: {name}', 404)
    if not engine.enabled:
        raise EngineError(
            f"engine is disabled; enable it explicitly: '{engine.name}'", 403
        )

    if resources is None:
        from app import inventory
        resources = inventory.resource_dicts(tenant)
    if not isinstance(resources, (list, tuple)):
        raise EngineError('resources must be a list of dicts', 400)
    resources = [item for item in resources if isinstance(item, Mapping)]

    adapter = ADAPTERS.get(engine.kind, _http_adapter)
    try:
        result = adapter(engine, tenant, resources)
    except Exception as exc:
        raise EngineError(f'{type(exc).__name__}: {exc}', 502) from exc
    if not isinstance(result, Mapping):
        raise EngineError('engine adapter must return a dict', 502)
    error = result.get('error')
    if error:
        raise EngineError(str(error), 502)

    findings = _normalise_findings(result.get('findings', []), tenant, engine.name)
    return {
        'tenant': tenant,
        'engine': engine.name,
        'kind': engine.kind,
        'findings': findings,
        'count': len(findings),
        'error': '',
        'read_only': True,
        'external': True,
    }


def evaluation_plan(tenant: str) -> dict:
    """Describe registered engines without contacting any of them."""

    tenant = _require_tenant(tenant)
    _ensure_loaded()
    with _LOCK:
        entries = [copy.deepcopy(engine) for engine in _ENGINES.values()]
    entries.sort(key=lambda engine: engine.name)
    return {
        'tenant': tenant,
        'engines': [{
            'name': engine.name,
            'kind': engine.kind,
            'enabled': engine.enabled,
            'safe_endpoint': _safe_url(engine.endpoint),
            'valid': _valid_url(engine.endpoint),
        } for engine in entries],
        'load_errors': load_errors(),
        'note': _NOTE,
        'read_only': True,
    }


def reset() -> None:
    """Clear the registry, adapter overrides and load state (test helper)."""

    global _LOADED
    with _LOCK:
        _ENGINES.clear()
        ADAPTERS.clear()
        _REQUEST_HEADERS.clear()
        _LOAD_ERRORS.clear()
        _LOADED = False


__all__ = [
    'ADAPTERS',
    'ENGINES_ENV',
    'KINDS',
    'MAX_FINDINGS',
    'MAX_RESPONSE_BYTES',
    'TIMEOUT_SECONDS',
    'Engine',
    'EngineError',
    '_canonical',
    '_http_adapter',
    '_normalise_findings',
    '_post',
    '_safe_url',
    '_valid_url',
    'delete_engine',
    'evaluation_plan',
    'evaluate',
    'get_engine',
    'list_engines',
    'load_errors',
    'register_adapter',
    'register_engine',
    'reset',
    'set_enabled',
]
