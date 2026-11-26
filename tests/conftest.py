"""Test-wide setup: dev mode must be enabled before any app module is imported."""

import os

os.environ['PEACLOUD_DEV_MODE'] = 'true'

import pytest


def make_dev_headers(role: str = 'operator', tenant: str = 'demo', **extra):
    """Build the explicit dev-mode auth headers (no implicit defaults)."""
    headers = {'X-Role': role, 'X-Tenant': tenant}
    headers.update(extra)
    return headers


@pytest.fixture
def dev_headers():
    return make_dev_headers
