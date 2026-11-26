"""Tests for read-only, normalized cloud provider adapters (no SDKs needed)."""

from types import SimpleNamespace

import pytest

from app.providers import (
    Provider,
    ProviderError,
    Resource,
    build_provider,
    normalize_state,
    register_provider_factory,
)
from app.providers import aws, azure, gcp, kubernetes


@pytest.mark.parametrize('raw,expected', [
    ('running', 'running'),
    ('RUNNING', 'running'),
    ('PowerState/deallocated', 'stopped'),
    ('terminated', 'stopped'),
    ('available', 'available'),
    ('Succeeded', 'running'),
    ('Provisioning', 'stopped'),
    ('some-new-state', 'unknown'),
    (None, 'unknown'),
])
def test_normalize_state(raw, expected):
    assert normalize_state(raw) == expected


def test_resource_to_dict_copies_mutable_fields():
    resource = Resource(
        id='i-1', name='vm', provider='AWS', type='Virtual machine',
        region='us-east-1', state='running', tenant='demo',
        tags={'team': 'a'}, extra={'nested': 1}, source='aws-prod',
    )
    data = resource.to_dict()
    assert data['tags'] == {'team': 'a'}
    assert data['extra'] == {'nested': 1}
    data['tags']['team'] = 'changed'
    assert resource.tags == {'team': 'a'}


def test_build_provider_rejects_unknown_type():
    with pytest.raises(ProviderError, match='Unknown provider type'):
        build_provider({'name': 'bogus', 'type': 'nowhere'})


def test_bundled_providers_self_register():
    for type_name in ('aws', 'azure', 'gcp', 'kubernetes'):
        provider = build_provider({'name': type_name, 'type': type_name, 'config': {}})
        assert isinstance(provider, Provider)
        assert provider.name == type_name


def test_register_provider_factory_allows_custom_factories():
    class Fake:
        name = 'fake'

        def list_resources(self, tenant):
            return []

    register_provider_factory('fake-test-provider', lambda spec: Fake())
    assert isinstance(build_provider({'type': 'FAKE-TEST-PROVIDER'}), Fake)


# --------------------------------------------------------------------------- AWS


def _aws_client(service, region):
    if service == 'ec2':
        return SimpleNamespace(describe_instances=lambda: {'Reservations': [{
            'Instances': [{
                'InstanceId': f'i-{region}',
                'Tags': [
                    {'Key': 'Name', 'Value': f'api-{region}'},
                    {'Key': 'team', 'Value': 'payments'},
                ],
                'State': {'Name': 'running' if region == 'us-east-1' else 'stopped'},
                'InstanceType': 't3.micro',
            }],
        }]})
    if service == 'rds':
        return SimpleNamespace(describe_db_instances=lambda: {'DBInstances': [{
            'DBInstanceIdentifier': f'db-{region}',
            'DBInstanceStatus': 'available',
            'TagList': [{'Key': 'env', 'Value': 'prod'}],
            'Engine': 'postgres',
        }]})
    if service == 's3':
        return SimpleNamespace(list_buckets=lambda: {'Buckets': [
            {'Name': 'pea-artifacts'},
        ]})
    raise AssertionError(f'unexpected service {service}')


def test_aws_adapter_normalizes_ec2_rds_and_s3(monkeypatch):
    monkeypatch.setattr(aws, '_client_factory', _aws_client)
    provider = build_provider({
        'name': 'aws-prod', 'type': 'aws', 'tenant': 'demo',
        'config': {'regions': ['us-east-1', 'eu-west-1'], 'bucket_region': 'ap-south-1'},
    })

    resources = provider.list_resources('acme')
    by_id = {resource.id: resource for resource in resources}

    assert len(resources) == 5
    ec2 = by_id['i-us-east-1']
    assert (ec2.name, ec2.type, ec2.region, ec2.state) == (
        'api-us-east-1', 'Virtual machine', 'us-east-1', 'running',
    )
    assert ec2.tags == {'Name': 'api-us-east-1', 'team': 'payments'}
    assert (ec2.provider, ec2.tenant, ec2.source) == ('AWS', 'acme', 'aws-prod')
    assert by_id['i-eu-west-1'].state == 'stopped'

    database = by_id['db-us-east-1']
    assert (database.type, database.state, database.tags) == (
        'Database', 'available', {'env': 'prod'},
    )

    bucket = by_id['pea-artifacts']
    assert (bucket.type, bucket.region, bucket.state, bucket.source) == (
        'Object storage', 'ap-south-1', 'available', 'aws-prod',
    )


def test_aws_adapter_uses_default_region(monkeypatch):
    seen = []

    def factory(service, region):
        seen.append((service, region))
        return _aws_client(service, region)

    monkeypatch.setattr(aws, '_client_factory', factory)
    provider = build_provider({'name': 'aws', 'type': 'aws', 'config': {}})
    provider.list_resources('demo')
    assert {region for _, region in seen} == {'us-east-1'}


def test_aws_sdk_errors_become_provider_error(monkeypatch):
    def factory(service, region):
        if service == 'rds':
            raise RuntimeError('AccessDenied')
        return _aws_client(service, region)

    monkeypatch.setattr(aws, '_client_factory', factory)
    provider = build_provider({'name': 'aws', 'type': 'aws', 'config': {}})
    with pytest.raises(ProviderError, match='rds.*AccessDenied'):
        provider.list_resources('demo')


# --------------------------------------------------------------------------- Azure


def _vm(name, provisioning='Succeeded', power=None, tags=None):
    view = None
    if power:
        view = SimpleNamespace(statuses=[
            SimpleNamespace(code='ProvisioningState/succeeded'),
            SimpleNamespace(code=f'PowerState/{power}'),
        ])
    return SimpleNamespace(
        id=f'/subscriptions/sub/virtualMachines/{name}',
        name=name,
        location='centralindia',
        provisioning_state=provisioning,
        instance_view=view,
        tags=tags or {'env': 'prod'},
        resource_group='rg-main',
    )


def _azure_client(credential, subscription_id):
    assert credential == 'fake-credential'
    assert subscription_id == 'sub-123'
    vms = SimpleNamespace(
        list_all=lambda: [
            _vm('vm-stopped', power='deallocated'),
            _vm('vm-running', power='running'),
        ],
        list_by_resource_group=lambda group: [_vm(f'vm-{group}')],
    )
    return SimpleNamespace(virtual_machines=vms)


def test_azure_adapter_uses_power_state_and_tags(monkeypatch):
    monkeypatch.setattr(azure, '_credential_factory', lambda: 'fake-credential')
    monkeypatch.setattr(azure, '_client_factory', _azure_client)
    provider = build_provider({
        'name': 'azure-sub', 'type': 'azure', 'tenant': 'demo',
        'config': {'subscription_id': 'sub-123'},
    })

    resources = provider.list_resources('acme')
    by_name = {resource.name: resource for resource in resources}
    assert len(resources) == 2
    stopped = by_name['vm-stopped']
    assert (stopped.id, stopped.type, stopped.region, stopped.state) == (
        '/subscriptions/sub/virtualMachines/vm-stopped',
        'Virtual machine', 'centralindia', 'stopped',
    )
    assert stopped.tags == {'env': 'prod'}
    assert (stopped.provider, stopped.tenant, stopped.source) == (
        'Azure', 'acme', 'azure-sub',
    )
    assert by_name['vm-running'].state == 'running'


def test_azure_adapter_honours_resource_groups(monkeypatch):
    monkeypatch.setattr(azure, '_credential_factory', lambda: 'fake-credential')
    monkeypatch.setattr(azure, '_client_factory', _azure_client)
    provider = build_provider({
        'name': 'azure-sub', 'type': 'azure',
        'config': {'subscription_id': 'sub-123', 'resource_groups': ['rg-a']},
    })
    resources = provider.list_resources('demo')
    assert [resource.name for resource in resources] == ['vm-rg-a']
    assert resources[0].extra['resource_group'] == 'rg-main'


def test_azure_sdk_errors_become_provider_error(monkeypatch):
    monkeypatch.setattr(azure, '_credential_factory', lambda: 'fake-credential')

    def factory(credential, subscription_id):
        raise RuntimeError('boom')

    monkeypatch.setattr(azure, '_client_factory', factory)
    provider = build_provider({
        'name': 'azure', 'type': 'azure', 'config': {'subscription_id': 's'},
    })
    with pytest.raises(ProviderError, match='Azure compute.*boom'):
        provider.list_resources('demo')


# ---------------------------------------------------------------------------- GCP


def _gcp_client():
    return SimpleNamespace(
        list=lambda project, zone: [SimpleNamespace(
            id=12345, name=f'gce-{zone}', status='RUNNING',
            labels={'team': 'core'}, machine_type='n1-standard-1',
        )],
        aggregated_list=lambda project: {'items': {
            'asia-south1-a': SimpleNamespace(instances=[SimpleNamespace(
                id=99, name='gce-agg', status='TERMINATED', labels={},
            )]),
        }},
    )


def test_gcp_adapter_normalizes_instances_and_labels(monkeypatch):
    monkeypatch.setattr(gcp, '_client_factory', _gcp_client)
    provider = build_provider({
        'name': 'gcp-prod', 'type': 'gcp', 'tenant': 'demo',
        'config': {'project': 'pea-project', 'zones': ['asia-south1-a']},
    })

    resources = provider.list_resources('acme')
    assert len(resources) == 1
    resource = resources[0]
    assert (resource.id, resource.name, resource.region) == (
        '12345', 'gce-asia-south1-a', 'asia-south1-a',
    )
    assert (resource.type, resource.state, resource.tags) == (
        'Virtual machine', 'running', {'team': 'core'},
    )
    assert (resource.provider, resource.tenant, resource.source) == (
        'GCP', 'acme', 'gcp-prod',
    )


def test_gcp_adapter_aggregates_when_no_zones(monkeypatch):
    monkeypatch.setattr(gcp, '_client_factory', _gcp_client)
    provider = build_provider({
        'name': 'gcp', 'type': 'gcp', 'config': {'project': 'pea-project'},
    })
    resources = provider.list_resources('demo')
    assert [(resource.id, resource.region, resource.state) for resource in resources] == [
        ('99', 'asia-south1-a', 'stopped'),
    ]


def test_gcp_sdk_errors_become_provider_error(monkeypatch):
    def factory():
        raise RuntimeError('quota exceeded')

    monkeypatch.setattr(gcp, '_client_factory', factory)
    provider = build_provider({
        'name': 'gcp', 'type': 'gcp', 'config': {'project': 'p'},
    })
    with pytest.raises(ProviderError, match='GCP compute.*quota exceeded'):
        provider.list_resources('demo')


# -------------------------------------------------------------------- Kubernetes


def _kubernetes_api():
    pod = SimpleNamespace(
        metadata=SimpleNamespace(
            name='payments-abc', uid='uid-pod', namespace='payments',
            labels={'app': 'payments'},
        ),
        status=SimpleNamespace(phase='Running'),
    )
    namespace = SimpleNamespace(
        metadata=SimpleNamespace(name='payments', uid='uid-ns', labels={'team': 'core'}),
        status=SimpleNamespace(phase='Active'),
    )
    return SimpleNamespace(
        list_pod_for_all_namespaces=lambda: [pod],
        list_namespace=lambda: [namespace],
    )


def test_kubernetes_adapter_normalizes_pods_and_namespaces(monkeypatch):
    monkeypatch.setattr(kubernetes, '_api_factory', lambda in_cluster: _kubernetes_api())
    provider = build_provider({
        'name': 'k8s-prod', 'type': 'kubernetes', 'tenant': 'demo',
        'config': {'cluster_name': 'prod-cluster'},
    })

    resources = provider.list_resources('acme')
    by_id = {resource.id: resource for resource in resources}
    assert len(resources) == 2
    pod = by_id['uid-pod']
    assert (pod.name, pod.type, pod.region, pod.state) == (
        'payments-abc', 'Pod', 'prod-cluster', 'running',
    )
    assert pod.tags == {'app': 'payments'}
    assert pod.extra == {'namespace': 'payments'}
    assert (pod.provider, pod.tenant, pod.source) == (
        'Kubernetes', 'acme', 'k8s-prod',
    )
    namespace = by_id['uid-ns']
    assert (namespace.type, namespace.state, namespace.tags) == (
        'Namespace', 'running', {'team': 'core'},
    )
    assert namespace.region == 'prod-cluster'


def test_kubernetes_sdk_errors_become_provider_error(monkeypatch):
    def factory(in_cluster):
        raise RuntimeError('no kubeconfig')

    monkeypatch.setattr(kubernetes, '_api_factory', factory)
    provider = build_provider({'name': 'k8s', 'type': 'kubernetes', 'config': {}})
    with pytest.raises(ProviderError, match='Kubernetes API.*no kubeconfig'):
        provider.list_resources('demo')
