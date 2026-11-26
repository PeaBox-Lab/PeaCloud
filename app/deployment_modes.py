"""Deployment-mode configuration templates.

These are documentation-grade templates, not deployment automation.  ``local``
is the only ready configuration; ``byoc`` and ``msp`` are templates and
``hosted`` is a roadmap placeholder.  Nothing here provisions infrastructure,
starts services or claims an external compliance certification.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Optional


@dataclass
class ModeConfig:
    """A declarative description of one deployment mode."""

    name: str
    description: str
    tenant_isolation: str
    persistence: str
    network_exposure: str
    approvals: str
    notes: list[str]
    deployment_ready: bool = False

    def __post_init__(self) -> None:
        self.name = str(self.name or '').strip().lower()
        for attribute in (
            'description',
            'tenant_isolation',
            'persistence',
            'network_exposure',
            'approvals',
        ):
            setattr(self, attribute, str(getattr(self, attribute) or '').strip())
        self.notes = [str(item).strip() for item in (self.notes or []) if str(item).strip()]
        self.deployment_ready = bool(self.deployment_ready)

    def to_dict(self) -> dict:
        """Return a JSON-friendly, independent copy of the mode configuration."""

        return {
            'name': self.name,
            'description': self.description,
            'tenant_isolation': self.tenant_isolation,
            'persistence': self.persistence,
            'network_exposure': self.network_exposure,
            'approvals': self.approvals,
            'notes': copy.deepcopy(self.notes),
            'deployment_ready': self.deployment_ready,
        }

    def __getitem__(self, key: str):
        return self.to_dict()[key]

    def get(self, key: str, default=None):
        return self.to_dict().get(key, default)


_BUILTIN_MODES = {
    mode.name: mode
    for mode in (
        ModeConfig(
            name='local',
            description='Single-machine developer preview.',
            tenant_isolation=(
                'Process-local tenant keys supplied as explicit dev-mode headers.'
            ),
            persistence='Local in-memory state or a developer-owned local database.',
            network_exposure='Loopback interface only; no public ingress is created.',
            approvals='Manual operator review; plans are never auto-executed.',
            notes=[
                'Developer preview only.',
                'Not a production deployment target.',
            ],
            deployment_ready=True,
        ),
        ModeConfig(
            name='byoc',
            description='Template for a customer-operated environment.',
            tenant_isolation='Template assumes one namespace or project per tenant.',
            persistence='Template assumes customer-managed storage; nothing is provisioned here.',
            network_exposure='Template assumes private ingress; no endpoint is created here.',
            approvals='Customer approval is required for every described change.',
            notes=[
                'Template only; no deployment automation is bundled.',
                'Operator supplies compute, storage and secrets.',
            ],
            deployment_ready=False,
        ),
        ModeConfig(
            name='hosted',
            description='Roadmap placeholder for a future managed service.',
            tenant_isolation='Planned per-tenant namespaces; not implemented here.',
            persistence='Planned managed storage; not provisioned by this repository.',
            network_exposure='Planned authenticated ingress; no hosted endpoint exists.',
            approvals='Planned approval workflow; no hosted control plane is available.',
            notes=[
                'Roadmap only; no managed service is available.',
                'Do not treat this mode as an offered deployment.',
            ],
            deployment_ready=False,
        ),
        ModeConfig(
            name='msp',
            description='Template for managed-service-provider operation.',
            tenant_isolation='Template assumes strict separation per customer account.',
            persistence='Template assumes operator-managed storage with per-tenant backups.',
            network_exposure='Template assumes a private management network.',
            approvals='Operator and customer approvals are required for each change.',
            notes=[
                'Template only; no deployment automation is bundled.',
                'Operator supplies infrastructure and runbooks.',
            ],
            deployment_ready=False,
        ),
    )
}


def list_modes() -> list[dict]:
    """Return sorted, JSON-friendly summaries of every built-in mode."""

    return [_BUILTIN_MODES[name].to_dict() for name in sorted(_BUILTIN_MODES)]


def get_mode(name: str) -> Optional[ModeConfig]:
    """Return an independent copy of a mode configuration, or ``None``."""

    key = str(name or '').strip().lower()
    found = _BUILTIN_MODES.get(key)
    return copy.deepcopy(found) if found is not None else None


def validate_mode(name: str) -> bool:
    """Return whether ``name`` identifies a built-in mode."""

    return get_mode(name) is not None


def render_mode(name: str, tenant: str) -> dict:
    """Render a mode template for a tenant without deploying anything."""

    mode = get_mode(name)
    if mode is None:
        raise ValueError(f'Unknown deployment mode: {name}')
    if not isinstance(tenant, str) or not tenant.strip():
        raise ValueError("'tenant' must be a non-empty string")

    rendered = mode.to_dict()
    rendered['tenant'] = tenant.strip()
    rendered['environment'] = {
        'PEACLOUD_DEV_MODE': 'false',
        'PEACLOUD_JWT_SECRET': 'required',
        'PEACLOUD_WEBHOOK_SECRET': 'required',
    }
    rendered['gaps'] = [] if mode.deployment_ready else copy.deepcopy(mode.notes)
    return rendered
