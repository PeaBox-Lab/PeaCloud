"""Severity-filtered, deduplicated alert delivery to opt-in sinks.

Alerts are advisory records only: this module never calls a cloud provider and
never modifies a cloud account. Delivery is limited to the process log, an
explicitly configured local JSONL file and explicitly configured webhook URLs.

Webhook payloads are signed with the same secret used for MCP approval tokens
(``PEACLOUD_APPROVAL_SECRET``); this module introduces no new secret. Network
access happens only when a webhook URL is explicitly configured and validated.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.request
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from app.mcp import APPROVAL_ENV
from app.policy import SEVERITIES

logger = logging.getLogger(__name__)


class AlertError(Exception):
    """Invalid alert input or alert configuration."""


ALERT_FILE_ENV = 'PEACLOUD_ALERT_FILE'
WEBHOOKS_ENV = 'PEACLOUD_ALERT_WEBHOOKS'
SUPPRESSION_ENV = 'PEACLOUD_ALERT_SUPPRESSION_SECONDS'
DEFAULT_SUPPRESSION_SECONDS = 300
MAX_RECENT_ALERTS = 500
SINKS = ('log', 'file', 'webhook')

_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}
_SECRET_KEY_PARTS = ('token', 'secret', 'password', 'key')
_WEBHOOK_TIMEOUT_SECONDS = 5
_LOOPBACK_HOSTS = frozenset({'localhost', '127.0.0.1'})
# Process-local fallback when no approval secret is configured, matching the
# approach used by app.mcp for approval tokens.
_FALLBACK_SECRET = secrets.token_urlsafe(32).encode('utf-8')

_LOCK = threading.Lock()
_recent_alerts: list[dict] = []
_dedupe_cache: dict[str, float] = {}


def _canonical(value: Any) -> str:
    """Return a stable, compact JSON representation of ``value``."""

    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)
    except (TypeError, ValueError) as exc:
        raise AlertError(f'alert value must be JSON-serializable: {exc}') from exc


def _rank(severity: str) -> int:
    """Rank a severity (critical is most severe); unknown values rank last."""

    return _SEVERITY_RANK.get(severity, len(SEVERITIES))


def _is_secret_key(key: Any) -> bool:
    """Detect credential-like keys, including names such as ``api_key``."""

    lowered = str(key).lower()
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def _sanitize(value: Any) -> Any:
    """Return a detached copy with credential-like keys removed everywhere."""

    if isinstance(value, dict):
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


def _validate(event: Any, tenant: Any, threshold: Any) -> None:
    if not isinstance(tenant, str) or not tenant.strip():
        raise AlertError('tenant must be a non-empty string')
    if not isinstance(event, dict):
        raise AlertError('event must be a dict')
    if event.get('severity') not in SEVERITIES:
        raise AlertError(f"invalid alert severity: {event.get('severity')!r}")
    title = event.get('title')
    if not isinstance(title, str) or not title.strip():
        raise AlertError('alert title must be a non-empty string')
    if threshold not in SEVERITIES:
        raise AlertError(f'invalid alert threshold: {threshold!r}')


def _coerce_sinks(sinks: Any) -> list[str]:
    if sinks is None:
        names: Iterable[Any] = ('log',)
    elif isinstance(sinks, str):
        names = (sinks,)
    else:
        try:
            names = list(sinks)
        except TypeError:
            raise AlertError('sinks must be an iterable of sink names') from None
    for name in names:
        if name not in SINKS:
            raise AlertError(f'unknown alert sink: {name!r}')
    # Preserve caller order while avoiding duplicate delivery to one sink.
    return list(dict.fromkeys(names))


def _suppression_seconds() -> float:
    raw = os.getenv(SUPPRESSION_ENV)
    if raw is None or not str(raw).strip():
        return float(DEFAULT_SUPPRESSION_SECONDS)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise AlertError(f'{SUPPRESSION_ENV} must be a non-negative number') from None
    if value < 0:
        raise AlertError(f'{SUPPRESSION_ENV} must be a non-negative number')
    return value


def _dedupe_key(event: dict, tenant: str) -> str:
    payload = {
        'tenant': tenant,
        'severity': event.get('severity'),
        'title': event.get('title'),
        'kind': event.get('kind'),
        'summary': event.get('summary'),
    }
    return hashlib.sha256(_canonical(payload).encode('utf-8')).hexdigest()


def _now() -> float:
    return time.time()


def _secret() -> bytes:
    """Use a configured approval secret, else a random per-process secret."""

    configured = os.getenv(APPROVAL_ENV)
    return configured.encode('utf-8') if configured else _FALLBACK_SECRET


def _valid_webhook_url(url: Any) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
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


def _safe_url(url: Any) -> str:
    """Return a URL without query/fragment for failure details."""

    try:
        parts = urlsplit(str(url))
        return f'{parts.scheme}://{parts.netloc}{parts.path}'
    except ValueError:
        return '<invalid-url>'


def _configured_webhooks() -> list[Any]:
    raw = os.getenv(WEBHOOKS_ENV)
    if raw is None or not str(raw).strip():
        return []
    try:
        urls = json.loads(raw)
    except (TypeError, ValueError):
        raise AlertError(f'{WEBHOOKS_ENV} must be a JSON list of URLs') from None
    if not isinstance(urls, list):
        raise AlertError(f'{WEBHOOKS_ENV} must be a JSON list of URLs')
    return urls


# ---------------------------------------------------------------------------
# Sinks (each returns ``(ok, detail)`` and never propagates delivery failures)
# ---------------------------------------------------------------------------

def _deliver_log(event: dict, record: dict) -> tuple[bool, str]:
    logger.warning(
        'PeaCloud alert [%s] %s: %s',
        event['severity'], record['tenant'], event['title'],
    )
    logger.warning('PeaCloud alert summary: %s', _canonical(event.get('summary')))
    return True, 'logged warning'


def _deliver_file(record: dict) -> tuple[bool, str]:
    path = os.getenv(ALERT_FILE_ENV)
    if not path:
        return False, f'{ALERT_FILE_ENV} is not configured'
    try:
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(_canonical(record) + '\n')
            handle.flush()
        return True, f'appended to {path}'
    except OSError as exc:
        return False, f'{type(exc).__name__}: {exc}'


def _post(url: str, body: str, signature: str) -> None:
    """POST a signed JSON body to one webhook using only the standard library."""

    request = urllib.request.Request(
        url,
        data=body.encode('utf-8'),
        headers={
            'Content-Type': 'application/json',
            'X-PeaCloud-Signature': signature,
        },
        method='POST',
    )
    response = urllib.request.urlopen(request, timeout=_WEBHOOK_TIMEOUT_SECONDS)
    close = getattr(response, 'close', None)
    if callable(close):
        close()


def _deliver_webhook(event: dict, tenant: str) -> tuple[bool, str]:
    try:
        urls = _configured_webhooks()
    except AlertError as exc:
        return False, str(exc)
    if not urls:
        return False, f'{WEBHOOKS_ENV} is not configured'

    payload = dict(event)
    payload['tenant'] = tenant
    body = _canonical(payload)
    signature = hmac.new(
        _secret(), body.encode('utf-8'), hashlib.sha256
    ).hexdigest()

    delivered = 0
    problems: list[str] = []
    for index, url in enumerate(urls):
        if not _valid_webhook_url(url):
            problems.append(f'url[{index}]: rejected')
            continue
        try:
            _post(url, body, signature)
        except Exception as exc:
            problems.append(
                f'{_safe_url(url)}: {type(exc).__name__}: {exc}'
            )
        else:
            delivered += 1
    detail = f'{delivered}/{len(urls)} webhook(s) delivered'
    if problems:
        detail += '; ' + '; '.join(problems)
    return delivered > 0, detail


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def dispatch_alert(
    event: dict,
    tenant: str,
    sinks=None,
    threshold: str = 'medium',
) -> dict:
    """Deduplicate ``event`` and deliver it to the requested sinks.

    Sink failures are reported in ``results`` and never raised. Events below
    ``threshold`` are dropped; events repeated inside the suppression window
    are reported as suppressed without a second delivery.
    """

    _validate(event, tenant, threshold)
    names = _coerce_sinks(sinks)
    window = _suppression_seconds()
    clean = _sanitize(event)

    if _rank(clean['severity']) > _rank(threshold):
        return {
            'tenant': tenant,
            'suppressed': False,
            'delivered': [],
            'results': [],
            'dedupe_key': None,
        }

    key = _dedupe_key(clean, tenant)
    now = _now()
    with _LOCK:
        previous = _dedupe_cache.get(key)
        if (
            previous is not None
            and window > 0
            and 0 <= now - previous < window
        ):
            return {
                'tenant': tenant,
                'suppressed': True,
                'delivered': [],
                'results': [],
                'dedupe_key': key,
            }
        _dedupe_cache[key] = now

    record = dict(clean)
    record['tenant'] = tenant
    record['dedupe_key'] = key
    record['created_at'] = now

    results: list[dict] = []
    delivered: list[str] = []
    for name in names:
        try:
            if name == 'log':
                ok, detail = _deliver_log(clean, record)
            elif name == 'file':
                ok, detail = _deliver_file(record)
            else:
                ok, detail = _deliver_webhook(clean, tenant)
        except Exception as exc:
            ok, detail = False, f'{type(exc).__name__}: {exc}'
        results.append({'sink': name, 'ok': bool(ok), 'detail': str(detail)})
        if ok:
            delivered.append(name)

    with _LOCK:
        _recent_alerts.append(record)
        while len(_recent_alerts) > MAX_RECENT_ALERTS:
            _recent_alerts.pop(0)

    return {
        'tenant': tenant,
        'suppressed': False,
        'delivered': delivered,
        'results': results,
        'dedupe_key': key,
    }


def recent_alerts(tenant: Optional[str] = None) -> list[dict]:
    """Return detached alert records, newest first, optionally for one tenant."""

    with _LOCK:
        records = [copy.deepcopy(item) for item in reversed(_recent_alerts)]
    if tenant is None:
        return records
    return [item for item in records if item.get('tenant') == tenant]


def reset() -> None:
    """Clear the recent-alert buffer and dedupe cache (test helper)."""

    with _LOCK:
        _recent_alerts.clear()
        _dedupe_cache.clear()


__all__ = [
    'ALERT_FILE_ENV',
    'APPROVAL_ENV',
    'DEFAULT_SUPPRESSION_SECONDS',
    'MAX_RECENT_ALERTS',
    'SINKS',
    'SUPPRESSION_ENV',
    'WEBHOOKS_ENV',
    'AlertError',
    '_canonical',
    '_post',
    '_rank',
    'dispatch_alert',
    'recent_alerts',
    'reset',
]
