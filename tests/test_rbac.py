"""Unit tests for centralized view, share and bundle RBAC decisions."""

import pytest

from app import auth, rbac


def principal(role='viewer', tenant='acme', subject='alice'):
    return auth.Principal(subject, role, tenant, auth.ROLE_PERMISSIONS[role])


def test_policies_describe_required_permissions():
    policies = rbac.policies()
    assert set(policies['policies']) == {
        'view:read', 'view:share', 'bundle:evaluate', 'bundle:apply',
        'tenant:manage', 'identity:provision',
    }
    assert policies['read_only'] is True


def test_view_read_honours_owner_tenant_visibility_and_explicit_shares():
    metadata = {'tenant': 'acme', 'owner': 'bob', 'visibility': 'tenant'}
    assert rbac.decision(principal(), 'view', 'read', metadata)['allowed'] is True
    private = dict(metadata, visibility='private')
    assert rbac.decision(principal(), 'view', 'read', private)['allowed'] is False
    assert rbac.decision(principal(subject='bob'), 'view', 'read', private)['allowed'] is True
    shared = dict(private, shared_with=['viewer'])
    assert rbac.decision(principal(), 'view', 'read', shared)['allowed'] is True
    assert rbac.decision(principal(), 'view', 'read', dict(metadata, tenant='other'))['allowed'] is False


def test_view_share_requires_operator_or_owner():
    metadata = {'tenant': 'acme', 'owner': 'alice'}
    assert rbac.decision(principal('viewer'), 'view', 'share', metadata)['allowed'] is False
    assert rbac.decision(principal('operator'), 'view', 'share', metadata)['allowed'] is True
    assert rbac.decision(
        principal('operator'), 'view', 'share', dict(metadata, owner='bob')
    )['allowed'] is False
    assert rbac.decision(
        principal('admin'), 'view', 'share', dict(metadata, owner='bob')
    )['allowed'] is True


def test_bundle_gates_and_admin_only_operations():
    assert rbac.decision(principal(), 'bundle', 'evaluate', {})['allowed'] is True
    assert rbac.decision(
        principal(), 'bundle', 'evaluate', {'quarantined': True}
    )['allowed'] is False
    assert rbac.decision(principal(), 'bundle', 'apply', {})['allowed'] is False
    assert rbac.decision(principal('operator'), 'bundle', 'apply', {})['allowed'] is True
    assert rbac.decision(
        principal('operator'), 'bundle', 'apply',
        {'require_attested': True, 'tier': 'community'},
    )['allowed'] is False
    assert rbac.decision(
        principal('operator'), 'bundle', 'apply',
        {'require_attested': True, 'tier': 'attested'},
    )['allowed'] is True
    assert rbac.decision(principal('admin'), 'tenant', 'manage')['allowed'] is True
    assert rbac.decision(principal('operator'), 'tenant', 'manage')['allowed'] is False


def test_unknown_policy_and_enforcement():
    result = rbac.decision(principal(), 'mystery', 'run')
    assert result['allowed'] is False
    with pytest.raises(rbac.RbacError):
        rbac.enforce(principal(), 'tenant', 'manage')
    assert rbac.enforce(principal('admin'), 'tenant', 'manage')['allowed'] is True
