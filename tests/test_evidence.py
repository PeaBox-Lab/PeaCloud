"""Tests for deterministic, offline governance evidence packs."""

import copy
import hashlib
import hmac
import importlib
import json
from types import SimpleNamespace

import pytest

from app import audit_chain, cost_proof, drift_rules, evidence, inventory, ownership
from app import policy_bundles, snapshots
from app.evidence import (
    APPROVAL_ENV,
    FORMAT,
    SECTIONS,
    EvidenceError,
    _canonical,
    build_evidence_pack,
    export_evidence_pack,
    reset,
    verify_evidence_pack,
)


class _BadStr:
    def __str__(self):
        raise RuntimeError('cannot stringify')


@pytest.fixture(autouse=True)
def isolated_evidence_state(monkeypatch):
    """Reset every contributing module and keep attestation env state local."""

    module_names = (
        'app.attestation',
        'app.policy_bundles',
        'app.drift_rules',
        'app.snapshots',
        'app.ownership',
        'app.audit_chain',
    )
    env_names = (
        APPROVAL_ENV,
        'PEACLOUD_REQUIRE_ATTESTED_BUNDLES',
        'PEACLOUD_AUDIT_CHAIN_FILE',
        'PEACLOUD_SNAPSHOT_FILE',
        'PEACLOUD_DRIFT_RULES',
    )
    for name in env_names:
        monkeypatch.delenv(name, raising=False)

    def _reset_modules():
        evidence.reset()
        for module_name in module_names:
            try:
                module = importlib.import_module(module_name)
            except ModuleNotFoundError:
                # attestation may not ship in every deployment; evidence does
                # not depend on it and reuses the approval secret directly.
                continue
            cleaner = getattr(module, 'reset', None)
            if callable(cleaner):
                cleaner()

    _reset_modules()
    yield
    _reset_modules()


def _expected_hash(fmt, tenant, sections):
    payload = {'format': fmt, 'tenant': tenant, 'sections': sections}
    return hashlib.sha256(evidence._canonical(payload).encode('utf-8')).hexdigest()


_DEFAULT_SECTIONS = {
    'audit_chain': {'version': 1, 'entries': []},
    'policy_bundles': {'bundles': [{'name': 'baseline-v1', 'rules': []}]},
    'drift_rules': [{'name': 'rule-a', 'enabled': True}],
    'snapshots': {'snapshots': [{'id': 'snap-1'}], 'diff': {'added': []}},
    'drift_check': {'findings': [], 'summary': {'findings': 0}},
    'ownership': {'owners': {}, 'summary': {'total_resources': 0}},
    'cost_proof': {'reconciliations': [], 'previews': [], 'case_studies': []},
}


def _patch_upstream(monkeypatch, overrides=None):
    """Replace every upstream collector with deterministic, deep-copied stubs."""

    values = copy.deepcopy(_DEFAULT_SECTIONS)
    for name, value in (overrides or {}).items():
        values[name] = copy.deepcopy(value)
    calls = []

    bundle_specs = values['policy_bundles']['bundles']
    bundle_list = [{'name': item['name']} for item in bundle_specs]
    bundle_exports = {item['name']: copy.deepcopy(item) for item in bundle_specs}

    def fake_export_chain(tenant):
        calls.append(('audit_chain', tenant))
        return copy.deepcopy(values['audit_chain'])

    def fake_list_bundles():
        calls.append(('list_bundles', None))
        return copy.deepcopy(bundle_list)

    def fake_export_bundle(name):
        calls.append(('export_bundle', name))
        return copy.deepcopy(bundle_exports[name])

    def fake_list_rules():
        calls.append(('drift_rules', None))
        return copy.deepcopy(values['drift_rules'])

    def fake_list_snapshots(tenant):
        calls.append(('list_snapshots', tenant))
        return copy.deepcopy(values['snapshots']['snapshots'])

    def fake_diff_latest(tenant):
        calls.append(('diff_latest', tenant))
        return copy.deepcopy(values['snapshots']['diff'])

    def fake_run_drift_check(tenant):
        calls.append(('drift_check', tenant))
        return copy.deepcopy(values['drift_check'])

    def fake_ownership_map(tenant):
        calls.append(('ownership', tenant))
        return copy.deepcopy(values['ownership'])

    def fake_cost_proof(tenant):
        calls.append(('cost_proof', tenant))
        return copy.deepcopy(values['cost_proof'])

    monkeypatch.setattr(cost_proof, 'evidence_snapshot', fake_cost_proof)
    monkeypatch.setattr(audit_chain, 'export_chain', fake_export_chain)
    monkeypatch.setattr(policy_bundles, 'list_bundles', fake_list_bundles)
    monkeypatch.setattr(policy_bundles, 'export_bundle', fake_export_bundle)
    monkeypatch.setattr(drift_rules.drift_rule_registry, 'list_rules', fake_list_rules)
    monkeypatch.setattr(snapshots, 'list_snapshots', fake_list_snapshots)
    monkeypatch.setattr(snapshots, 'diff_latest', fake_diff_latest)
    monkeypatch.setattr(drift_rules, 'run_drift_check', fake_run_drift_check)
    monkeypatch.setattr(ownership, 'ownership_map', fake_ownership_map)
    return values, calls


def _boom(message='boom'):
    raise RuntimeError(message)


def _patch_tenant_aware_upstream(monkeypatch):
    """Stubs whose tenant-scoped sections echo the tenant they were given."""

    calls = []

    def chain(tenant):
        calls.append(('audit_chain', tenant))
        return {'tenant': tenant, 'entries': []}

    def bundles():
        calls.append(('policy_bundles', None))
        return [{'name': 'baseline-v1'}]

    def bundle(name):
        calls.append(('export_bundle', name))
        return {'name': name, 'rules': []}

    def rules():
        calls.append(('drift_rules', None))
        return [{'name': 'rule-a'}]

    def snaps(tenant):
        calls.append(('list_snapshots', tenant))
        return [{'id': f'{tenant}-snap'}]

    def diff(tenant):
        calls.append(('diff_latest', tenant))
        return {'tenant': tenant, 'added': []}

    def drift(tenant):
        calls.append(('drift_check', tenant))
        return {'tenant': tenant, 'findings': []}

    def own(tenant):
        calls.append(('ownership', tenant))
        return {'tenant': tenant, 'owners': {}}

    def proof(tenant):
        calls.append(('cost_proof', tenant))
        return {'tenant': tenant, 'case_studies': []}

    monkeypatch.setattr(cost_proof, 'evidence_snapshot', proof)
    monkeypatch.setattr(audit_chain, 'export_chain', chain)
    monkeypatch.setattr(policy_bundles, 'list_bundles', bundles)
    monkeypatch.setattr(policy_bundles, 'export_bundle', bundle)
    monkeypatch.setattr(drift_rules.drift_rule_registry, 'list_rules', rules)
    monkeypatch.setattr(snapshots, 'list_snapshots', snaps)
    monkeypatch.setattr(snapshots, 'diff_latest', diff)
    monkeypatch.setattr(drift_rules, 'run_drift_check', drift)
    monkeypatch.setattr(ownership, 'ownership_map', own)
    return calls


# ---------------------------------------------------------------------------
# Constants and canonical form
# ---------------------------------------------------------------------------

def test_constants_and_canonical_json():
    assert FORMAT == 'peacloud-evidence-pack-v1'
    assert APPROVAL_ENV == 'PEACLOUD_APPROVAL_SECRET'
    assert set(SECTIONS) == {
        'audit_chain', 'policy_bundles', 'drift_rules',
        'snapshots', 'drift_check', 'ownership', 'cost_proof',
    }
    assert issubclass(EvidenceError, Exception)
    assert _canonical({'b': 1, 'a': {'d': 2, 'c': 3}}) == (
        '{"a":{"c":3,"d":2},"b":1}'
    )

    class Opaque:
        def __str__(self):
            return 'opaque'

    assert _canonical({'x': Opaque()}) == '{"x":"opaque"}'


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------

def test_default_build_has_every_section_and_metadata():
    pack = build_evidence_pack('acme')

    assert pack['format'] == FORMAT
    assert pack['tenant'] == 'acme'
    assert isinstance(pack['generated_at'], (int, float))
    assert set(pack['sections']) == set(SECTIONS)
    assert pack['read_only'] is True
    assert len(pack['content_hash']) == 64
    assert pack['content_hash'] == _expected_hash(FORMAT, 'acme', pack['sections'])
    # The whole pack must be JSON-ready.
    assert json.loads(json.dumps(pack))['format'] == FORMAT


def test_include_selects_only_requested_sections_in_order(monkeypatch):
    _, calls = _patch_upstream(monkeypatch)

    pack = build_evidence_pack('acme', include=['drift_check', 'ownership'])

    assert list(pack['sections']) == ['drift_check', 'ownership']
    assert calls == [('drift_check', 'acme'), ('ownership', 'acme')]
    assert pack['content_hash'] == _expected_hash(FORMAT, 'acme', pack['sections'])


def test_include_duplicates_are_collapsed_and_tenant_is_passed(monkeypatch):
    _, calls = _patch_upstream(monkeypatch)

    pack = build_evidence_pack(
        'acme',
        include=['ownership', 'audit_chain', 'ownership'],
    )

    assert list(pack['sections']) == ['ownership', 'audit_chain']
    assert calls == [('ownership', 'acme'), ('audit_chain', 'acme')]


def test_invalid_tenant_and_include_raise_evidence_error(monkeypatch):
    _, calls = _patch_upstream(monkeypatch)

    with pytest.raises(EvidenceError, match='tenant'):
        build_evidence_pack('   ')
    with pytest.raises(EvidenceError, match='tenant'):
        build_evidence_pack(None)
    with pytest.raises(EvidenceError, match='section'):
        build_evidence_pack('acme', include=['not-a-section'])
    with pytest.raises(EvidenceError, match='include'):
        build_evidence_pack('acme', include='ownership')
    assert calls == []


def test_failing_section_raises_error_naming_the_section(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    monkeypatch.setattr(snapshots, 'diff_latest', lambda tenant: _boom('storage broke'))

    with pytest.raises(EvidenceError, match='snapshots'):
        build_evidence_pack('acme')


def test_sections_are_detached_from_upstream_objects(monkeypatch):
    audit_obj = {'tenant': 'acme', 'entries': []}
    bundle_obj = {'name': 'baseline-v1', 'rules': []}
    rules_obj = [{'name': 'rule-a', 'condition': {}}]
    snapshots_obj = {'snapshots': [{'id': 'snap-1'}], 'diff': {'added': []}}
    drift_obj = {'findings': []}
    ownership_obj = {'owners': {}}

    monkeypatch.setattr(audit_chain, 'export_chain', lambda tenant: audit_obj)
    monkeypatch.setattr(policy_bundles, 'list_bundles', lambda: [{'name': 'baseline-v1'}])
    monkeypatch.setattr(policy_bundles, 'export_bundle', lambda name: bundle_obj)
    monkeypatch.setattr(drift_rules.drift_rule_registry, 'list_rules', lambda: rules_obj)
    monkeypatch.setattr(snapshots, 'list_snapshots', lambda tenant: snapshots_obj['snapshots'])
    monkeypatch.setattr(snapshots, 'diff_latest', lambda tenant: snapshots_obj['diff'])
    monkeypatch.setattr(drift_rules, 'run_drift_check', lambda tenant: drift_obj)
    monkeypatch.setattr(ownership, 'ownership_map', lambda tenant: ownership_obj)

    pack = build_evidence_pack('acme')

    pack['sections']['audit_chain']['entries'].append({'id': 'pack-only'})
    pack['sections']['policy_bundles']['bundles'][0]['rules'].append('pack-only')
    pack['sections']['drift_rules'][0]['condition']['pack'] = True
    pack['sections']['snapshots']['snapshots'][0]['id'] = 'pack-only'
    pack['sections']['snapshots']['diff']['added'].append('pack-only')
    pack['sections']['drift_check']['findings'].append('pack-only')
    pack['sections']['ownership']['owners']['pack'] = {}

    assert audit_obj == {'tenant': 'acme', 'entries': []}
    assert bundle_obj == {'name': 'baseline-v1', 'rules': []}
    assert rules_obj == [{'name': 'rule-a', 'condition': {}}]
    assert snapshots_obj == {'snapshots': [{'id': 'snap-1'}], 'diff': {'added': []}}
    assert drift_obj == {'findings': []}
    assert ownership_obj == {'owners': {}}

    audit_obj['entries'].append({'id': 'upstream-only'})
    bundle_obj['rules'].append('upstream-only')
    rules_obj[0]['condition']['upstream'] = True
    snapshots_obj['snapshots'][0]['id'] = 'upstream-only'
    snapshots_obj['diff']['added'].append('upstream-only')
    drift_obj['findings'].append('upstream-only')
    ownership_obj['owners']['upstream'] = {}

    assert pack['sections']['audit_chain']['entries'] == [{'id': 'pack-only'}]
    assert pack['sections']['policy_bundles']['bundles'][0]['rules'] == ['pack-only']
    assert pack['sections']['drift_rules'][0]['condition'] == {'pack': True}
    assert pack['sections']['snapshots']['snapshots'] == [{'id': 'pack-only'}]
    assert pack['sections']['snapshots']['diff']['added'] == ['pack-only']
    assert pack['sections']['drift_check']['findings'] == ['pack-only']
    assert pack['sections']['ownership']['owners'] == {'pack': {}}


def test_tenant_scope_is_preserved_across_builds(monkeypatch):
    calls = _patch_tenant_aware_upstream(monkeypatch)

    acme = build_evidence_pack('acme')
    bravo = build_evidence_pack('bravo')

    assert acme['tenant'] == 'acme'
    assert bravo['tenant'] == 'bravo'
    for name in ('audit_chain', 'drift_check', 'ownership'):
        assert acme['sections'][name]['tenant'] == 'acme'
        assert bravo['sections'][name]['tenant'] == 'bravo'
    assert acme['sections']['snapshots']['diff']['tenant'] == 'acme'
    assert bravo['sections']['snapshots']['diff']['tenant'] == 'bravo'
    assert acme['sections']['snapshots']['snapshots'] == [{'id': 'acme-snap'}]
    assert bravo['sections']['snapshots']['snapshots'] == [{'id': 'bravo-snap'}]
    assert acme['content_hash'] != bravo['content_hash']
    assert ('audit_chain', 'acme') in calls
    assert ('audit_chain', 'bravo') in calls
    tenant_labels = {
        'audit_chain', 'list_snapshots', 'diff_latest', 'drift_check', 'ownership',
    }
    assert all(
        tenant in ('acme', 'bravo')
        for label, tenant in calls
        if label in tenant_labels
    )


def test_content_hash_is_stable_and_excludes_generated_at(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    moments = iter([100.0, 200.0])
    monkeypatch.setattr(evidence, 'time', SimpleNamespace(time=lambda: next(moments)))

    first = build_evidence_pack('acme')
    second = build_evidence_pack('acme')

    assert first['generated_at'] == 100.0
    assert second['generated_at'] == 200.0
    assert first['sections'] == second['sections']
    assert first['content_hash'] == second['content_hash']
    assert first['content_hash'] == _expected_hash(FORMAT, 'acme', first['sections'])
    inflated = evidence._canonical({
        'format': FORMAT,
        'tenant': 'acme',
        'sections': first['sections'],
        'generated_at': first['generated_at'],
    })
    assert first['content_hash'] != hashlib.sha256(inflated.encode('utf-8')).hexdigest()


def test_content_hash_changes_when_a_section_changes(monkeypatch):
    values, _ = _patch_upstream(monkeypatch)

    first = build_evidence_pack('acme')
    values['drift_check']['findings'].append({'id': 'new-finding'})
    second = build_evidence_pack('acme')

    assert second['content_hash'] != first['content_hash']


# ---------------------------------------------------------------------------
# Attestation
# ---------------------------------------------------------------------------

def test_attested_pack_when_secret_is_configured(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    secret = 'unit-test-secret'
    monkeypatch.setenv(APPROVAL_ENV, secret)

    pack = build_evidence_pack('acme')
    attestation = pack['attestation']

    assert attestation['tier'] == 'attested'
    assert attestation['method'] == 'hmac-sha256'
    assert attestation['issuer'] == 'local-evidence'
    assert attestation['expires_at'] is None
    expected = hmac.new(
        secret.encode('utf-8'),
        evidence._canonical({
            'format': FORMAT,
            'tenant': 'acme',
            'content_hash': pack['content_hash'],
        }).encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()
    assert attestation['signature'] == expected
    assert len(attestation['signature']) == 64


@pytest.mark.parametrize('secret', [None, '', '   '])
def test_unattested_pack_when_secret_is_missing(monkeypatch, secret):
    _, _ = _patch_upstream(monkeypatch)
    if secret is None:
        monkeypatch.delenv(APPROVAL_ENV, raising=False)
    else:
        monkeypatch.setenv(APPROVAL_ENV, secret)

    pack = build_evidence_pack('acme')

    assert pack['attestation'] == {
        'tier': 'unattested',
        'method': None,
        'issuer': None,
        'signature': None,
        'expires_at': None,
    }


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def test_verify_accepts_attested_pack_without_mutating_it(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    monkeypatch.setenv(APPROVAL_ENV, 'unit-test-secret')
    pack = build_evidence_pack('acme')
    before = copy.deepcopy(pack)

    report = verify_evidence_pack(pack)

    assert report == {
        'valid': True,
        'format': FORMAT,
        'tenant': 'acme',
        'content_hash': pack['content_hash'],
        'tier': 'attested',
        'checks': {'format': True, 'content_hash': True, 'signature': True},
        'reason': '',
    }
    assert pack == before


def test_verify_accepts_unattested_pack(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    monkeypatch.delenv(APPROVAL_ENV, raising=False)
    pack = build_evidence_pack('acme')

    report = verify_evidence_pack(pack)

    assert report['valid'] is True
    assert report['tier'] == 'unattested'
    assert report['checks'] == {
        'format': True, 'content_hash': True, 'signature': True,
    }


def test_verify_rejects_tampered_section(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    monkeypatch.setenv(APPROVAL_ENV, 'unit-test-secret')
    pack = build_evidence_pack('acme')
    tampered = copy.deepcopy(pack)
    tampered['sections']['drift_check']['findings'].append({'id': 'forged'})

    report = verify_evidence_pack(tampered)

    assert report['valid'] is False
    assert report['checks']['content_hash'] is False
    assert 'content hash' in report['reason']


def test_verify_rejects_tampered_signature(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    monkeypatch.setenv(APPROVAL_ENV, 'unit-test-secret')
    pack = build_evidence_pack('acme')
    tampered = copy.deepcopy(pack)
    tampered['attestation']['signature'] = '0' * 64

    report = verify_evidence_pack(tampered)

    assert report['valid'] is False
    assert report['checks']['content_hash'] is True
    assert report['checks']['signature'] is False


def test_verify_rejects_attested_pack_when_secret_is_unavailable(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    monkeypatch.setenv(APPROVAL_ENV, 'unit-test-secret')
    pack = build_evidence_pack('acme')
    monkeypatch.delenv(APPROVAL_ENV, raising=False)

    report = verify_evidence_pack(pack)

    assert report['valid'] is False
    assert report['checks']['content_hash'] is True
    assert report['checks']['signature'] is False


@pytest.mark.parametrize('pack', [
    None,
    [],
    'not-a-pack',
    {},
    {
        'format': 'wrong', 'tenant': 'acme', 'sections': {},
        'content_hash': 'x', 'attestation': {'tier': 'unattested', 'signature': None},
    },
    {
        'format': FORMAT, 'tenant': '   ', 'sections': {},
        'content_hash': 'x', 'attestation': {'tier': 'unattested', 'signature': None},
    },
    {
        'format': FORMAT, 'tenant': 'acme', 'sections': {},
        'content_hash': 'x', 'attestation': {'tier': 'attested', 'signature': None},
    },
    {
        'format': FORMAT, 'tenant': 'acme', 'sections': {},
        'content_hash': 'x', 'attestation': 'broken',
    },
    {
        'format': FORMAT, 'tenant': 'acme', 'sections': {1: 'a', 'b': 'c'},
        'content_hash': 'x', 'attestation': {'tier': 'unattested', 'signature': None},
    },
    {
        'format': FORMAT, 'tenant': 'acme', 'sections': {'bad': _BadStr()},
        'content_hash': 'x', 'attestation': {'tier': 'unattested', 'signature': None},
    },
])
def test_verify_malformed_pack_never_raises(pack):
    report = verify_evidence_pack(pack)

    assert report['valid'] is False
    assert set(report) == {
        'valid', 'format', 'tenant', 'content_hash', 'tier', 'checks', 'reason',
    }
    assert set(report['checks']) == {'format', 'content_hash', 'signature'}
    assert report['reason']


def test_verify_never_calls_upstream_or_inventory_functions(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)
    monkeypatch.setenv(APPROVAL_ENV, 'unit-test-secret')
    pack = build_evidence_pack('acme')

    def forbidden(*args, **kwargs):
        raise AssertionError('verification must not call upstream state')

    targets = (
        (audit_chain, 'export_chain'),
        (policy_bundles, 'list_bundles'),
        (policy_bundles, 'export_bundle'),
        (snapshots, 'list_snapshots'),
        (snapshots, 'diff_latest'),
        (drift_rules, 'run_drift_check'),
        (ownership, 'ownership_map'),
        (ownership, 'cost_by_owner'),
        (inventory, 'resource_dicts'),
    )
    for module, name in targets:
        monkeypatch.setattr(module, name, forbidden)
    monkeypatch.setattr(drift_rules.drift_rule_registry, 'list_rules', forbidden)

    report = verify_evidence_pack(pack)

    assert report['valid'] is True


# ---------------------------------------------------------------------------
# Alias and reset
# ---------------------------------------------------------------------------

def test_export_alias_and_stateless_reset(monkeypatch):
    _, _ = _patch_upstream(monkeypatch)

    assert export_evidence_pack is build_evidence_pack
    assert reset() is None
    pack = export_evidence_pack('acme', include=['audit_chain'])
    assert list(pack['sections']) == ['audit_chain']
    assert pack['format'] == FORMAT
