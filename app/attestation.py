"""Deployment-local HMAC attestation for declarative policy bundles.

A valid token is a local administrator's assertion that the exact registered
bundle content was reviewed for this deployment.  It is *not* a signed software
release, a third-party signature, or SOC2 evidence.  Tokens are stateless and
signed with the Phase 5 approval secret (``PEACLOUD_APPROVAL_SECRET``), so a
deployment does not have to manage a second secret.

Issuing and verifying are offline and read-only: neither writes findings,
contacts a provider, nor mutates the bundle registry.  Applying an attestation
is an explicit, process-local action recorded in :data:`ATTESTED`.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Optional

from app import policy_bundles

APPROVAL_ENV = 'PEACLOUD_APPROVAL_SECRET'
REQUIRE_ENV = 'PEACLOUD_REQUIRE_ATTESTED_BUNDLES'
_TRUTHY = frozenset({'true', '1', 'yes', 'on'})
_EXPIRY_TOLERANCE_SECONDS = 0.01

# Random per-process fallback, mirroring app.mcp._secret() without importing the
# tool server (which keeps this module free of import cycles).
_FALLBACK_SECRET: bytes = secrets.token_urlsafe(32).encode('utf-8')

# Every token field is covered by the signature except the signature itself.
TOKEN_FIELDS = (
    'bundle', 'version', 'checksum', 'content_hash', 'issuer',
    'issued_at', 'expires_at', 'tier',
)

# {bundle name: verified token}. Explicit, process-local attestations only.
ATTESTED: dict[str, dict] = {}


class AttestationError(Exception):
    """Raised when an attestation cannot be issued, verified or applied."""


def _secret() -> bytes:
    """Use the configured Phase 5 approval secret, else a per-process secret."""

    configured = os.getenv(APPROVAL_ENV)
    return configured.encode('utf-8') if configured else _FALLBACK_SECRET


def _now() -> float:
    return time.time()


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def _sign(payload: dict, secret: bytes) -> str:
    message = _canonical(payload).encode('utf-8')
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _name(value: Any) -> str:
    return str(value or '').strip()


def _bundle_hash(bundle) -> str:
    """SHA-256 over the canonical content fields of a detached bundle."""

    payload = {
        'name': bundle.name,
        'version': bundle.version,
        'checksum': bundle.checksum,
        'rules': bundle.rules,
    }
    return hashlib.sha256(_canonical(payload).encode('utf-8')).hexdigest()


def _bundle(name: Any):
    key = _name(name)
    bundle = policy_bundles.get_bundle(key)
    if bundle is None:
        raise AttestationError('unknown bundle: ' + key)
    return bundle


def content_hash(name: str) -> str:
    """Return the SHA-256 hex digest of a registered bundle's content."""

    return _bundle_hash(_bundle(name))


def attest_bundle(
    name: str, issuer: str = 'local-admin', ttl_seconds: float = 3600,
) -> dict:
    """Issue a stateless HMAC token for the currently registered bundle.

    ``ttl_seconds <= 0`` issues a token with no expiry.  Nothing is stored and
    no registry trust level is changed; use :func:`apply_attestation` for that.
    """

    bundle = _bundle(name)
    if not isinstance(issuer, str) or not issuer.strip():
        raise AttestationError('issuer must be a non-empty string')
    try:
        ttl = float(ttl_seconds)
    except (TypeError, ValueError):
        raise AttestationError('ttl_seconds must be a number') from None

    issued_at = float(_now())
    expires_at: Optional[float] = issued_at + ttl if ttl > 0 else None
    payload = {
        'bundle': bundle.name,
        'version': bundle.version,
        'checksum': bundle.checksum,
        'content_hash': _bundle_hash(bundle),
        'issuer': issuer.strip(),
        'issued_at': issued_at,
        'expires_at': expires_at,
        'tier': 'attested',
    }
    token = dict(payload)
    token['signature'] = _sign(payload, _secret())
    return token


def verify_bundle_attestation(name: str, token: Any) -> dict:
    """Verify a token against current content without raising or mutating.

    Malformed, expired, mismatched and incorrectly signed tokens all return a
    ``valid=False``, ``tier='community'`` result with a short reason.
    """

    key = _name(name)
    result: dict = {
        'valid': False,
        'bundle': key,
        'tier': 'community',
        'content_hash': '',
        'reason': '',
    }

    def reject(reason: str) -> dict:
        result['reason'] = reason
        return result

    if not isinstance(token, dict):
        return reject('token must be a dict')

    bundle = policy_bundles.get_bundle(key)
    if bundle is None:
        return reject('unknown bundle: ' + key)
    observed = _bundle_hash(bundle)
    result['content_hash'] = observed

    try:
        if token.get('bundle') != bundle.name:
            return reject('token bundle mismatch')
        if token.get('version') != bundle.version:
            return reject('token version mismatch')
        checksum = token.get('checksum')
        if not isinstance(checksum, str) or not hmac.compare_digest(
            checksum.lower(), bundle.checksum.lower()
        ):
            return reject('token checksum mismatch')
        claimed_hash = token.get('content_hash')
        if not isinstance(claimed_hash, str) or not hmac.compare_digest(
            claimed_hash.lower(), observed
        ):
            return reject('token content mismatch')
        if token.get('tier') != 'attested':
            return reject('token tier mismatch')

        expires_at = token.get('expires_at')
        if expires_at is not None:
            try:
                expiry = float(expires_at)
            except (TypeError, ValueError):
                return reject('invalid token expiry')
            if _now() >= expiry + _EXPIRY_TOLERANCE_SECONDS:
                return reject('token expired')

        signature = token.get('signature')
        if not isinstance(signature, str) or not signature:
            return reject('invalid token signature')
        payload = {field: token.get(field) for field in TOKEN_FIELDS}
        if not hmac.compare_digest(signature, _sign(payload, _secret())):
            return reject('invalid token signature')
    except Exception as exc:  # malformed tokens must never propagate
        return reject('malformed token: ' + type(exc).__name__)

    result['valid'] = True
    result['tier'] = 'attested'
    return result


def apply_attestation(name: str, token: Any) -> bool:
    """Record a verified token and upgrade the registered bundle's trust."""

    result = verify_bundle_attestation(name, token)
    if not result['valid']:
        raise AttestationError(result['reason'] or 'attestation verification failed')

    key = _name(name)
    with policy_bundles._registry_lock:
        bundle = policy_bundles.bundles.get(key)
        if bundle is None:  # defensive: verified a moment ago
            raise AttestationError('unknown bundle: ' + key)
        ATTESTED[key] = copy.deepcopy(token)
        bundle.trust = 'attested'
    return True


def attested_bundles() -> list[str]:
    """Return sorted names with an applied, process-local attestation."""

    return sorted(ATTESTED)


def _require_enabled() -> bool:
    return (os.getenv(REQUIRE_ENV) or '').strip().lower() in _TRUTHY


def require_attested(name: str) -> None:
    """Gate a bundle when ``PEACLOUD_REQUIRE_ATTESTED_BUNDLES`` is truthy."""

    if not _require_enabled():
        return
    key = _name(name)
    if key not in ATTESTED:
        raise AttestationError('attested policy bundle required: ' + str(name))


def reset() -> None:
    """Test helper: clear attestations and mark all registered bundles community."""

    ATTESTED.clear()
    with policy_bundles._registry_lock:
        for bundle in policy_bundles.bundles.values():
            bundle.trust = 'community'


__all__ = [
    'APPROVAL_ENV',
    'ATTESTED',
    'REQUIRE_ENV',
    'AttestationError',
    'apply_attestation',
    'attest_bundle',
    'attested_bundles',
    'content_hash',
    'require_attested',
    'reset',
    'verify_bundle_attestation',
]
