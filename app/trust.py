"""Public-key (Ed25519) signatures for declarative policy bundles.

This module signs and verifies bundle signatures only: a deployment-local
statement that an exact registered bundle was reviewed by a holder of a
published public key.  It is NOT a signed software release.  No CA or
certification is involved: this is NOT a public CA and NOT a certificate, nor
SOC2 or production-readiness evidence.  Verification
uses deployment-local/public-key material only; the module performs NO network
calls and NEVER stores a private key.  ``cryptography`` is an optional
dependency (see ``requirements-trust.txt``) imported lazily, so core PeaCloud
works without it.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlparse

from app import attestation

FORMAT = 'peacloud-bundle-signature-v1'
TIERS = ('community', 'attested', 'signed')
KEY_STATUSES = ('active', 'revoked')
KEYS_ENV = 'PEACLOUD_TRUST_KEYS'
AUTHORITY_ENV = 'PEACLOUD_TRUST_AUTHORITY_URL'
TIER_ENV = 'PEACLOUD_REQUIRE_BUNDLE_TIER'
TIER_RANK = {'community': 0, 'attested': 1, 'signed': 2}

_KID_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_CHECKSUM_RE = re.compile(r'^[0-9a-fA-F]{64}$')
_SOURCES = ('local', 'authority')
_TOKEN_FIELDS = ('format', 'bundle', 'content_hash', 'kid', 'signature', 'signed_at')

# {kid: TrustKey} published public keys.  No private key is ever stored here.
_keys: dict[str, TrustKey] = {}
# {bundle name: {'token': detached token, 'kid': ..., 'content_hash': ...}}.
SIGNED: dict[str, dict] = {}
_errors: list[str] = []
_loaded = False
_registry_lock = threading.RLock()


class TrustError(Exception):
    """Raised when a trust key, signature or tier request cannot be met."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = int(status)


def _crypto():
    """Import Ed25519 primitives lazily; 503 when the optional dependency is absent."""

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:
        raise TrustError(
            'cryptography is required for bundle signatures; install '
            'requirements-trust.txt', 503,
        ) from exc
    return ed25519, serialization


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def _name(value: Any) -> str:
    return str(value or '').strip()


def _kid(value: Any) -> str:
    kid = _name(value)
    if not kid or len(kid) > 64 or not _KID_RE.match(kid):
        raise TrustError(
            "key id must be 1-64 characters of [A-Za-z0-9._-]"
        )
    return kid


def _pem(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TrustError('public_key_pem must be a non-empty PEM string')
    return value  # retained verbatim; checksums bind the exact supplied text


def _status(value: Any) -> str:
    status = _name(value).lower()
    if status not in KEY_STATUSES:
        raise TrustError('invalid key status: ' + str(value))
    return status


def _source(value: Any) -> str:
    source = _name(value).lower()
    if source not in _SOURCES:
        raise TrustError('invalid key source: ' + str(value))
    return source


def _checksum(kid: str, pem: str) -> str:
    """SHA-256 over the canonical ``{kid, public_key_pem}`` payload."""

    return hashlib.sha256(
        _canonical({'kid': kid, 'public_key_pem': pem}).encode('utf-8')
    ).hexdigest()


def _pinned_checksum(value: Any) -> str:
    if not isinstance(value, str) or not _CHECKSUM_RE.match(value.strip()):
        raise TrustError('checksum must be 64 hexadecimal characters')
    return value.strip().lower()


def _authority_configured() -> bool:
    return bool(_name(os.getenv(AUTHORITY_ENV)))


def _public_key(pem: str):
    ed25519, serialization = _crypto()
    try:
        from cryptography.exceptions import UnsupportedAlgorithm

        key = serialization.load_pem_public_key(pem.encode('utf-8'))
    except TrustError:
        raise
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise TrustError('invalid Ed25519 public key PEM') from exc
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise TrustError('public key must be Ed25519')
    return key


def _private_key(pem: Any):
    if not isinstance(pem, str) or not pem.strip():
        raise TrustError('private_key_pem must be a non-empty PEM string')
    ed25519, serialization = _crypto()
    try:
        from cryptography.exceptions import UnsupportedAlgorithm

        key = serialization.load_pem_private_key(pem.encode('utf-8'), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise TrustError('invalid Ed25519 private key PEM') from exc
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise TrustError('private key must be Ed25519')
    return key


def _public_pem(key) -> str:
    _, serialization = _crypto()
    if hasattr(key, 'public_key'):  # private keys expose the public half here
        key = key.public_key()
    return key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode('ascii')


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _unb64url(value: str) -> bytes:
    padded = value + '=' * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode('ascii'))


def _payload(name: str, kid: str, content_hash: str) -> dict:
    return {
        'format': FORMAT,
        'bundle': name,
        'content_hash': content_hash,
        'kid': kid,
    }


@dataclass
class TrustKey:
    """A published public key; the private half is never held by PeaCloud."""

    kid: str
    public_key_pem: str
    status: str = 'active'
    source: str = 'local'
    checksum: str = ''
    created_at: float = field(default_factory=time.time)

    def fingerprint(self) -> str:
        """Short SHA-256 of the canonical public key PEM, for safe display."""

        canonical_pem = _canonical(self.public_key_pem.strip())
        return hashlib.sha256(canonical_pem.encode('utf-8')).hexdigest()[:16]

    def to_dict(self) -> dict:
        """Return a detached listing entry; never include key material."""

        return {
            'kid': self.kid,
            'status': self.status,
            'source': self.source,
            'checksum': self.checksum,
            'created_at': self.created_at,
            'fingerprint': self.fingerprint(),
        }


def _load_entry(index: int, entry: Any) -> None:
    prefix = f'{KEYS_ENV}[{index}]'
    if not isinstance(entry, dict):
        _errors.append(prefix + ' must be an object')
        return
    try:
        kid = _kid(entry.get('kid'))
        pem = _pem(entry.get('public_key_pem'))
        status = _status(entry.get('status', 'active'))
        source = _source(entry.get('source', 'local'))
    except TrustError as exc:
        _errors.append(f'{prefix}: {exc}')
        return
    if kid in _keys:
        _errors.append(f'{prefix}: duplicate kid {kid}')
        return
    try:
        _public_key(pem)
    except TrustError as exc:
        if exc.status == 503:
            # Optional dependency absent: defer crypto validation to use time.
            pass
        else:
            _errors.append(f'{prefix}: {exc}')
            return
    computed = _checksum(kid, pem)
    supplied = entry.get('checksum')
    if supplied is None:
        checksum = computed
    else:
        try:
            checksum = _pinned_checksum(supplied)
        except TrustError as exc:
            _errors.append(f'{prefix}: {exc}')
            return
        if _authority_configured() and not hmac.compare_digest(checksum, computed):
            _errors.append(f'{prefix}: checksum mismatch for kid {kid}')
            return
    _keys[kid] = TrustKey(
        kid=kid,
        public_key_pem=pem,
        status=status,
        source=source,
        checksum=checksum,
        created_at=time.time(),
    )


def _ensure_loaded() -> None:
    """Parse ``PEACLOUD_TRUST_KEYS`` once, tolerating malformed entries."""

    global _loaded
    if _loaded:
        return
    with _registry_lock:
        if _loaded:
            return
        _loaded = True
        raw = os.getenv(KEYS_ENV)
        if not raw or not raw.strip():
            return
        try:
            entries = json.loads(raw)
        except (TypeError, ValueError) as exc:
            _errors.append(f'{KEYS_ENV} is not valid JSON: {type(exc).__name__}')
            return
        if not isinstance(entries, list):
            _errors.append(f'{KEYS_ENV} must be a JSON list')
            return
        for index, entry in enumerate(entries):
            _load_entry(index, entry)


def load_errors() -> list[str]:
    """Return a detached copy of non-fatal environment load errors."""

    with _registry_lock:
        _ensure_loaded()
        return list(_errors)


def reset() -> None:
    """Clear keys, applied signatures, load flag and load errors."""

    global _loaded
    with _registry_lock:
        _keys.clear()
        SIGNED.clear()
        _errors.clear()
        _loaded = False


def generate_keypair(kid: str) -> dict:
    """Generate an Ed25519 keypair and return it to the CALLER ONLY.

    PeaCloud never persists the returned private key.  The caller must protect
    it, distribute only ``public_key_pem``, and decide where the private half
    lives; calling :func:`register_key` stores only the public half.
    """

    key_id = _kid(kid)
    ed25519, serialization = _crypto()
    private = ed25519.Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode('ascii')
    return {
        'kid': key_id,
        'private_key_pem': private_pem,
        'public_key_pem': _public_pem(private),
    }


def register_key(
    kid: str,
    public_key_pem: str,
    status: str = 'active',
    source: str = 'local',
    checksum: str = None,
) -> dict:
    """Publish a validated Ed25519 public key and return a safe listing dict."""

    _ensure_loaded()
    key_id = _kid(kid)
    pem = _pem(public_key_pem)
    parsed_status = _status(status)
    parsed_source = _source(source)
    _public_key(pem)  # raises 503 if crypto is unavailable, 400 for a bad PEM
    computed = _checksum(key_id, pem)
    if checksum is None:
        pinned = computed
    else:
        pinned = _pinned_checksum(checksum)
        if _authority_configured() and not hmac.compare_digest(pinned, computed):
            raise TrustError(f'checksum mismatch for kid {key_id}')
    with _registry_lock:
        if key_id in _keys:
            raise TrustError(f'key already registered: {key_id}', 409)
        key = TrustKey(
            kid=key_id,
            public_key_pem=pem,
            status=parsed_status,
            source=parsed_source,
            checksum=pinned,
            created_at=time.time(),
        )
        _keys[key_id] = key
        return key.to_dict()


def list_keys() -> list[dict]:
    """Return sorted key listings without any public key material."""

    _ensure_loaded()
    with _registry_lock:
        return [_keys[key_id].to_dict() for key_id in sorted(_keys)]


def get_key(kid: str) -> Optional[TrustKey]:
    """Return a detached published key, or ``None`` for an unknown kid."""

    _ensure_loaded()
    with _registry_lock:
        found = _keys.get(_name(kid))
    return copy.deepcopy(found) if found is not None else None


def revoke_key(kid: str) -> dict:
    """Revoke a key; rotation means registering a new key and revoking the old."""

    _ensure_loaded()
    key_id = _name(kid)
    with _registry_lock:
        found = _keys.get(key_id)
        if found is None:
            raise TrustError(f'unknown key: {key_id}', 404)
        if found.status == 'revoked':
            raise TrustError(f'key already revoked: {key_id}', 403)
        found.status = 'revoked'
        return found.to_dict()


def sign_bundle(name: str, kid: str, private_key_pem: str) -> dict:
    """Sign the exact registered bundle content with a caller-held private key.

    The private key is used for this call only; it is never stored or returned.
    """

    _ensure_loaded()
    key_name = _name(name)
    if not key_name:
        raise TrustError('bundle name must be a non-empty string')
    private = _private_key(private_key_pem)
    derived_pem = _public_pem(private)
    key_id = _kid(kid)
    found = get_key(key_id)
    if found is None:
        raise TrustError(f'unknown key: {key_id}', 404)
    if found.status != 'active':
        raise TrustError(f'key is revoked: {key_id}')
    if not hmac.compare_digest(derived_pem.strip(), found.public_key_pem.strip()):
        raise TrustError(f'private key does not match registered key: {key_id}')
    try:
        digest = attestation.content_hash(key_name)
    except attestation.AttestationError as exc:
        raise TrustError(str(exc), 404) from exc
    payload = _payload(key_name, key_id, digest)
    signature = private.sign(_canonical(payload).encode('utf-8'))
    return {
        'format': FORMAT,
        'bundle': key_name,
        'content_hash': digest,
        'kid': key_id,
        'signature': _b64url(signature),
        'signed_at': time.time(),
    }


def verify_bundle_signature(name: str, token: Any, content_hash: str = None) -> dict:
    """Verify a detached signature without raising or mutating any state.

    ``checks['revoked']`` is True when the revocation check passed (i.e. the
    key is not revoked); all checks are True on a valid signature.
    """

    key_name = _name(name)
    checks = {
        'format': False,
        'key': False,
        'signature': False,
        'revoked': False,
        'content_hash': False,
    }
    result: dict = {
        'valid': False,
        'tier': 'community',
        'checks': checks,
        'reason': '',
        'kid': '',
    }

    def reject(reason: str) -> dict:
        result['reason'] = reason
        return result

    try:
        if not isinstance(token, dict):
            return reject('token must be a dict')
        if token.get('format') != FORMAT:
            return reject('invalid signature format')
        checks['format'] = True
        for field_name in _TOKEN_FIELDS:
            if field_name not in token:
                return reject('missing token field: ' + field_name)
        claimed_bundle = token.get('bundle')
        if not isinstance(claimed_bundle, str) or _name(claimed_bundle) != key_name:
            return reject('token bundle mismatch')
        claimed_kid = token.get('kid')
        if not isinstance(claimed_kid, str) or not claimed_kid.strip():
            return reject('invalid token kid')
        kid = claimed_kid.strip()
        result['kid'] = kid
        claimed_signature = token.get('signature')
        if not isinstance(claimed_signature, str) or not claimed_signature:
            return reject('invalid token signature')
        claimed_hash = token.get('content_hash')
        if not isinstance(claimed_hash, str) or not _CHECKSUM_RE.match(claimed_hash.strip()):
            return reject('invalid token content hash')
        signed_at = token.get('signed_at')
        if isinstance(signed_at, bool) or not isinstance(signed_at, (int, float)):
            return reject('invalid token signed_at')

        found = get_key(kid)
        if found is None:
            return reject('unknown key: ' + kid)
        checks['key'] = True
        if found.status == 'revoked':
            return reject('key revoked: ' + kid)
        checks['revoked'] = True

        if content_hash is None:
            try:
                expected_hash = attestation.content_hash(key_name)
            except attestation.AttestationError as exc:
                return reject(str(exc))
        elif not isinstance(content_hash, str) or not _CHECKSUM_RE.match(content_hash.strip()):
            return reject('invalid expected content hash')
        else:
            expected_hash = content_hash.strip().lower()
        if not hmac.compare_digest(claimed_hash.strip().lower(), expected_hash):
            return reject('content hash mismatch')
        checks['content_hash'] = True

        raw_signature = _unb64url(claimed_signature)
        if not hmac.compare_digest(claimed_signature, _b64url(raw_signature)):
            return reject('non-canonical token signature')
        try:
            public = _public_key(found.public_key_pem)
            public.verify(raw_signature, _canonical(_payload(
                key_name, kid, claimed_hash.strip().lower(),
            )).encode('utf-8'))
        except TrustError as exc:
            return reject(str(exc))
        except Exception:
            return reject('invalid token signature')
        checks['signature'] = True
    except Exception as exc:  # malformed tokens must never propagate
        return reject('malformed token: ' + type(exc).__name__)

    result['valid'] = True
    result['tier'] = 'signed'
    return result


def apply_signature(name: str, token: Any) -> dict:
    """Record a verified signature, raising 400 without state change if invalid."""

    verified = verify_bundle_signature(name, token)
    if not verified['valid']:
        raise TrustError(verified['reason'] or 'signature verification failed')
    key_name = _name(name)
    with _registry_lock:
        SIGNED[key_name] = {
            'token': copy.deepcopy(token),
            'kid': verified['kid'],
            'content_hash': token['content_hash'].strip().lower(),
        }
    return {
        'bundle': key_name,
        'applied': True,
        'tier': 'signed',
        'kid': verified['kid'],
    }


def signed_bundles() -> list[str]:
    """Return sorted names with an applied signature."""

    with _registry_lock:
        return sorted(SIGNED)


def effective_tier(name: str, attested: bool = False) -> dict:
    """Return the effective trust tier for a bundle, read-only.

    An applied signature counts only while its token still verifies against
    the currently registered content and its key remains active.
    """

    key_name = _name(name)
    result: dict = {
        'bundle': key_name,
        'tier': 'attested' if attested else 'community',
        'signed': False,
        'attested': bool(attested),
        'read_only': True,
    }
    with _registry_lock:
        applied = copy.deepcopy(SIGNED.get(key_name))
    if applied is None:
        return result
    try:
        current = attestation.content_hash(key_name)
    except attestation.AttestationError:
        current = ''
    if not hmac.compare_digest(str(applied.get('content_hash') or ''), current):
        result['signature_stale'] = True
        return result
    verified = verify_bundle_signature(
        key_name, applied.get('token'), content_hash=current,
    )
    if verified['valid']:
        result['tier'] = 'signed'
        result['signed'] = True
    return result


def required_tier() -> str:
    """Return the deployment-local minimum tier for bundle evaluation.

    Defaults to ``community`` (no gate). An explicit higher value must be one
    of ``TIERS``; invalid values are rejected by ``require_tier`` at use time.
    """

    return str(os.getenv(TIER_ENV) or '').strip().lower() or 'community'


def require_tier(name: str, minimum: str, attested: bool = False) -> None:
    """Raise 403 when a bundle's effective tier is below ``minimum``."""

    wanted = _name(minimum).lower()
    if wanted not in TIERS:
        raise TrustError('invalid minimum tier: ' + str(minimum))
    result = effective_tier(name, attested=attested)
    if TIER_RANK[result['tier']] < TIER_RANK[wanted]:
        raise TrustError(
            f"trust tier {result['tier']} below required {wanted}: {result['bundle']}",
            403,
        )
    return None


def authority_plan(name: str = None) -> dict:
    """Return a read-only plan for an external trust authority; NO fetch.

    Only HTTPS URLs and localhost/127.0.0.1 HTTP URLs are accepted.  No
    credentials are invented, no key material is disclosed, and every source
    carries its pinned checksum for offline verification.
    """

    _ensure_loaded()
    configured = _authority_configured()
    raw_url = os.getenv(AUTHORITY_ENV) or ''
    url = raw_url.strip()
    label = _name(name) or '*'
    sources: list[dict] = []

    def invalid_url(reason: str) -> None:
        sources.append({
            'name': label,
            'kid': '',
            'checksum': '',
            'url': url,
            'pinned': False,
            'reason': reason,
        })

    if configured:
        parsed = urlparse(url)
        if parsed.username or parsed.password:
            invalid_url('authority URL must not contain credentials')
        elif parsed.scheme == 'https' and parsed.hostname:
            pass
        elif parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1'):
            pass
        else:
            invalid_url('authority URL must be https or local http')
    with _registry_lock:
        authority_keys = [
            key for key in _keys.values()
            if key.source == 'authority'
        ]
    for key in sorted(authority_keys, key=lambda item: item.kid):
        source = {
            'name': label,
            'kid': key.kid,
            'checksum': key.checksum,
            'url': url if configured else '',
            'pinned': bool(key.checksum),
        }
        if not configured:
            source['note'] = 'local authority key; no authority URL configured'
        sources.append(source)
    return {
        'authority_configured': configured,
        'sources': sources,
        'count': len(sources),
        'read_only': True,
        'note': 'Plan only: no fetch is performed; checksums must be verified offline.',
    }


__all__ = [
    'AUTHORITY_ENV',
    'FORMAT',
    'KEYS_ENV',
    'KEY_STATUSES',
    'SIGNED',
    'TIERS',
    'TIER_RANK',
    'TrustError',
    'TrustKey',
    'apply_signature',
    'authority_plan',
    'effective_tier',
    'generate_keypair',
    'get_key',
    'list_keys',
    'load_errors',
    'register_key',
    'revoke_key',
    'reset',
    'require_tier',
    'signed_bundles',
    'sign_bundle',
    'verify_bundle_signature',
]
