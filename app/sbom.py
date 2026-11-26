"""Deterministic, offline CycloneDX-like SBOM generation.

Only declarative source files are read: root-level ``requirements*.txt`` and
``frontend/package-lock.json``.  Installed packages, registries and the network
are never consulted, so output depends solely on repository content.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Optional

_DEFAULT_ROOT = Path(__file__).resolve().parent.parent

_VERSIONED_TOKEN_RE = re.compile(
    r'^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?'
    r'(?:(?:==|>=|<=|~=|!=|>|<)([A-Za-z0-9][A-Za-z0-9._+!*-]*))?'
)
_DIRECT_REF_RE = re.compile(
    r'^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?\s*@\s*(\S+)'
)
_URL_PREFIXES = ('http://', 'https://', 'git+', 'file:', 'svn+', 'hg+')


def _normalized_python_name(raw: str) -> str:
    return re.sub(r'[-_.]+', '-', raw).lower()


def _component(component_type: str, name: str, version: str, purl: str) -> dict:
    return {
        'type': component_type,
        'name': name,
        'version': version,
        'purl': purl,
    }


def _parse_requirement_line(line: str) -> Optional[dict]:
    """Turn one requirements line into a component, or ``None`` when skipped."""

    text = line.split('#', 1)[0].split(';', 1)[0].strip()
    if not text or text.startswith('-') or text.lower().startswith(_URL_PREFIXES):
        return None

    # Trailing pip options (hashes, index URLs) are not part of the component.
    text = re.split(r'\s+--', text, maxsplit=1)[0].strip()
    if not text:
        return None

    direct = _DIRECT_REF_RE.match(text)
    if direct:
        name = _normalized_python_name(direct.group(1))
        # The right-hand side is a URL or path and is deliberately discarded.
        return _component('library', name, '', f'pkg:pypi/{name}')

    token = re.sub(r'\s+', '', text)
    match = _VERSIONED_TOKEN_RE.match(token)
    if match is None:
        return None

    name = _normalized_python_name(match.group(1))
    version = match.group(2) or ''
    purl = f'pkg:pypi/{name}'
    if version:
        purl = f'{purl}@{version}'
    return _component('library', name, version, purl)


def _npm_name(key: str, entry: dict) -> Optional[str]:
    """Resolve a package name from a lockfile key, ignoring root/path entries."""

    if not key or key == '':
        return None

    marker = 'node_modules/'
    if marker in key:
        name = key.split(marker)[-1].strip('/')
    else:
        declared = entry.get('name')
        # Bare keys are safe; path-like keys (including file: URLs) are not.
        if not isinstance(declared, str) or not declared.strip():
            return None
        if '/' in key or '\\' in key or key.startswith(('.', '/')):
            return None
        name = declared.strip()

    if not name:
        return None
    if name.startswith('@'):
        return name if name.count('/') == 1 else None
    return name if '/' not in name else None


def _parse_npm_package(key: str, entry: dict) -> Optional[dict]:
    if not isinstance(entry, dict):
        return None
    name = _npm_name(key, entry)
    version = entry.get('version')
    if not name or not isinstance(version, str) or not version.strip():
        return None
    version = version.strip()
    return _component('library', name, version, f'pkg:npm/{name}@{version}')


def generate_sbom(root: Optional[str] = None) -> dict:
    """Generate a deterministic SBOM from declarative files under ``root``."""

    base = Path(root) if root is not None else _DEFAULT_ROOT
    base = base.expanduser().resolve()

    components: dict[tuple[str, str, str, str], dict] = {}

    for requirements in sorted(base.glob('requirements*.txt')):
        if not requirements.is_file():
            continue
        for line in requirements.read_text(encoding='utf-8', errors='replace').splitlines():
            component = _parse_requirement_line(line)
            if component is not None:
                key = (
                    component['type'], component['name'],
                    component['version'], component['purl'],
                )
                components[key] = component

    lockfile = base / 'frontend' / 'package-lock.json'
    if lockfile.is_file():
        try:
            data = json.loads(lockfile.read_text(encoding='utf-8', errors='replace'))
        except (ValueError, OSError):
            data = {}
        packages = data.get('packages') if isinstance(data, dict) else None
        if isinstance(packages, dict):
            for key in sorted(packages):
                component = _parse_npm_package(key, packages[key])
                if component is not None:
                    component_key = (
                        component['type'], component['name'],
                        component['version'], component['purl'],
                    )
                    components[component_key] = component

    return {
        'bomFormat': 'CycloneDX',
        'specVersion': '1.5',
        'version': 1,
        'metadata': {
            'component': {
                'type': 'application',
                'name': 'peacloud',
            },
        },
        'components': [components[key] for key in sorted(components)],
    }


def write_sbom(path, root: Optional[str] = None) -> str:
    """Write a pretty-printed SBOM to ``path`` and return the path as a string."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(generate_sbom(root), indent=2, sort_keys=True) + '\n'
    destination.write_text(payload, encoding='utf-8')
    return str(destination)


def component_count(sbom: dict) -> int:
    """Return the number of components in a generated SBOM."""

    if not isinstance(sbom, dict):
        return 0
    components = sbom.get('components')
    return len(components) if isinstance(components, list) else 0


def hash_file(path) -> str:
    """Return the SHA-256 hex digest of a file's bytes."""

    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()
