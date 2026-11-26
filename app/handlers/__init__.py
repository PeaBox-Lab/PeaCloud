"""Registry for worker job handlers.

A handler is a small, named, JSON-in/JSON-out function.  The worker looks up
handlers by the job ``kind`` and delegates execution to :func:`execute`.
Registering handlers does not run any code; execution is always explicit.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

# Job kinds travel through the API and the queue, so keep them conservative.
# Underscores are permitted because the documented builtins use them
# (``json_validate``, ``cost_estimate``, ...); whitespace, dots, slashes and
# leading capitals are rejected.
_NAME_PATTERN = re.compile(r'^[a-z][a-z0-9_-]*$')


@dataclass
class Handler:
    """A named unit of work that can be executed by the worker."""

    name: str
    func: Callable[[dict], dict]
    description: str
    read_only: bool = True
    example: Optional[dict] = None


registry: dict[str, Handler] = {}


def register(handler: Handler) -> None:
    """Add (or replace) a handler in the global registry."""

    if not isinstance(handler, Handler):
        raise TypeError('handler must be a Handler instance')
    if not isinstance(handler.name, str) or not _NAME_PATTERN.fullmatch(handler.name):
        raise ValueError(f'Invalid handler name: {handler.name!r}')
    if not callable(handler.func):
        raise TypeError(f'Handler {handler.name!r} has a non-callable func')
    registry[handler.name] = handler


def unregister(name: str) -> Optional[Handler]:
    """Remove a handler and return it, or ``None`` when it was absent."""

    return registry.pop(name, None)


def get_handler(kind: str) -> Optional[Handler]:
    """Look up a handler by job kind."""

    return registry.get(kind)


def register_handlers(handlers: Iterable[Handler]) -> None:
    """Register several handlers in one call."""

    for handler in handlers:
        register(handler)


def list_handlers() -> list[dict]:
    """Return a JSON-friendly catalog of the registered handlers."""

    return [
        {
            'name': handler.name,
            'description': handler.description,
            'read_only': handler.read_only,
            'example': copy.deepcopy(handler.example),
        }
        for handler in sorted(registry.values(), key=lambda item: item.name)
    ]


def execute(kind: str, payload: dict, dry_run: bool = False) -> dict:
    """Run a registered handler, or describe what it would do in dry-run mode.

    ``KeyError`` is raised for unknown kinds, ``TypeError`` for malformed
    payloads or non-JSON-serializable results.
    """

    handler = registry.get(kind)
    if handler is None:
        raise KeyError(f'Unknown handler kind: {kind}')
    if not isinstance(payload, dict):
        raise TypeError(
            f'Handler {kind!r} expects a dict payload, got {type(payload).__name__}'
        )

    if dry_run:
        preview = (
            handler.example
            if handler.example is not None
            else {
                'description': handler.description,
                'read_only': handler.read_only,
            }
        )
        return {
            'dry_run': True,
            'kind': kind,
            'preview': copy.deepcopy(preview),
        }

    result = handler.func(payload)
    if not isinstance(result, (dict, list)):
        raise TypeError(
            f'Handler {kind!r} returned {type(result).__name__}; expected dict or list'
        )
    try:
        json.dumps(result)
    except (TypeError, ValueError) as exc:
        raise TypeError(
            f'Handler {kind!r} returned a non-JSON-serializable result: {exc}'
        ) from exc
    return result
