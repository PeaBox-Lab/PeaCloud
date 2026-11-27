"""Unit tests for tenant lifecycle, export and disable/delete semantics."""

import pytest

from app import cost_proof, identity, tenants


@pytest.fixture
def tenant_env(monkeypatch, tmp_path):
    monkeypatch.setenv(tenants.STORE_ENV, str(tmp_path / 'tenants.json'))
    monkeypatch.setenv(identity.STORE_ENV, str(tmp_path / 'identity.json'))
    monkeypatch.setenv(cost_proof.STORE_ENV, str(tmp_path / 'cost-proof.json'))
    tenants.reset()
    identity.reset()
    cost_proof.reset()
    yield
    tenants.reset()
    identity.reset()
    cost_proof.reset()
    monkeypatch.delenv(tenants.STORE_ENV, raising=False)
    monkeypatch.delenv(identity.STORE_ENV, raising=False)
    monkeypatch.delenv(cost_proof.STORE_ENV, raising=False)


def test_create_list_and_lifecycle_state(tenant_env):
    created = tenants.create('acme', {'owner': 'platform'})
    assert created['status'] == tenants.ACTIVE
    assert [item['name'] for item in tenants.tenants()] == ['acme']
    assert tenants.get('acme')['metadata'] == {'owner': 'platform'}

    tenants.ensure_active('acme')
    tenants.set_state('acme', False)
    with pytest.raises(tenants.TenantError) as disabled:
        tenants.ensure_active('acme')
    assert disabled.value.status == 403
    tenants.set_state('acme', True)
    tenants.ensure_active('acme')
    assert tenants.get('acme')['status'] == tenants.ACTIVE


def test_unknown_tenants_stay_active_for_backward_compatibility(tenant_env):
    tenants.ensure_active('legacy-tenant')
    assert tenants.tenants() == []


def test_export_is_deterministic_and_archived(tenant_env):
    tenants.create('acme')
    first = tenants.archive_export('acme')
    second = tenants.archive_export('acme')
    assert first['content_hash'] == second['content_hash']
    assert first['tenant'] == 'acme'
    assert first['read_only'] is True
    assert first['cost_proof']['tenant'] == 'acme'
    assert first['identity']['tenant'] == 'acme'
    assert len(tenants.exports('acme')) == 2


def test_delete_requires_confirm_and_archives_before_purge(tenant_env):
    tenants.create('acme')
    identity.store.write('acme', 'users', [{'id': 'acme:alice', 'subject': 'alice'}])
    cost_proof._reconciliations['acme'] = [{'id': 'r1', 'created_at': 1.0}]

    with pytest.raises(tenants.TenantError):
        tenants.delete('acme')
    assert tenants.get('acme')['status'] == tenants.ACTIVE

    result = tenants.delete('acme', confirm=True)
    assert result['status'] == tenants.DELETED
    assert result['export']['tenant'] == 'acme'
    assert identity.users('acme') == []
    assert cost_proof.reconciliations('acme') == []
    assert tenants.get('acme')['status'] == tenants.DELETED
    assert len(tenants.exports('acme')) == 1
    with pytest.raises(tenants.TenantError):
        tenants.set_state('acme', True)
