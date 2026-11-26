"""Tests for the offline plugin marketplace catalog."""

import re
import sys

import pytest

import app.marketplace as marketplace
from app.marketplace import (
    MarketplaceError,
    PluginManifest,
    clear,
    get_manifest,
    install_plan,
    list_manifests,
    register_manifest,
    validate_manifest,
    verify_checksum,
)


@pytest.fixture(autouse=True)
def isolated_catalog():
    clear()
    yield
    clear()


def _spec(**overrides):
    spec = {
        'name': 'example-plugin',
        'version': '1.0.0',
        'description': 'A harmless catalog entry.',
        'author': 'Test Author',
        'permissions': ['resources:read'],
        'entrypoint': 'plugins/example.py:register',
        'checksum': 'a' * 64,
    }
    spec.update(overrides)
    return spec


def _builtin_names():
    return {'demo-header-plugin', 'cost-annotations', 'cost-estimate-handler'}


def test_validate_manifest_returns_normalized_dict():
    normalized = validate_manifest(_spec(
        version='1.2.3-rc.1',
        permissions=['job:read', 'audit:read'],
        checksum='A' * 64,
        trust='verified',
        enabled=False,
        source='catalog',
    ))

    assert normalized == {
        'name': 'example-plugin',
        'version': '1.2.3-rc.1',
        'description': 'A harmless catalog entry.',
        'author': 'Test Author',
        'permissions': ['job:read', 'audit:read'],
        'entrypoint': 'plugins/example.py:register',
        'checksum': 'a' * 64,
        'trust': 'verified',
        'enabled': False,
        'source': 'catalog',
    }
    assert PluginManifest(**normalized).to_dict() == normalized


@pytest.mark.parametrize('overrides', [
    {'name': ''},
    {'name': None},
    {'version': '1.2'},
    {'version': 'v1.2.3'},
    {'version': '1.2.3+'},
    {'checksum': 'abc'},
    {'checksum': 'g' * 64},
    {'permissions': 'resources:read'},
    {'permissions': ['*']},
    {'permissions': ['admin']},
    {'permissions': ['unknown:read']},
    {'permissions': ['job:read', 'job:read']},
    {'permissions': [None]},
    {'description': '  '},
    {'author': ''},
    {'entrypoint': ''},
    {'enabled': 1},
])
def test_validate_manifest_rejects_invalid_specs(overrides):
    with pytest.raises(MarketplaceError):
        validate_manifest(_spec(**overrides))


def test_validate_manifest_rejects_non_dict():
    with pytest.raises(MarketplaceError):
        validate_manifest(['not', 'a', 'dict'])


def test_builtin_manifests_are_deterministic_and_filterable():
    listed = list_manifests()
    names = [item['name'] for item in listed]

    assert names == sorted(names)
    assert set(names) == _builtin_names()
    assert all(item['trust'] == 'community' for item in listed)
    assert all(item['source'] == 'builtin' for item in listed)
    assert all(item['enabled'] for item in listed)
    assert all(re.fullmatch(r'[0-9a-f]{64}', item['checksum']) for item in listed)

    by_name = {item['name']: item for item in listed}
    assert by_name['demo-header-plugin']['permissions'] == ['resources:read']
    assert by_name['cost-annotations']['permissions'] == ['resources:read']
    assert by_name['cost-estimate-handler']['permissions'] == [
        'resources:read', 'job:create',
    ]

    assert list_manifests(enabled_only=True) == listed
    assert list_manifests(trust='community') == listed
    assert list_manifests(trust='verified') == []


def test_register_get_and_clear_keep_registry_isolated():
    registered = register_manifest(_spec(
        name='extra-plugin',
        version='2.0.0',
        permissions=['metrics:read', 'audit:read'],
        trust='verified',
        source='catalog',
    ))

    assert isinstance(registered, PluginManifest)
    assert registered['name'] == 'extra-plugin'
    assert registered.to_dict()['permissions'] == ['metrics:read', 'audit:read']

    fetched = get_manifest('extra-plugin')
    assert fetched is not None
    assert fetched.to_dict() == registered.to_dict()
    fetched.permissions.append('unknown')
    assert get_manifest('extra-plugin').permissions == ['metrics:read', 'audit:read']

    assert [item['name'] for item in list_manifests(trust='verified')] == ['extra-plugin']
    assert get_manifest('missing-plugin') is None

    clear()
    assert get_manifest('extra-plugin') is None
    assert [item['name'] for item in list_manifests()] == sorted(_builtin_names())


def test_verify_checksum_is_constant_time_comparison():
    name = 'demo-header-plugin'
    checksum = get_manifest(name).checksum

    assert verify_checksum(name, checksum)
    assert verify_checksum(name, checksum.upper())
    assert not verify_checksum(name, '0' * 64)
    assert not verify_checksum(name, 'not-a-checksum')
    assert not verify_checksum(name, None)
    assert not verify_checksum('missing-plugin', checksum)


def test_install_plan_is_offline_approval_gated_and_tenant_scoped():
    plan_a = install_plan('cost-estimate-handler', 'tenant-a')
    plan_b = install_plan('cost-estimate-handler', 'tenant-b')
    original_permissions = ['resources:read', 'job:create']

    assert plan_a['name'] == 'cost-estimate-handler'
    assert plan_a['tenant'] == 'tenant-a'
    assert plan_b['tenant'] == 'tenant-b'
    assert plan_a['manifest']['permissions'] == original_permissions
    assert plan_b['manifest']['permissions'] == original_permissions
    assert plan_a['manifest'] is not plan_b['manifest']

    plan_a['manifest']['permissions'].append('audit:read')
    assert get_manifest('cost-estimate-handler').permissions == original_permissions
    assert plan_b['manifest']['permissions'] == original_permissions

    assert [step['id'] for step in plan_a['steps']] == [
        'verify-checksum', 'review-permissions', 'load-in-sandbox',
    ]
    assert 'verify-checksum' in plan_a['steps']
    assert plan_a['steps'] == [
        'verify-checksum', 'review-permissions', 'load-in-sandbox',
    ]
    assert all(step['read_only'] for step in plan_a['steps'])
    assert all('tenant-a' in step['description'] for step in plan_a['steps'])
    assert 'tenant-b' not in str(plan_a)

    assert plan_a['approval_required'] is True
    assert plan_a['executed'] is False
    assert plan_a['reason'] == 'offline plan; no plugin code is loaded'

    with pytest.raises(MarketplaceError):
        install_plan('missing-plugin', 'tenant-a')
    with pytest.raises(MarketplaceError):
        install_plan('cost-estimate-handler', '')


def test_install_plan_never_imports_or_executes_entrypoint(tmp_path, monkeypatch):
    module_name = 'evil_entrypoint_phase5'
    marker = tmp_path / 'entrypoint-ran.txt'
    plugin = tmp_path / f'{module_name}.py'
    plugin.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n",
        encoding='utf-8',
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    register_manifest(_spec(
        name='entrypoint-probe',
        entrypoint=module_name,
        checksum='b' * 64,
    ))
    plan = install_plan('entrypoint-probe', 'tenant-a')

    assert plan['manifest']['entrypoint'] == module_name
    assert module_name not in sys.modules
    assert not marker.exists()
