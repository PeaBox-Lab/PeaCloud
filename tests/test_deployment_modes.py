"""Tests for deployment-mode configuration templates."""

import json

import pytest

from app.deployment_modes import (
    ModeConfig,
    get_mode,
    list_modes,
    render_mode,
    validate_mode,
)


EXPECTED_ENVIRONMENT = {
    'PEACLOUD_DEV_MODE': 'false',
    'PEACLOUD_JWT_SECRET': 'required',
    'PEACLOUD_WEBHOOK_SECRET': 'required',
}


def test_list_modes_returns_all_builtins_as_sorted_dicts():
    modes = list_modes()
    names = [mode['name'] for mode in modes]

    assert names == sorted(names)
    assert names == ['byoc', 'hosted', 'local', 'msp']
    assert all(isinstance(mode, dict) for mode in modes)
    assert all('deployment_ready' in mode for mode in modes)
    assert all(isinstance(mode['notes'], list) for mode in modes)

    by_name = {mode['name']: mode for mode in modes}
    assert by_name['local']['deployment_ready'] is True
    assert by_name['byoc']['deployment_ready'] is False
    assert by_name['hosted']['deployment_ready'] is False
    assert by_name['msp']['deployment_ready'] is False

    for mode in modes:
        for field in (
            'description', 'tenant_isolation', 'persistence',
            'network_exposure', 'approvals',
        ):
            assert mode[field].strip()


def test_get_mode_and_validate_mode():
    mode = get_mode('local')

    assert isinstance(mode, ModeConfig)
    assert mode.name == 'local'
    assert mode['name'] == 'local'
    assert mode.to_dict() == next(item for item in list_modes() if item['name'] == 'local')

    mode.notes.append('mutable copy')
    assert 'mutable copy' not in get_mode('local').notes

    assert get_mode('missing') is None
    assert validate_mode('local') is True
    assert validate_mode('BYOC') is True
    assert validate_mode('missing') is False
    assert validate_mode(None) is False


def test_render_mode_includes_tenant_environment_flags_and_gaps():
    rendered = render_mode('local', 'tenant-a')

    assert rendered['name'] == 'local'
    assert rendered['tenant'] == 'tenant-a'
    assert rendered['deployment_ready'] is True
    assert rendered['environment'] == EXPECTED_ENVIRONMENT
    assert isinstance(rendered['gaps'], list)
    assert rendered['gaps'] == []

    other = render_mode('local', 'tenant-b')
    assert other['tenant'] == 'tenant-b'
    assert 'tenant-b' not in json.dumps(rendered)

    rendered['notes'].append('mutable copy')
    assert 'mutable copy' not in get_mode('local').notes


@pytest.mark.parametrize('name, keyword', [
    ('byoc', 'template only'),
    ('msp', 'template only'),
    ('hosted', 'roadmap only'),
])
def test_non_ready_modes_are_explicit_about_gaps(name, keyword):
    rendered = render_mode(name, 'tenant-a')

    assert rendered['deployment_ready'] is False
    assert rendered['gaps']
    assert keyword in json.dumps(rendered).lower()

    serialized = json.dumps(rendered).lower()
    assert 'soc2' not in serialized
    assert 'signed release' not in serialized
    assert rendered['environment'] == EXPECTED_ENVIRONMENT


def test_render_mode_rejects_unknown_mode_or_blank_tenant():
    with pytest.raises(ValueError):
        render_mode('missing', 'tenant-a')
    with pytest.raises(ValueError):
        render_mode('local', '   ')
    with pytest.raises(ValueError):
        render_mode('local', None)
