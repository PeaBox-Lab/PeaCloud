"""Deterministic, tenant-scoped hash chain for audit events.

Entries are kept in memory and, when a path is configured, in a local JSON
file.  Each entry commits to its index, its event and the previous entry's
hash, so a change to a stored entry is detected by :meth:`AuditChain.verify`.
This is an integrity check over local data, not a security certification.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Optional

CHAIN_ENV = 'PEACLOUD_AUDIT_CHAIN_FILE'
GENESIS_HASH = '0' * 64

_ALGORITHM = 'sha256'
_FORBIDDEN_KEY_PARTS = ('token', 'secret', 'password', 'authorization')


class AuditChainError(Exception):
    """Invalid audit input or an audit-chain storage failure."""


class ChainVerificationError(AuditChainError):
    """Error type for callers that require strict verification handling."""


def _canonical(value: Any) -> str:
    """Return a stable, compact JSON representation of ``value``."""

    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def compute_hash(index: int, event: dict, previous_hash: str) -> str:
    """Hash one chain position from its event and the preceding hash."""

    payload = {
        'index': index,
        'event': event,
        'previous_hash': previous_hash,
    }
    return hashlib.sha256(_canonical(payload).encode('utf-8')).hexdigest()


@dataclass
class ChainEntry:
    """One committed entry in the chain."""

    index: int
    event: dict
    previous_hash: str
    hash: str
    tenant: str
    appended_at: float

    def to_dict(self) -> dict:
        """Return a JSON-friendly copy detached from this instance."""

        return {
            'index': self.index,
            'event': copy.deepcopy(self.event),
            'previous_hash': self.previous_hash,
            'hash': self.hash,
            'tenant': self.tenant,
            'appended_at': self.appended_at,
        }


def _has_secret_like_key(value: Any) -> bool:
    """Find credential-like key names anywhere inside an event."""

    if isinstance(value, dict):
        for key, nested in value.items():
            lowered = str(key).lower()
            if any(part in lowered for part in _FORBIDDEN_KEY_PARTS):
                return True
            if _has_secret_like_key(nested):
                return True
    elif isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_secret_like_key(item) for item in value)
    return False


class AuditChain:
    """An append-only, hash-chained store of audit events."""

    def __init__(self, path=None):
        # An explicit path wins over the environment.  Loading is deferred to
        # first use so constructing a chain never touches the filesystem.
        self._path = str(path) if path else (os.environ.get(CHAIN_ENV) or None)
        self._entries: list[ChainEntry] = []
        self._loaded = False

    @property
    def path(self) -> Optional[str]:
        return self._path

    @staticmethod
    def _coerce_entry(raw: Any, position: int) -> Optional[ChainEntry]:
        """Rebuild one entry from persisted data, ignoring unusable records."""

        if not isinstance(raw, dict) or not isinstance(raw.get('event'), dict):
            return None
        try:
            index = int(raw.get('index', position))
        except (TypeError, ValueError):
            return None
        try:
            appended_at = float(raw.get('appended_at', 0.0))
        except (TypeError, ValueError):
            appended_at = 0.0
        return ChainEntry(
            index=index,
            event=copy.deepcopy(raw['event']),
            previous_hash=str(raw.get('previous_hash', '')),
            hash=str(raw.get('hash', '')),
            tenant=str(raw.get('tenant', '') or ''),
            appended_at=appended_at,
        )

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._path:
            return
        try:
            with open(self._path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
            raw_entries = payload.get('entries', []) if isinstance(payload, dict) else []
            if not isinstance(raw_entries, list):
                raw_entries = []
            self._entries = [
                entry for position, raw in enumerate(raw_entries)
                if (entry := self._coerce_entry(raw, position)) is not None
            ]
        except (OSError, ValueError, TypeError, AttributeError):
            # Missing, empty or corrupt files simply start a fresh chain.
            self._entries = []

    def _persist(self) -> None:
        if not self._path:
            return
        directory = os.path.dirname(os.path.abspath(self._path))
        os.makedirs(directory, exist_ok=True)
        payload = {
            'version': 1,
            'entries': [entry.to_dict() for entry in self._entries],
        }
        fd, temp_path = tempfile.mkstemp(
            prefix='.audit-chain-', suffix='.tmp', dir=directory
        )
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(json.dumps(payload, sort_keys=True, indent=2))
                handle.write('\n')
            os.replace(temp_path, self._path)
        except OSError as exc:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            raise AuditChainError(
                f'could not persist audit chain: {self._path}'
            ) from exc

    def append(self, event: dict, tenant: str) -> ChainEntry:
        """Commit ``event`` to ``tenant``'s scope and return the new entry."""

        if not isinstance(event, dict):
            raise AuditChainError('event must be a dict')
        if not isinstance(tenant, str) or not tenant.strip():
            raise AuditChainError('tenant must be a non-empty string')
        if _has_secret_like_key(event):
            raise AuditChainError('audit events must not contain secret-like keys')

        self._ensure_loaded()
        stored_event = copy.deepcopy(event)
        if 'tenant' not in stored_event:
            stored_event['tenant'] = tenant

        index = len(self._entries)
        previous_hash = self._entries[-1].hash if self._entries else GENESIS_HASH
        entry = ChainEntry(
            index=index,
            event=stored_event,
            previous_hash=previous_hash,
            hash=compute_hash(index, stored_event, previous_hash),
            tenant=tenant,
            appended_at=time.time(),
        )
        self._entries.append(entry)
        try:
            self._persist()
        except AuditChainError:
            self._entries.pop()
            raise
        return entry

    def entries(self, tenant: Optional[str] = None) -> list[dict]:
        """Return detached stored entries, optionally for one tenant."""

        self._ensure_loaded()
        return [
            entry.to_dict() for entry in self._entries
            if tenant is None or entry.tenant == tenant
        ]

    def verify(self, tenant: Optional[str] = None) -> dict:
        """Recheck every stored entry, including entries outside ``tenant``."""

        self._ensure_loaded()
        errors: list[str] = []
        previous_hash = GENESIS_HASH
        for position, entry in enumerate(self._entries):
            expected_hash = compute_hash(entry.index, entry.event, entry.previous_hash)
            if entry.hash != expected_hash:
                errors.append(f'entry {position}: hash mismatch')
            if entry.previous_hash != previous_hash:
                errors.append(f'entry {position}: broken linkage')
            previous_hash = entry.hash

        count = (
            len(self._entries) if tenant is None
            else sum(1 for entry in self._entries if entry.tenant == tenant)
        )
        return {
            'valid': not errors,
            'count': count,
            'errors': errors,
            'head': self._entries[-1].hash if self._entries else GENESIS_HASH,
            'algorithm': _ALGORITHM,
        }

    def export(self, tenant: Optional[str] = None) -> dict:
        """Return a portable snapshot; only ``generated_at`` varies by call."""

        return {
            'version': 1,
            'algorithm': _ALGORITHM,
            'entries': self.entries(tenant),
            'verification': self.verify(tenant),
            'tenant': tenant,
            'generated_at': time.time(),
        }

    def clear(self) -> None:
        """Discard all entries and remove the backing file, if any."""

        self._ensure_loaded()
        self._entries = []
        if self._path:
            try:
                os.remove(self._path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise AuditChainError(
                    f'could not remove audit chain file: {self._path}'
                ) from exc


chain = AuditChain()


def append_event(event: dict, tenant: str) -> ChainEntry:
    return chain.append(event, tenant)


def verify_chain(tenant: Optional[str] = None) -> dict:
    return chain.verify(tenant)


def export_chain(tenant: Optional[str] = None) -> dict:
    return chain.export(tenant)


def reset() -> None:
    """Install a fresh memory-only chain, dropping env-driven path state."""

    global chain
    chain = AuditChain()
    chain._path = None


__all__ = [
    'CHAIN_ENV',
    'GENESIS_HASH',
    'AuditChain',
    'AuditChainError',
    'ChainEntry',
    'ChainVerificationError',
    'append_event',
    'chain',
    'compute_hash',
    'export_chain',
    'reset',
    'verify_chain',
]
