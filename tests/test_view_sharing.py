"""Tests for tenant-scoped saved-view ownership and role-gated sharing."""

import copy

import pytest

from app import inventory, ownership, view_sharing


@pytest.fixture(autouse=True)
def clean_state():
    ownership.reset()
    view_sharing.reset()
    yield
    ownership.reset()
    view_sharing.reset()


def _seed():
    """Create views in two tenants without any explicit share metadata."""
    ownership.save_view('tenant-a', 'legacy', {'provider': 'AWS'}, 'legacy view')
    ownership.save_view('tenant-a', 'beta', {'region': 'ap-south-1'})
    ownership.save_view('tenant-b', 'legacy', {'provider': 'Azure'})


def _claim_and_make_private(name='legacy', owner='alice', role='operator'):
    ownership.save_view('tenant-a', name, {'provider': 'AWS'})
    view_sharing.claim_view('tenant-a', name, owner, role)
    view_sharing.share_view('tenant-a', name, 'private', subject=owner, role=role)


# ---------------------------------------------------------------------------
# Defaults and access
# ---------------------------------------------------------------------------

def test_default_metadata_preserves_tenant_visibility():
    _seed()

    result = view_sharing.access('tenant-a', 'legacy', 'bob', 'viewer')
    anonymous = view_sharing.access('tenant-a', 'legacy')

    assert result == {
        'tenant': 'tenant-a',
        'name': 'legacy',
        'owner': '',
        'visibility': 'tenant',
        'shared_with': [],
        'can_read': True,
        'can_write': True,
        'read_only': True,
    }
    assert anonymous['can_read'] is True
    assert anonymous['can_write'] is True
    assert view_sharing.SHARES == {}


def test_access_unknown_view_raises_404():
    _seed()

    for tenant, name in (('tenant-a', 'missing'), ('tenant-b', 'beta')):
        with pytest.raises(view_sharing.SharingError) as exc:
            view_sharing.access(tenant, name, 'alice', 'admin')

        assert exc.value.status == 404


def test_sharing_error_has_integer_status():
    error = view_sharing.SharingError('nope')
    assert error.status == 400
    assert isinstance(error.status, int)
    assert str(error) == 'nope'
    assert view_sharing.SharingError('forbidden', 403).status == 403
    assert view_sharing.SharingError('conflict', 409).status == 409
    assert view_sharing.SharingError('missing', 404).status == 404


# ---------------------------------------------------------------------------
# Read rules
# ---------------------------------------------------------------------------

def test_private_view_is_readable_by_owner_and_not_by_other_subject():
    _claim_and_make_private(role='admin')

    assert view_sharing.access('tenant-a', 'legacy', 'alice', 'viewer')['can_read'] is True
    denied = view_sharing.access('tenant-a', 'legacy', 'bob', 'operator')
    assert denied['can_read'] is False
    assert denied['can_write'] is False
    assert denied['visibility'] == 'private'


def test_shared_view_is_readable_by_listed_roles_only():
    _seed()
    view_sharing.claim_view('tenant-a', 'legacy', 'alice', 'operator')
    view_sharing.share_view(
        'tenant-a', 'legacy', 'shared', ['operator'], subject='alice', role='operator',
    )

    assert view_sharing.access('tenant-a', 'legacy', 'carol', 'viewer')['can_read'] is False
    assert view_sharing.access('tenant-a', 'legacy', 'carol', 'operator')['can_read'] is True
    assert view_sharing.access('tenant-a', 'legacy', 'carol', 'auditor')['can_read'] is False
    assert view_sharing.access('tenant-a', 'legacy', 'alice', 'viewer')['can_read'] is True
    assert view_sharing.access('tenant-a', 'legacy', 'root', 'admin')['can_read'] is True


def test_shared_with_roles_are_sorted_and_deduped():
    _seed()
    result = view_sharing.share_view(
        'tenant-a', 'legacy', 'shared', ['viewer', 'admin', 'viewer', 'operator'],
        subject='alice', role='operator',
    )

    assert result['shared_with'] == ['admin', 'operator', 'viewer']
    assert view_sharing.access('tenant-a', 'legacy')['shared_with'] == [
        'admin', 'operator', 'viewer',
    ]


def test_admin_can_read_and_write_any_view():
    _claim_and_make_private()

    result = view_sharing.access('tenant-a', 'legacy', 'root', 'admin')

    assert result['can_read'] is True
    assert result['can_write'] is True
    assert view_sharing.ensure_read('tenant-a', 'legacy', 'root', 'admin')['name'] == 'legacy'
    assert view_sharing.ensure_write('tenant-a', 'legacy', 'root', 'admin')['name'] == 'legacy'


# ---------------------------------------------------------------------------
# Write rules
# ---------------------------------------------------------------------------

def test_unclaimed_view_is_writable_by_any_subject():
    _seed()

    result = view_sharing.share_view('tenant-a', 'legacy', 'private', subject='bob', role='viewer')

    assert result['can_write'] is True
    assert result['owner'] == ''
    assert view_sharing.access('tenant-a', 'legacy', 'carol', 'viewer')['can_write'] is True


def test_owner_can_write_and_other_subject_cannot():
    _claim_and_make_private()

    assert view_sharing.access('tenant-a', 'legacy', 'alice', 'viewer')['can_write'] is True
    assert view_sharing.access('tenant-a', 'legacy', 'bob', 'auditor')['can_write'] is False
    assert view_sharing.ensure_write('tenant-a', 'legacy', 'alice', 'viewer')['name'] == 'legacy'
    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.ensure_write('tenant-a', 'legacy', 'bob', 'operator')

    assert exc.value.status == 403


@pytest.mark.parametrize('operation', ['ensure_read', 'ensure_write'])
def test_ensure_operations_reject_unreadable_private_view(operation):
    _claim_and_make_private()

    with pytest.raises(view_sharing.SharingError) as exc:
        getattr(view_sharing, operation)('tenant-a', 'legacy', 'bob', 'viewer')

    assert exc.value.status == 403


@pytest.mark.parametrize('operation', ['access', 'ensure_read', 'ensure_write', 'claim_view'])
def test_operations_reject_unknown_view_with_404(operation):
    with pytest.raises(view_sharing.SharingError) as exc:
        getattr(view_sharing, operation)('tenant-a', 'missing', 'alice', 'viewer')

    assert exc.value.status == 404


def test_share_view_unknown_view_raises_404():
    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.share_view('tenant-a', 'missing', 'tenant', subject='alice', role='admin')

    assert exc.value.status == 404


def test_share_view_requires_write_access():
    _claim_and_make_private()

    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.share_view('tenant-a', 'legacy', 'tenant', subject='bob', role='operator')

    assert exc.value.status == 403
    assert view_sharing.access('tenant-a', 'legacy')['visibility'] == 'private'


# ---------------------------------------------------------------------------
# Visible views
# ---------------------------------------------------------------------------

def test_visible_views_filters_private_views_and_adds_metadata():
    _seed()
    view_sharing.claim_view('tenant-a', 'legacy', 'alice', 'operator')
    view_sharing.share_view('tenant-a', 'legacy', 'private', subject='alice', role='operator')

    for_subject = view_sharing.visible_views('tenant-a', 'alice', 'viewer')
    for_other = view_sharing.visible_views('tenant-a', 'bob', 'operator')

    assert [item['name'] for item in for_subject] == ['beta', 'legacy']
    assert [item['name'] for item in for_other] == ['beta']
    legacy = for_subject[-1]
    assert legacy['owner'] == 'alice'
    assert legacy['visibility'] == 'private'
    assert legacy['shared_with'] == []
    assert legacy['can_write'] is True
    assert legacy['description'] == 'legacy view'
    assert for_other[0]['can_write'] is True
    assert [item['name'] for item in view_sharing.visible_views('tenant-a', 'root', 'admin')] == [
        'beta', 'legacy',
    ]


def test_visible_views_are_sorted_and_detached_from_store():
    _seed()
    ownership.save_view('tenant-a', 'alpha', {'state': 'running'})
    ownership.save_view('tenant-a', 'zeta', {'type': 'Database'})
    view_sharing.share_view(
        'tenant-a', 'beta', 'shared', ['auditor'], subject='alice', role='operator',
    )

    result = view_sharing.visible_views('tenant-a', 'bob', 'auditor')

    assert [item['name'] for item in result] == ['alpha', 'beta', 'legacy', 'zeta']
    result[0]['filters']['state'] = 'stopped'
    result[1]['shared_with'].append('admin')
    assert ownership.list_views('tenant-a')[0]['filters'] == {'state': 'running'}
    assert view_sharing.access('tenant-a', 'beta')['shared_with'] == ['auditor']

    info = view_sharing.access('tenant-a', 'beta', 'bob', 'auditor')
    info['owner'] = 'hacked'
    info['visibility'] = 'public'
    info['shared_with'].append('admin')
    stored = view_sharing.SHARES['tenant-a']['beta']
    assert stored['owner'] == ''
    assert stored['visibility'] == 'shared'
    assert stored['shared_with'] == ['auditor']


def test_visible_views_are_tenant_isolated():
    _seed()
    view_sharing.share_view(
        'tenant-b', 'legacy', 'private', owner='owner-b', subject='root', role='admin',
    )

    assert view_sharing.visible_views('tenant-a', 'stranger', 'viewer')[0]['owner'] == ''
    assert view_sharing.visible_views('tenant-b', 'owner-b', 'viewer')[0]['owner'] == 'owner-b'
    assert view_sharing.visible_views('tenant-b', 'stranger', 'viewer') == []
    assert [item['name'] for item in view_sharing.visible_views('tenant-b', 'root', 'admin')] == [
        'legacy',
    ]
    assert view_sharing.visible_views('missing', 'alice', 'admin') == []


# ---------------------------------------------------------------------------
# ensure_read return values
# ---------------------------------------------------------------------------

def test_ensure_read_returns_detached_plain_view_dict():
    _seed()

    result = view_sharing.ensure_read('tenant-a', 'legacy', 'bob', 'viewer')

    assert result == ownership.get_view('tenant-a', 'legacy').to_dict()
    assert 'owner' not in result
    assert 'shared_with' not in result
    result['filters']['provider'] = 'GCP'
    result['name'] = 'changed'
    assert ownership.get_view('tenant-a', 'legacy').filters == {'provider': 'AWS'}
    assert ownership.get_view('tenant-a', 'changed') is None


# ---------------------------------------------------------------------------
# Claim
# ---------------------------------------------------------------------------

def test_claim_unclaimed_view_sets_owner_and_preserves_metadata():
    _seed()
    view_sharing.share_view(
        'tenant-a', 'legacy', 'shared', ['auditor'], subject='alice', role='operator',
    )

    result = view_sharing.claim_view('tenant-a', 'legacy', 'alice', 'viewer')

    assert result['owner'] == 'alice'
    assert result['visibility'] == 'shared'
    assert result['shared_with'] == ['auditor']
    assert result['can_read'] is True
    assert result['can_write'] is True

    again = view_sharing.claim_view('tenant-a', 'legacy', 'alice', 'viewer')
    assert again == result


def test_claim_conflict_for_other_owner_raises_409():
    _claim_and_make_private()

    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.claim_view('tenant-a', 'legacy', 'bob', 'operator')

    assert exc.value.status == 409
    assert view_sharing.access('tenant-a', 'legacy')['owner'] == 'alice'


def test_admin_can_take_over_owned_view():
    _claim_and_make_private()

    result = view_sharing.claim_view('tenant-a', 'legacy', 'root', 'admin')

    assert result['owner'] == 'root'
    assert result['visibility'] == 'private'
    assert view_sharing.access('tenant-a', 'legacy', 'alice', 'operator')['can_write'] is False


def test_claim_requires_non_empty_subject():
    _seed()

    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.claim_view('tenant-a', 'legacy', '   ', 'admin')

    assert exc.value.status == 400
    assert view_sharing.access('tenant-a', 'legacy')['owner'] == ''


# ---------------------------------------------------------------------------
# Share validation
# ---------------------------------------------------------------------------

def test_share_view_sets_private_visibility_for_owner():
    _seed()
    view_sharing.claim_view('tenant-a', 'legacy', 'alice', 'operator')

    result = view_sharing.share_view('tenant-a', 'legacy', 'private', subject='alice', role='operator')

    assert result['visibility'] == 'private'
    assert view_sharing.access('tenant-a', 'legacy', 'bob', 'viewer')['can_read'] is False


def test_share_view_rejects_unknown_visibility():
    _seed()
    before = view_sharing.access('tenant-a', 'legacy')

    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.share_view('tenant-a', 'legacy', 'public', subject='alice', role='admin')

    assert exc.value.status == 400
    assert view_sharing.access('tenant-a', 'legacy') == before


@pytest.mark.parametrize('roles', [['editor'], ['viewer', 'owner'], 'viewer'])
def test_share_view_rejects_unknown_roles(roles):
    _seed()
    before = view_sharing.access('tenant-a', 'legacy')

    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.share_view('tenant-a', 'legacy', 'shared', roles, subject='alice', role='admin')

    assert exc.value.status == 400
    assert view_sharing.access('tenant-a', 'legacy') == before


def test_shared_visibility_requires_at_least_one_role():
    _seed()
    before = view_sharing.access('tenant-a', 'legacy')

    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.share_view('tenant-a', 'legacy', 'shared', [], subject='alice', role='admin')

    assert exc.value.status == 400
    assert view_sharing.access('tenant-a', 'legacy') == before


def test_private_and_tenant_visibility_clear_shared_roles():
    _seed()
    view_sharing.share_view('tenant-a', 'legacy', 'shared', ['viewer'], subject='alice')
    assert view_sharing.access('tenant-a', 'legacy')['shared_with'] == ['viewer']

    private = view_sharing.share_view('tenant-a', 'legacy', 'private', subject='alice')
    assert private['shared_with'] == []
    tenant = view_sharing.share_view(
        'tenant-a', 'legacy', 'tenant', ['operator'], subject='alice',
    )
    assert tenant['visibility'] == 'tenant'
    assert tenant['shared_with'] == []


def test_owner_change_requires_admin():
    _claim_and_make_private()

    with pytest.raises(view_sharing.SharingError) as exc:
        view_sharing.share_view(
            'tenant-a', 'legacy', 'tenant', owner='bob', subject='alice', role='operator',
        )

    assert exc.value.status == 403
    assert view_sharing.access('tenant-a', 'legacy')['owner'] == 'alice'
    assert view_sharing.access('tenant-a', 'legacy')['visibility'] == 'private'


def test_admin_can_change_owner_via_share_view():
    _claim_and_make_private()

    result = view_sharing.share_view(
        'tenant-a', 'legacy', 'private', owner='bob', subject='root', role='admin',
    )

    assert result['owner'] == 'bob'
    assert view_sharing.access('tenant-a', 'legacy', 'bob', 'viewer')['can_write'] is True
    assert view_sharing.access('tenant-a', 'legacy', 'alice', 'operator')['can_read'] is False


def test_share_view_rejects_invalid_owner():
    _seed()

    for owner in ('', '   ', 42):
        with pytest.raises(view_sharing.SharingError) as exc:
            view_sharing.share_view(
                'tenant-a', 'legacy', 'tenant', owner=owner, subject='root', role='admin',
            )
        assert exc.value.status == 400
    assert view_sharing.access('tenant-a', 'legacy')['owner'] == ''


# ---------------------------------------------------------------------------
# Detachment, no execution, reset
# ---------------------------------------------------------------------------

def test_sharing_never_executes_views_or_mutates_stores(monkeypatch):
    def no_run(*args, **kwargs):
        raise AssertionError('view_sharing must not execute saved views')

    monkeypatch.setattr(ownership, 'run_view', no_run)
    _seed()
    views_before = copy.deepcopy(ownership.view_store)
    inventory_before = copy.deepcopy(inventory._cache)

    view_sharing.claim_view('tenant-a', 'legacy', 'alice', 'operator')
    view_sharing.share_view('tenant-a', 'legacy', 'shared', ['auditor'], subject='alice')
    view_sharing.visible_views('tenant-a', 'bob', 'auditor')
    view_sharing.ensure_read('tenant-a', 'legacy', 'bob', 'auditor')

    assert ownership.view_store == views_before
    assert inventory._cache == inventory_before
    assert not hasattr(view_sharing, 'run_view')


def test_reset_clears_shares_and_restores_tenant_default():
    _seed()
    view_sharing.claim_view('tenant-a', 'legacy', 'alice', 'operator')
    view_sharing.share_view('tenant-a', 'legacy', 'private', subject='alice', role='operator')
    assert view_sharing.SHARES

    view_sharing.reset()

    assert view_sharing.SHARES == {}
    assert view_sharing.access('tenant-a', 'legacy', 'bob', 'viewer')['visibility'] == 'tenant'
    assert len(ownership.list_views('tenant-a')) == 2
