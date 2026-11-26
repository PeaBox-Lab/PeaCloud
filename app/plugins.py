"""Explicit loading of third-party handler plugins.

Plugins are ordinary ``*.py`` files that expose ``register_handlers(registry)``.
Loading is never automatic: call :func:`load_plugins` or
:func:`load_plugins_from_env` from worker startup.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Optional, Union

from app.handlers import registry

logger = logging.getLogger(__name__)


def _empty_report() -> dict:
    return {'loaded': [], 'failed': [], 'skipped': []}


def _load_one(path: Path) -> Optional[ModuleType]:
    """Execute a plugin file under a unique module name and return the module."""

    module_name = f'_peacloud_plugin_{path.stem}_{uuid.uuid4().hex}'
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f'Cannot create an import spec for {path.name}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)
    return module


def load_plugins(plugins_dir: Union[str, Path] = 'plugins') -> dict:
    """Load every plugin in ``plugins_dir`` and report per-file outcomes."""

    report = _empty_report()
    directory = Path(plugins_dir)
    if not directory.is_dir():
        logger.warning('Plugin directory does not exist: %s', directory)
        return report

    for path in sorted(directory.glob('*.py')):
        if path.name.startswith('_'):
            report['skipped'].append(path.name)
            continue
        try:
            module = _load_one(path)
            register = getattr(module, 'register_handlers', None)
            if callable(register):
                register(registry)
            report['loaded'].append(path.name)
        except Exception as exc:
            message = f'{type(exc).__name__}: {exc}'
            report['failed'].append({'file': path.name, 'error': message})
            logger.exception('Failed to load plugin %s: %s', path.name, message)
    return report


def load_plugins_from_env() -> dict:
    """Load plugins from ``PEACLOUD_PLUGINS_DIR`` when that directory exists."""

    plugins_dir = os.getenv('PEACLOUD_PLUGINS_DIR', 'plugins')
    if not Path(plugins_dir).is_dir():
        return _empty_report()
    return load_plugins(plugins_dir)
