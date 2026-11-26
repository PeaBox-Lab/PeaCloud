"""Tests for the narrow, ungated provider write transport (no cloud SDKs).

The hooks are replaced with fakes, so no SDK installation, credentials,
network access, background jobs or policy gates are involved. Gate enforcement
belongs to the parent apply module, not to these providers.
"""

from __future__ import annotations

import builtins
import json
from types import SimpleNamespace

import pytest

from app.providers import ProviderError, aws, azure, gcp, kubernetes


_HOOKS = (
    (aws, '_client_factory'),
    (azure, '_credential_factory'),
    (azure, '_client_factory'),
    (gcp, '_client_factory'),
    (kubernetes, '_api_factory'),
)


@pytest.fixture(autouse=True)
def restore_sdk_hooks():
    """Restore every SDK factory hook after each test, even on failure."""
    originals = [(module, name, getattr(module, name)) for module, name in _HOOKS]
    yield
    for module, name, original in originals:
        setattr(module, name, original)


@pytest.fixture
def policy_gates_off(monkeypatch):
    """Simulate a disabled env gate and forbid importing the approval pipeline."""
    monkeypatch.setenv('PEACLOUD_ALLOW_APPLY', 'false')
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == 'app.apply' or name.startswith('app.apply.'):
            pytest.fail('provider consulted the approval pipeline')
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', guarded_import)


# --------------------------------------------------------------------------- fakes


class _AwsClient:
    def __init__(self):
        self.calls = []

    def _record(self, method, kwargs):
        self.calls.append((method, kwargs))
        return {'unsupported': object()}

    def create_tags(self, **kwargs):
        return self._record('create_tags', kwargs)

    def start_instances(self, **kwargs):
        return self._record('start_instances', kwargs)

    def stop_instances(self, **kwargs):
        return self._record('stop_instances', kwargs)


@pytest.fixture
def aws_sdk(monkeypatch):
    client = _AwsClient()
    factory_calls = []

    def factory(service, region):
        factory_calls.append((service, region))
        return client

    monkeypatch.setattr(aws, '_client_factory', factory)
    return SimpleNamespace(client=client, factory_calls=factory_calls)


class _AzureVmOperations:
    def __init__(self):
        self.calls = []

    def begin_start(self, resource_group, vm_name):
        self.calls.append(('begin_start', resource_group, vm_name))
        return object()  # deliberately not JSON-safe: the result must not use it

    def begin_stop(self, resource_group, vm_name):
        self.calls.append(('begin_stop', resource_group, vm_name))
        return object()


@pytest.fixture
def azure_sdk(monkeypatch):
    vms = _AzureVmOperations()
    state = {'credentials': 0, 'clients': []}

    def credential_factory():
        state['credentials'] += 1
        return object()

    def client_factory(credential, subscription_id):
        state['clients'].append((credential, subscription_id))
        return SimpleNamespace(virtual_machines=vms)

    monkeypatch.setattr(azure, '_credential_factory', credential_factory)
    monkeypatch.setattr(azure, '_client_factory', client_factory)
    return SimpleNamespace(vms=vms, state=state)


class _GcpClient:
    def __init__(self):
        self.calls = []

    def start(self, **kwargs):
        self.calls.append(('start', kwargs))
        return object()

    def stop(self, **kwargs):
        self.calls.append(('stop', kwargs))
        return object()


@pytest.fixture
def gcp_sdk(monkeypatch):
    client = _GcpClient()
    factory_calls = []

    def factory():
        factory_calls.append('called')
        return client

    monkeypatch.setattr(gcp, '_client_factory', factory)
    return SimpleNamespace(client=client, factory_calls=factory_calls)


# --------------------------------------------------------------------------- constants


def test_aws_action_allowlists():
    assert aws.SUPPORTED_ACTIONS == ('tag_resource', 'start', 'stop')
    assert aws.REVERSIBLE_ACTIONS == ('start', 'stop', 'tag_resource')


def test_azure_action_allowlists():
    assert azure.SUPPORTED_ACTIONS == ('start', 'stop')
    assert azure.REVERSIBLE_ACTIONS == ('start', 'stop')
    assert 'tag_resource' not in azure.SUPPORTED_ACTIONS


def test_gcp_action_allowlists():
    assert gcp.SUPPORTED_ACTIONS == ('start', 'stop')
    assert gcp.REVERSIBLE_ACTIONS == ('start', 'stop')
    assert 'tag_resource' not in gcp.SUPPORTED_ACTIONS


def test_kubernetes_has_no_write_actions():
    assert kubernetes.SUPPORTED_ACTIONS == ()
    assert kubernetes.REVERSIBLE_ACTIONS == ()


# ------------------------------------------------------------------------------- AWS


def test_aws_start_calls_start_instances_once(aws_sdk):
    result = aws.apply_action('start', 'i-123', {'region': 'eu-west-1'})
    assert aws_sdk.factory_calls == [('ec2', 'eu-west-1')]
    assert aws_sdk.client.calls == [('start_instances', {'InstanceIds': ['i-123']})]
    assert result['applied'] is True


def test_aws_stop_calls_stop_instances_once(aws_sdk):
    aws.apply_action('stop', 'i-456', {'region': 'ap-south-1'})
    assert aws_sdk.factory_calls == [('ec2', 'ap-south-1')]
    assert aws_sdk.client.calls == [('stop_instances', {'InstanceIds': ['i-456']})]


def test_aws_tag_resource_calls_create_tags_with_exact_args(aws_sdk):
    aws.apply_action('tag_resource', 'i-789', {'tags': {'env': 'prod', 'count': 3}})
    assert aws_sdk.factory_calls == [('ec2', aws.DEFAULT_REGION)]
    assert aws_sdk.client.calls == [('create_tags', {
        'Resources': ['i-789'],
        'Tags': [{'Key': 'env', 'Value': 'prod'}, {'Key': 'count', 'Value': '3'}],
    })]


def test_aws_result_is_json_safe_and_has_expected_shape(aws_sdk):
    result = aws.apply_action('tag_resource', 'i-1', {'tags': {'env': 'prod'}})
    assert result == {
        'applied': True,
        'provider': 'AWS',
        'action': 'tag_resource',
        'target': 'i-1',
        'details': {'region': 'us-east-1', 'tag_count': 1},
    }
    assert json.loads(json.dumps(result)) == result


def test_aws_rejects_unsupported_and_invalid_actions(aws_sdk):
    for action in ('delete', 'tag', 'TAG_RESOURCE'):
        with pytest.raises(ProviderError, match='not supported'):
            aws.apply_action(action, 'i-1', {})
    for action in ('', '  ', None, 7):
        with pytest.raises(ProviderError, match='non-empty string'):
            aws.apply_action(action, 'i-1', {})
    assert aws_sdk.client.calls == []


def test_aws_rejects_missing_target_payload_and_tags(aws_sdk):
    for target in ('', '   ', None, 7):
        with pytest.raises(ProviderError, match='target'):
            aws.apply_action('start', target, {})
    for payload in ('x', 7, []):
        with pytest.raises(ProviderError, match='payload must be a dict'):
            aws.apply_action('start', 'i-1', payload)
    for tags in (None, {}, [], 'x'):
        with pytest.raises(ProviderError, match='tags dict'):
            aws.apply_action('tag_resource', 'i-1', {'tags': tags})
    assert aws_sdk.client.calls == []


def test_aws_sdk_error_is_sanitized(monkeypatch, aws_sdk):
    def explode(**kwargs):
        raise RuntimeError('boom token=SUPER_SECRET_VALUE password=hunter2')

    monkeypatch.setattr(aws_sdk.client, 'start_instances', explode)
    payload = {'api_token': 'SUPER_SECRET_VALUE', 'password': 'hunter2'}
    with pytest.raises(ProviderError) as exc:
        aws.apply_action('start', 'i-1', payload)
    text = str(exc.value)
    assert 'SUPER_SECRET_VALUE' not in text
    assert 'hunter2' not in text
    assert 'token=***' in text


def test_aws_factory_error_is_sanitized(monkeypatch):
    def factory(service, region):
        raise RuntimeError('Bearer abc9999 secret=leak-me')

    monkeypatch.setattr(aws, '_client_factory', factory)
    with pytest.raises(ProviderError) as exc:
        aws.apply_action('stop', 'i-1', {'secret': 'leak-me'})
    text = str(exc.value)
    assert 'leak-me' not in text
    assert 'abc9999' not in text
    assert 'Bearer ***' in text


def test_aws_result_never_contains_payload_secrets(aws_sdk):
    payload = {
        'tags': {'api_token': 'tok-abc123', 'Name': 'vm-1'},
        'access_key': 'AKIAXYZ',
        'password': 'pw-999',
    }
    result = aws.apply_action('tag_resource', 'i-1', payload)
    text = json.dumps(result)
    for secret in ('tok-abc123', 'AKIAXYZ', 'pw-999', 'api_token', 'access_key', 'password'):
        assert secret not in text
    assert result['details'] == {'region': 'us-east-1', 'tag_count': 2}


def test_aws_apply_action_ignores_policy_gates(aws_sdk, policy_gates_off):
    result = aws.apply_action('start', 'i-1', {})
    assert result['applied'] is True
    assert len(aws_sdk.client.calls) == 1


# ----------------------------------------------------------------------------- Azure


def test_azure_start_calls_begin_start_with_exact_args(azure_sdk):
    result = azure.apply_action('start', 'vm-1', {
        'subscription_id': 'sub-1', 'resource_group': 'rg-1',
    })
    assert azure_sdk.state['credentials'] == 1
    assert len(azure_sdk.state['clients']) == 1
    assert azure_sdk.state['clients'][0][1] == 'sub-1'
    assert azure_sdk.vms.calls == [('begin_start', 'rg-1', 'vm-1')]
    assert result['applied'] is True


def test_azure_stop_calls_begin_stop_with_exact_args(azure_sdk):
    azure.apply_action('stop', 'vm-2', {
        'subscription_id': 'sub-2', 'resource_group': 'rg-2',
    })
    assert azure_sdk.vms.calls == [('begin_stop', 'rg-2', 'vm-2')]


def test_azure_result_is_json_safe_and_has_expected_shape(azure_sdk):
    result = azure.apply_action('start', 'vm-1', {
        'subscription_id': 'sub-1', 'resource_group': 'rg-1',
    })
    assert result == {
        'applied': True,
        'provider': 'Azure',
        'action': 'start',
        'target': 'vm-1',
        'details': {'subscription_id': 'sub-1', 'resource_group': 'rg-1'},
    }
    assert json.loads(json.dumps(result)) == result


def test_azure_rejects_unsupported_and_invalid_actions(azure_sdk):
    for action in ('tag_resource', 'delete', 'restart'):
        with pytest.raises(ProviderError, match='not supported'):
            azure.apply_action(action, 'vm-1', {
                'subscription_id': 'sub-1', 'resource_group': 'rg-1',
            })
    for action in ('', None, 7):
        with pytest.raises(ProviderError, match='non-empty string'):
            azure.apply_action(action, 'vm-1', {})
    assert azure_sdk.vms.calls == []


def test_azure_requires_subscription_id_and_resource_group(azure_sdk):
    for payload in (None, {}, {'subscription_id': 'sub-1'},
                    {'subscription_id': None, 'resource_group': 'rg-1'},
                    {'subscription_id': 'sub-1', 'resource_group': ''},
                    {'subscription_id': 's', 'resource_group': 7}):
        with pytest.raises(ProviderError):
            azure.apply_action('start', 'vm-1', payload)
    assert azure_sdk.vms.calls == []


def test_azure_sdk_error_is_sanitized(monkeypatch, azure_sdk):
    def explode(group, name):
        raise RuntimeError(f'failure secret=hunter2 target={name} api_token=tok-999')

    monkeypatch.setattr(azure_sdk.vms, 'begin_start', explode)
    payload = {
        'subscription_id': 's', 'resource_group': 'rg',
        'secret': 'hunter2', 'api_token': 'tok-999',
    }
    with pytest.raises(ProviderError) as exc:
        azure.apply_action('start', 'vm-1', payload)
    text = str(exc.value)
    assert 'hunter2' not in text
    assert 'tok-999' not in text


def test_azure_credential_error_is_sanitized(monkeypatch, azure_sdk):
    def bad_credential():
        raise RuntimeError('credential=leak-me token=tok-xyz')

    monkeypatch.setattr(azure, '_credential_factory', bad_credential)
    with pytest.raises(ProviderError) as exc:
        azure.apply_action('stop', 'vm-1', {
            'subscription_id': 's', 'resource_group': 'rg', 'token': 'tok-xyz',
        })
    text = str(exc.value)
    assert 'leak-me' not in text
    assert 'tok-xyz' not in text
    assert azure_sdk.vms.calls == []


def test_azure_result_never_contains_payload_secrets(azure_sdk):
    payload = {
        'subscription_id': 'sub-1', 'resource_group': 'rg-1',
        'client_secret': 'secret-xyz', 'password': 'pw-1', 'private_key': 'pk-1',
    }
    result = azure.apply_action('stop', 'vm-1', payload)
    text = json.dumps(result)
    for secret in ('secret-xyz', 'pw-1', 'pk-1', 'client_secret', 'password', 'private_key'):
        assert secret not in text


def test_azure_apply_action_ignores_policy_gates(azure_sdk, policy_gates_off):
    result = azure.apply_action('start', 'vm-1', {
        'subscription_id': 'sub-1', 'resource_group': 'rg-1',
    })
    assert result['applied'] is True
    assert len(azure_sdk.vms.calls) == 1


# ------------------------------------------------------------------------------- GCP


def test_gcp_start_calls_start_with_exact_kwargs(gcp_sdk):
    result = gcp.apply_action('start', 'gce-1', {'project': 'proj', 'zone': 'z1'})
    assert gcp_sdk.factory_calls == ['called']
    assert gcp_sdk.client.calls == [('start', {
        'project': 'proj', 'zone': 'z1', 'instance': 'gce-1',
    })]
    assert result['applied'] is True


def test_gcp_stop_calls_stop_with_exact_kwargs(gcp_sdk):
    gcp.apply_action('stop', 'gce-2', {'project': 'proj', 'zone': 'z2'})
    assert gcp_sdk.client.calls == [('stop', {
        'project': 'proj', 'zone': 'z2', 'instance': 'gce-2',
    })]


def test_gcp_result_is_json_safe_and_has_expected_shape(gcp_sdk):
    result = gcp.apply_action('start', 'gce-1', {'project': 'proj', 'zone': 'z1'})
    assert result == {
        'applied': True,
        'provider': 'GCP',
        'action': 'start',
        'target': 'gce-1',
        'details': {'project': 'proj', 'zone': 'z1'},
    }
    assert json.loads(json.dumps(result)) == result


def test_gcp_rejects_unsupported_and_invalid_actions(gcp_sdk):
    for action in ('tag_resource', 'delete', 'resize'):
        with pytest.raises(ProviderError, match='not supported'):
            gcp.apply_action(action, 'gce-1', {'project': 'p', 'zone': 'z'})
    for action in ('', None, 7):
        with pytest.raises(ProviderError, match='non-empty string'):
            gcp.apply_action(action, 'gce-1', {})
    assert gcp_sdk.client.calls == []


def test_gcp_requires_project_and_zone(gcp_sdk):
    for payload in (None, {}, {'project': 'p'}, {'project': '', 'zone': 'z'},
                    {'project': 'p', 'zone': None}, {'project': 'p', 'zone': 7}, 'bad'):
        with pytest.raises(ProviderError):
            gcp.apply_action('start', 'gce-1', payload)
    assert gcp_sdk.client.calls == []


def test_gcp_sdk_error_is_sanitized(monkeypatch, gcp_sdk):
    def explode(**kwargs):
        raise RuntimeError('error secret=shh1234 Bearer abc9999')

    monkeypatch.setattr(gcp_sdk.client, 'start', explode)
    with pytest.raises(ProviderError) as exc:
        gcp.apply_action('start', 'gce-1', {
            'project': 'p', 'zone': 'z', 'secret': 'shh1234',
        })
    text = str(exc.value)
    assert 'shh1234' not in text
    assert 'abc9999' not in text
    assert 'Bearer ***' in text


def test_gcp_factory_error_is_sanitized(monkeypatch):
    def factory():
        raise RuntimeError('api_key=KEYSECRET password=pw-777')

    monkeypatch.setattr(gcp, '_client_factory', factory)
    with pytest.raises(ProviderError) as exc:
        gcp.apply_action('stop', 'gce-1', {'project': 'p', 'zone': 'z', 'api_key': 'KEYSECRET'})
    text = str(exc.value)
    assert 'KEYSECRET' not in text
    assert 'pw-777' not in text


def test_gcp_result_never_contains_payload_secrets(gcp_sdk):
    payload = {
        'project': 'proj', 'zone': 'z1',
        'access_token': 'tok-gcp-123', 'credentials': 'cred-xyz',
    }
    result = gcp.apply_action('stop', 'gce-1', payload)
    text = json.dumps(result)
    for secret in ('tok-gcp-123', 'cred-xyz', 'access_token', 'credentials'):
        assert secret not in text


def test_gcp_apply_action_ignores_policy_gates(gcp_sdk, policy_gates_off):
    result = gcp.apply_action('start', 'gce-1', {'project': 'p', 'zone': 'z'})
    assert result['applied'] is True
    assert len(gcp_sdk.client.calls) == 1


# ----------------------------------------------------------------------- Kubernetes


def test_kubernetes_apply_action_always_raises():
    for action in ('start', 'stop', 'tag_resource', 'delete', '', None):
        with pytest.raises(ProviderError, match='Kubernetes apply actions are not supported'):
            kubernetes.apply_action(action, 'pod-1', {'password': 'pw-1'})


def test_kubernetes_never_calls_api_factory(monkeypatch):
    def explode(*args, **kwargs):
        pytest.fail('Kubernetes API factory called during apply_action')

    monkeypatch.setattr(kubernetes, '_api_factory', explode)
    with pytest.raises(ProviderError):
        kubernetes.apply_action('start', 'pod-1', {})


def test_kubernetes_never_imports_the_sdk(monkeypatch):
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == 'kubernetes' or name.startswith('kubernetes.'):
            pytest.fail('Kubernetes SDK imported during apply_action')
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', guarded_import)
    with pytest.raises(ProviderError, match='not supported'):
        kubernetes.apply_action('start', 'pod-1', {})


def test_kubernetes_apply_action_has_no_gate_or_payload_dependency(policy_gates_off):
    with pytest.raises(ProviderError, match='not supported'):
        kubernetes.apply_action('start', 'pod-1', None)
