"""Deterministic, tenant-scoped, offline governance evidence packs.

An evidence pack is a detached snapshot of already-shipped local state: the
audit chain, policy bundles, drift rules, snapshots, a drift check and the
ownership map.  Building one performs no provider calls and writes nothing.

When an approval secret is configured locally, the pack may carry an
*attestation*: an HMAC over its format, tenant and content hash.  This is a
deployment-local integrity hint only.  It is not a compliance certification, a
signed software release, or continuous monitoring, and verification never
refreshes or mutates the underlying state.

``PEACLOUD_APPROVAL_SECRET`` is reused deliberately; no new secret is needed.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import time
from typing import Any, Iterable, Optional

from app import audit_chain, cost_proof, drift_rules, ownership, policy_bundles, snapshots

APPROVAL_ENV = 'PEACLOUD_APPROVAL_SECRET'
FORMAT = 'peacloud-evidence-pack-v1'

#: Sections included by default, in deterministic assembly order.
SECTIONS = (
    'audit_chain',
    'policy_bundles',
    'drift_rules',
    'snapshots',
    'drift_check',
    'ownership',
    'cost_proof',
)


class EvidenceError(Exception):
    """Invalid evidence input or a failed evidence-section collection."""


def _canonical(value: Any) -> str:
    """Return the same compact, sorted JSON used for all pack hashes."""

    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def _require_tenant(tenant: Any) -> str:
    if not isinstance(tenant, str) or not tenant.strip():
        raise EvidenceError('tenant must be a non-empty string')
    return tenant


def _selected_sections(include: Optional[Iterable[str]]) -> list[str]:
    if include is None:
        return list(SECTIONS)
    if isinstance(include, (str, bytes)):
        raise EvidenceError('include must be an iterable of section names')
    try:
        requested = list(include)
    except TypeError as exc:
        raise EvidenceError('include must be an iterable of section names') from exc

    selected: list[str] = []
    for name in requested:
        if not isinstance(name, str) or name not in SECTIONS:
            raise EvidenceError(f'unknown evidence section: {name!r}')
        if name not in selected:
            selected.append(name)
    return selected


def _configured_secret() -> Optional[bytes]:
    """Return the configured approval secret, or ``None`` when unconfigured."""

    configured = os.environ.get(APPROVAL_ENV)
    if not configured or not configured.strip():
        return None
    return configured.encode('utf-8')


def _content_payload(format_value: Any, tenant: Any, sections: Any) -> dict:
    return {'format': format_value, 'tenant': tenant, 'sections': sections}


def _signature_payload(format_value: Any, tenant: Any, content_hash: Any) -> dict:
    return {
        'format': format_value,
        'tenant': tenant,
        'content_hash': content_hash,
    }


def _content_hash(format_value: Any, tenant: Any, sections: Any) -> str:
    payload = _content_payload(format_value, tenant, sections)
    return hashlib.sha256(_canonical(payload).encode('utf-8')).hexdigest()


def _sign(payload: dict, secret: bytes) -> str:
    return hmac.new(secret, _canonical(payload).encode('utf-8'), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Section collectors
# ---------------------------------------------------------------------------

def _collect_audit_chain(tenant: str) -> Any:
    return audit_chain.export_chain(tenant)


def _collect_policy_bundles(tenant: str) -> dict:
    # ``tenant`` is accepted for a uniform collector signature; bundles are a
    # deployment-local catalog, not tenant-owned state.
    return {
        'bundles': [
            policy_bundles.export_bundle(item['name'])
            for item in policy_bundles.list_bundles()
        ]
    }


def _collect_drift_rules(tenant: str) -> Any:
    return drift_rules.drift_rule_registry.list_rules()


def _collect_snapshots(tenant: str) -> dict:
    return {
        'snapshots': snapshots.list_snapshots(tenant),
        'diff': snapshots.diff_latest(tenant),
    }


def _collect_drift_check(tenant: str) -> Any:
    return drift_rules.run_drift_check(tenant)


def _collect_ownership(tenant: str) -> Any:
    return ownership.ownership_map(tenant)


def _collect_cost_proof(tenant: str) -> Any:
    return cost_proof.evidence_snapshot(tenant)


_COLLECTORS = {
    'audit_chain': _collect_audit_chain,
    'policy_bundles': _collect_policy_bundles,
    'drift_rules': _collect_drift_rules,
    'snapshots': _collect_snapshots,
    'drift_check': _collect_drift_check,
    'ownership': _collect_ownership,
    'cost_proof': _collect_cost_proof,
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_evidence_pack(tenant: str, include: Optional[Iterable[str]] = None) -> dict:
    """Assemble a detached, JSON-ready evidence pack for one tenant."""

    tenant_name = _require_tenant(tenant)
    selected = _selected_sections(include)

    sections: dict[str, Any] = {}
    for name in selected:
        try:
            sections[name] = _COLLECTORS[name](tenant_name)
        except EvidenceError:
            raise
        except Exception as exc:
            raise EvidenceError(
                f'failed to collect evidence section {name!r}: {exc}'
            ) from exc

    try:
        observed_hash = _content_hash(FORMAT, tenant_name, sections)
        secret = _configured_secret()
        if secret is None:
            attestation = {
                'tier': 'unattested',
                'method': None,
                'issuer': None,
                'signature': None,
                'expires_at': None,
            }
        else:
            attestation = {
                'tier': 'attested',
                'method': 'hmac-sha256',
                'issuer': 'local-evidence',
                'signature': _sign(
                    _signature_payload(FORMAT, tenant_name, observed_hash), secret
                ),
                'expires_at': None,
            }
        pack = {
            'format': FORMAT,
            'tenant': tenant_name,
            'generated_at': time.time(),
            'sections': sections,
            'content_hash': observed_hash,
            'attestation': attestation,
            'read_only': True,
        }
        return copy.deepcopy(pack)
    except EvidenceError:
        raise
    except Exception as exc:
        raise EvidenceError(f'could not build evidence pack: {exc}') from exc


# Export is an exact alias: both names return the same JSON-ready structure.
export_evidence_pack = build_evidence_pack


def verify_evidence_pack(pack: Any) -> dict:
    """Verify a pack's local integrity without touching upstream state.

    Malformed input never raises: a report is always returned with the observed
    values, three boolean checks and a human-readable ``reason``.
    """

    result: dict[str, Any] = {
        'valid': False,
        'format': None,
        'tenant': None,
        'content_hash': None,
        'tier': None,
        'checks': {'format': False, 'content_hash': False, 'signature': False},
        'reason': '',
    }

    try:
        if not isinstance(pack, dict):
            result['reason'] = 'pack must be a dict'
            return result

        observed_format = pack.get('format')
        observed_tenant = pack.get('tenant')
        observed_hash = pack.get('content_hash')
        attestation = pack.get('attestation')
        tier = attestation.get('tier') if isinstance(attestation, dict) else None

        result['format'] = observed_format
        result['tenant'] = observed_tenant
        result['content_hash'] = observed_hash
        result['tier'] = tier

        checks = result['checks']
        checks['format'] = observed_format == FORMAT
        tenant_ok = (
            isinstance(observed_tenant, str) and bool(observed_tenant.strip())
        )

        try:
            expected_hash = _content_hash(
                observed_format, observed_tenant, pack.get('sections')
            )
        except Exception:
            expected_hash = None
        checks['content_hash'] = (
            isinstance(observed_hash, str)
            and expected_hash is not None
            and hmac.compare_digest(observed_hash, expected_hash)
        )

        tier_ok = tier in ('attested', 'unattested')
        signature_ok = False
        if isinstance(attestation, dict) and tier_ok:
            signature = attestation.get('signature')
            if signature is not None:
                secret = _configured_secret()
                if secret is not None and isinstance(signature, str):
                    expected_signature = _sign(
                        _signature_payload(
                            observed_format, observed_tenant, observed_hash
                        ),
                        secret,
                    )
                    signature_ok = hmac.compare_digest(signature, expected_signature)
            elif tier == 'unattested':
                # An honest unattested pack carries no signature to check.
                signature_ok = True
        checks['signature'] = bool(signature_ok)

        result['valid'] = bool(
            checks['format']
            and tenant_ok
            and checks['content_hash']
            and checks['signature']
        )
        if not result['valid']:
            if not checks['format']:
                result['reason'] = 'invalid format'
            elif not tenant_ok:
                result['reason'] = 'tenant must be a non-empty string'
            elif not checks['content_hash']:
                result['reason'] = 'content hash mismatch'
            else:
                result['reason'] = 'invalid signature or attestation'
        return result
    except Exception as exc:
        result['valid'] = False
        result['checks'] = {'format': False, 'content_hash': False, 'signature': False}
        result['reason'] = f'invalid evidence pack: {type(exc).__name__}'
        return result


def reset() -> None:
    """No-op: evidence packs are stateless and derived from upstream state."""


__all__ = [
    'APPROVAL_ENV',
    'FORMAT',
    'SECTIONS',
    'EvidenceError',
    '_canonical',
    'build_evidence_pack',
    'export_evidence_pack',
    'reset',
    'verify_evidence_pack',
]
