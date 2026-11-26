"""Tests for safe, offline CI/IaC generation and webhook verification."""

import hashlib
import hmac
import json

import pytest

from app import integrations


PLAN_COMMAND = (
    'python -m pea --role operator --tenant ${{ secrets.PEACLOUD_TENANT }} '
    'estimate --plan plan.json'
)
APPLY_COMMAND = (
    "python -m pea --role operator --tenant ${{ secrets.PEACLOUD_TENANT }} "
    "enqueue diagnostic --metadata '{\"cost_approved\": true}'"
)


def test_github_workflow_has_plan_approval_apply_and_cli():
    text = integrations.generate_github_workflow({
        'name': 'Cost guard', 'tenant': 'acme', 'template': 'standard',
    })

    assert 'name: "Cost guard"' in text
    assert 'on: workflow_dispatch' in text
    assert 'peacloud-plan:' in text
    assert 'peacloud-approval:' in text
    assert 'peacloud-apply:' in text
    assert 'environment: peacloud-approval' in text
    assert PLAN_COMMAND in text
    assert APPLY_COMMAND in text
    assert 'Apply requires approval' in text
    assert 'PeaCloud never executes cloud writes itself' in text
    assert 'PEACLOUD_SPEC_TENANT: "acme"' in text
    assert 'PEACLOUD_TEMPLATE: "standard"' in text


def test_gitlab_ci_has_manual_approval_and_cli():
    text = integrations.generate_gitlab_ci({
        'name': 'Cost guard', 'tenant': 'acme', 'template': 'standard',
    })

    assert 'stages:' in text
    for stage in ('plan', 'approval', 'apply'):
        assert f'  - {stage}' in text
    assert 'stage: plan' in text
    assert 'stage: approval' in text
    assert 'stage: apply' in text
    assert 'when: manual' in text
    assert 'allow_failure: false' in text
    assert 'python -m pea --role operator --tenant $PEACLOUD_TENANT estimate --plan plan.json' in text
    assert "python -m pea --role operator --tenant $PEACLOUD_TENANT enqueue diagnostic --metadata '{\"cost_approved\": true}'" in text
    assert 'Apply requires approval' in text
    assert 'PeaCloud never executes cloud writes itself' in text
    assert 'PEACLOUD_SPEC_TENANT: "acme"' in text
    assert 'PEACLOUD_TEMPLATE: "standard"' in text


@pytest.mark.parametrize(
    'render',
    [
        integrations.generate_github_workflow,
        integrations.generate_gitlab_ci,
    ],
)
def test_spec_injection_attempt_is_escaped(render):
    injected_name = 'evil"\n  run: echo INJECTED\nname: takeover'
    injected_tenant = 'tenant"; echo PWNED'
    injected_template = 'tpl\\path\n  injected: yes'

    text = render({
        'name': injected_name,
        'tenant': injected_tenant,
        'template': injected_template,
    })
    lines = text.splitlines()

    assert injected_name not in text
    assert injected_template not in text
    assert not any(line.lstrip().startswith('run: echo INJECTED') for line in lines)
    assert not any(line.strip().startswith('name: takeover') for line in lines)
    assert not any(line.strip().startswith('injected: yes') for line in lines)
    assert not any('echo PWNED' in line and line.lstrip().startswith('echo PWNED') for line in lines)

    # The payload survives only as escaped characters inside quoted scalars.
    assert 'evil\\"\\n  run: echo INJECTED\\nname: takeover' in text
    assert 'tenant\\"; echo PWNED' in text
    assert 'tpl\\\\path\\n  injected: yes' in text


@pytest.mark.parametrize(
    'command, expected',
    [
        (
            integrations.terraform_command('plan'),
            'terraform -chdir=infra plan -out=peacloud.tfplan',
        ),
        (
            integrations.terraform_command('show'),
            'terraform show -json peacloud.tfplan',
        ),
        (
            integrations.opentofu_command('plan'),
            'tofu -chdir=infra plan -out=peacloud.tfplan',
        ),
        (
            integrations.opentofu_command('show'),
            'tofu show -json peacloud.tfplan',
        ),
    ],
)
def test_read_only_iac_commands(command, expected):
    assert command == expected


@pytest.mark.parametrize('action', ['apply', 'destroy', '', None, 'plan; rm -rf /'])
def test_iac_rejects_write_actions(action):
    with pytest.raises(ValueError):
        integrations.terraform_command(action)
    with pytest.raises(ValueError):
        integrations.opentofu_command(action)


@pytest.mark.parametrize('workspace', ['bad workspace', 'w;echo', '../prod', ''])
def test_iac_rejects_unsafe_workspace(workspace):
    with pytest.raises(ValueError):
        integrations.terraform_command('plan', workspace)
    with pytest.raises(ValueError):
        integrations.opentofu_command('show', workspace)


def test_pulumi_preview_valid_stacks():
    assert integrations.pulumi_preview_command() == 'pulumi preview --stack dev --json'
    assert (
        integrations.pulumi_preview_command('prod.us-east-1')
        == 'pulumi preview --stack prod.us-east-1 --json'
    )


@pytest.mark.parametrize(
    'stack', ['', 'prod/east', 'dev; echo x', 'a' * 65, None, 'stack with space']
)
def test_pulumi_rejects_invalid_stacks(stack):
    with pytest.raises(ValueError):
        integrations.pulumi_preview_command(stack)


def test_argocd_spec_shape_and_json_friendliness():
    spec = integrations.argocd_app_spec('payments', 'https://git.example/payments.git')

    assert spec['metadata']['name'] == 'payments'
    assert spec['spec']['source'] == {
        'repoURL': 'https://git.example/payments.git',
        'path': 'manifests',
    }
    assert spec['spec']['syncPolicy']['automated'] is False
    assert json.loads(json.dumps(spec)) == spec


@pytest.mark.parametrize(
    'args',
    [
        ('', 'repo'),
        ('   ', 'repo'),
        ('app', ''),
        ('app', '   '),
        ('app', 'repo', ''),
        (None, 'repo'),
        ('app', None),
    ],
)
def test_argocd_rejects_empty_strings(args):
    with pytest.raises(ValueError):
        integrations.argocd_app_spec(*args)


def test_kubernetes_manifest_shape_labels_and_clamping():
    manifest = integrations.kubernetes_manifest(
        'pea-api', 'registry.example/pea:1', replicas=99,
    )

    assert manifest['apiVersion'] == 'apps/v1'
    assert manifest['kind'] == 'Deployment'
    assert manifest['metadata']['name'] == 'pea-api'
    assert manifest['metadata']['labels'] == {
        'managed-by': 'peacloud', 'app': 'pea-api',
    }
    assert manifest['spec']['replicas'] == 10
    assert manifest['spec']['selector']['matchLabels'] == {'app': 'pea-api'}
    pod_template = manifest['spec']['template']
    assert pod_template['metadata']['labels'] == {
        'managed-by': 'peacloud', 'app': 'pea-api',
    }
    assert pod_template['spec']['containers'] == [
        {'name': 'pea-api', 'image': 'registry.example/pea:1'},
    ]
    assert 'privileged' not in json.dumps(manifest)

    assert integrations.kubernetes_manifest('x', 'img', -5)['spec']['replicas'] == 0
    assert integrations.kubernetes_manifest('x', 'img', 3)['spec']['replicas'] == 3


@pytest.mark.parametrize(
    'name', ['', 'Bad_Name', '-bad', 'bad-', 'bad_name', 'a' * 64, None]
)
def test_kubernetes_rejects_invalid_names(name):
    with pytest.raises(ValueError):
        integrations.kubernetes_manifest(name, 'img')


@pytest.mark.parametrize('image', ['', '   ', None])
def test_kubernetes_rejects_invalid_images(image):
    with pytest.raises(ValueError):
        integrations.kubernetes_manifest('pea-api', image)


@pytest.mark.parametrize('replicas', ['3', 1.5, True, None])
def test_kubernetes_rejects_non_integer_replicas(replicas):
    with pytest.raises(ValueError):
        integrations.kubernetes_manifest('pea-api', 'img', replicas)


def test_github_signature_valid_and_invalid():
    body = b'{"action":"opened"}'
    secret = 's3cr3t'
    signature = 'sha256=' + hmac.new(
        secret.encode('utf-8'), body, hashlib.sha256
    ).hexdigest()

    assert integrations.verify_webhook_signature(body, signature, secret) is True
    assert integrations.verify_webhook_signature(body, signature, 'other') is False
    assert integrations.verify_webhook_signature(body + b' ', signature, secret) is False
    assert integrations.verify_webhook_signature(body, 'sha256=deadbeef', secret) is False
    assert integrations.verify_webhook_signature(body, signature[:-1], secret) is False
    assert integrations.verify_webhook_signature(body, 'not-sha256', secret) is False
    assert integrations.verify_webhook_signature(b'', signature, secret) is False
    assert integrations.verify_webhook_signature(body, signature, '') is False
    assert integrations.verify_webhook_signature('text-body', signature, secret) is False


def test_gitlab_token_valid_and_invalid():
    body = b'{"object_kind":"push"}'
    secret = 'gitlab-token'

    assert integrations.verify_webhook_signature(body, secret, secret, 'gitlab') is True
    assert integrations.verify_webhook_signature(body, 'wrong', secret, 'gitlab') is False
    assert integrations.verify_webhook_signature(body, secret, 'other', 'gitlab') is False
    assert integrations.verify_webhook_signature(b'', secret, secret, 'gitlab') is False
    assert integrations.verify_webhook_signature(body, secret, '', 'gitlab') is False
    assert integrations.verify_webhook_signature(body, None, secret, 'gitlab') is False


def test_unknown_webhook_provider_is_rejected():
    body = b'payload'
    assert integrations.verify_webhook_signature(body, 'anything', 'secret', 'bitbucket') is False


def test_webhook_verification_does_not_emit_secrets(capsys, caplog):
    secret = 'do-not-log-this'
    body = b'{"ok":true}'
    signature = 'sha256=' + hmac.new(
        secret.encode('utf-8'), body, hashlib.sha256
    ).hexdigest()

    integrations.verify_webhook_signature(body, signature, secret)
    integrations.verify_webhook_signature(body, 'wrong', secret)
    integrations.verify_webhook_signature(body, signature, secret, 'gitlab')

    captured = capsys.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err
    assert secret not in caplog.text


def test_normalize_github_event():
    payload = {
        'event': 'push',
        'repository': {'full_name': 'acme/api'},
        'ref': 'refs/heads/main',
        'after': 'abc123',
        'action': 'opened',
    }

    assert integrations.normalize_webhook_event('github', payload) == {
        'provider': 'github',
        'event': 'push',
        'repository': 'acme/api',
        'branch': 'refs/heads/main',
        'commit': 'abc123',
        'action': 'opened',
    }


def test_normalize_gitlab_event():
    payload = {
        'object_kind': 'merge_request',
        'project': {'path_with_namespace': 'acme/api'},
        'ref': 'feature/branch',
        'checkout_sha': 'def456',
        'object_attributes': {'action': 'merge'},
    }

    assert integrations.normalize_webhook_event('gitlab', payload) == {
        'provider': 'gitlab',
        'event': 'merge_request',
        'repository': 'acme/api',
        'branch': 'feature/branch',
        'commit': 'def456',
        'action': 'merge',
    }


def test_normalize_unknown_provider():
    assert integrations.normalize_webhook_event('bitbucket', {'event': 'push'}) == {
        'provider': 'bitbucket', 'event': 'unknown',
    }


def test_normalize_tolerates_missing_and_wrong_shapes():
    assert integrations.normalize_webhook_event('github', {
        'repository': None, 'ref': 5, 'pull_request': {},
    }) == {
        'provider': 'github', 'event': 'pull_request',
        'repository': '', 'branch': '', 'commit': '', 'action': '',
    }
    assert integrations.normalize_webhook_event('gitlab', None) == {
        'provider': 'gitlab', 'event': 'unknown',
        'repository': '', 'branch': '', 'commit': '', 'action': '',
    }


def test_integrations_catalog_documents_all_adapters():
    names = {item['name'] for item in integrations.INTEGRATIONS}
    assert {
        'github_actions', 'gitlab_ci', 'terraform', 'opentofu', 'pulumi',
        'argocd', 'kubernetes', 'webhook_github', 'webhook_gitlab',
        'webhook_events',
    } <= names

    for item in integrations.INTEGRATIONS:
        assert set(item) >= {'name', 'capability'}
        assert isinstance(item['name'], str) and item['name'].strip()
        assert isinstance(item['capability'], str) and item['capability'].strip()
