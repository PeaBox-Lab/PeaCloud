"""Small optional JSON persistence layer for Phase 15 self-hosted state.

Nothing is written unless an operator explicitly configures a path. The default
remains process-local memory, matching every earlier phase preview. Writes are
atomic (temp file plus ``os.replace``), tenant-keyed, and tolerant of a missing
or corrupt file: a corrupt file starts with empty state rather than crashing the
service.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

FORMAT = 'peacloud-json-state-v1'
VERSION = 1


class PersistenceError(Exception):
    """Invalid or unreadable durable state."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


class JsonStore:
    """A tenant-keyed JSON document store with an opt-in file backend."""

    def __init__(self, env_name: str, namespace: str):
        self.env_name = env_name
        self.namespace = namespace
        self._memory: dict[str, dict[str, Any]] = {}

    @property
    def path(self) -> Optional[str]:
        value = str(os.getenv(self.env_name) or '').strip()
        return value or None

    def _document(self) -> dict:
        path = self.path
        if not path:
            return copy.deepcopy(self._memory)
        try:
            raw = Path(path).read_text(encoding='utf-8')
        except FileNotFoundError:
            return copy.deepcopy(self._memory)
        except OSError as exc:
            raise PersistenceError(f'cannot read {path}: {exc}') from exc
        if not raw.strip():
            return copy.deepcopy(self._memory)
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning('Ignoring corrupt state file %s', path)
            return copy.deepcopy(self._memory)
        if (
            not isinstance(parsed, dict)
            or parsed.get('format') != FORMAT
            or parsed.get('version') != VERSION
            or parsed.get('namespace') != self.namespace
            or not isinstance(parsed.get('data'), dict)
        ):
            logger.warning('Ignoring incompatible state file %s', path)
            return copy.deepcopy(self._memory)
        return copy.deepcopy(parsed['data'])

    def _write(self, data: dict) -> None:
        self._memory = copy.deepcopy(data)
        path = self.path
        if not path:
            return
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        document = {
            'format': FORMAT,
            'version': VERSION,
            'namespace': self.namespace,
            'data': data,
        }
        payload = json.dumps(document, sort_keys=True, indent=2, default=str)
        temp_name: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=str(target.parent),
                prefix=f'.{target.name}.', suffix='.tmp', delete=False,
            ) as handle:
                temp_name = handle.name
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
        finally:
            if temp_name and os.path.exists(temp_name):
                os.unlink(temp_name)

    def read(self, tenant: Optional[str], key: Optional[str] = None) -> Any:
        data = self._document()
        if tenant is None:
            return copy.deepcopy(data)
        tenant_data = data.get(tenant, {})
        if not isinstance(tenant_data, dict):
            return None if key else {}
        if key is None:
            return copy.deepcopy(tenant_data)
        return copy.deepcopy(tenant_data.get(key))

    def write(self, tenant: str, key: str, value: Any) -> None:
        if not tenant or not key:
            raise PersistenceError('tenant and key are required')
        data = self._document()
        bucket = data.get(tenant)
        if not isinstance(bucket, dict):
            bucket = {}
        bucket[key] = copy.deepcopy(value)
        data[tenant] = bucket
        self._write(data)

    def replace(self, tenant: str, values: dict) -> None:
        if not tenant or not isinstance(values, dict):
            raise PersistenceError('tenant and a mapping of values are required')
        data = self._document()
        data[tenant] = copy.deepcopy(values)
        self._write(data)

    def delete(self, tenant: str, key: Optional[str] = None) -> None:
        data = self._document()
        if key is None:
            data.pop(tenant, None)
        else:
            bucket = data.get(tenant)
            if isinstance(bucket, dict):
                bucket.pop(key, None)
                data[tenant] = bucket
        self._write(data)

    def tenants(self) -> list[str]:
        return sorted(str(name) for name in self._document())

    def export(self, tenant: str) -> dict:
        document = {
            'format': FORMAT,
            'namespace': self.namespace,
            'tenant': tenant,
            'data': self.read(tenant),
        }
        return {
            **document,
            'content_hash': hashlib.sha256(_canonical(document).encode('utf-8')).hexdigest(),
            'read_only': True,
        }

    def reset(self) -> None:
        self._memory = {}
        path = self.path
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError as exc:
                raise PersistenceError(f'cannot remove {path}: {exc}') from exc


def status(stores: dict[str, JsonStore]) -> dict:
    """Describe configured durable stores without revealing secret values."""

    entries = {}
    for name, store in stores.items():
        path = store.path
        entries[name] = {
            'env': store.env_name,
            'namespace': store.namespace,
            'path': path or '',
            'durable': bool(path),
        }
    return {
        'format': FORMAT,
        'stores': entries,
        'note': 'Unset paths mean process-local memory; no state is written to disk.',
        'read_only': True,
    }
