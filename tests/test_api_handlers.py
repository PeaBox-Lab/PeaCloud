"""Integration tests for the registry-aware API and CLI handler catalog."""

import httpx
from fastapi.testclient import TestClient

from app.main import app
from pea.cli import main
from pea.sdk import PeaCloudClient

c = TestClient(app)


def dev_headers(role='operator', tenant='handlers-test'):
    return {'X-Role': role, 'X-Tenant': tenant}


def test_handlers_catalog_is_exposed_with_job_read_permission():
    response = c.get('/api/handlers', headers=dev_headers('viewer'))
    assert response.status_code == 200
    names = {item['name'] for item in response.json()}
    assert {'discovery', 'diagnostic', 'hash', 'json_validate', 'cost_estimate'} <= names
    assert len(names) >= 14
    assert all(item['read_only'] for item in response.json())


def test_enqueue_uses_registry_and_passes_metadata_into_payload():
    response = c.post(
        '/api/jobs/hash?metadata=%7B%22text%22%3A%22hello%22%2C%22algorithm%22%3A%22sha256%22%7D',
        headers=dev_headers(),
    )
    assert response.status_code == 200
    job = response.json()
    assert job['kind'] == 'hash'
    assert job['payload']['tenant'] == 'handlers-test'
    assert job['payload']['text'] == 'hello'
    assert job['payload']['algorithm'] == 'sha256'
    assert job['metadata']['text'] == 'hello'


def test_enqueue_rejects_unknown_kind():
    assert c.post('/api/jobs/not_a_handler', headers=dev_headers()).status_code == 400


def test_enqueue_rejects_invalid_metadata():
    response = c.post('/api/jobs/diagnostic?metadata=not-json', headers=dev_headers())
    assert response.status_code == 400
    assert response.json()['detail'] == 'metadata must be a JSON object'


def test_sdk_handlers_method():
    catalog = [{'name': 'hash', 'description': 'Hash text', 'read_only': True, 'example': None}]

    def handler(request):
        assert request.url.path == '/api/handlers'
        return httpx.Response(200, json=catalog)

    with PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        assert client.handlers() == catalog


def test_cli_handlers_command(monkeypatch, capsys):
    catalog = [{'name': 'hash', 'description': 'Hash text', 'read_only': True, 'example': None}]

    def handler(request):
        assert request.url.path == '/api/handlers'
        return httpx.Response(200, json=catalog)

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)

    assert main(['handlers']) == 0
    out = capsys.readouterr().out
    assert 'hash' in out and 'read_only' in out

    assert main(['--json', 'handlers']) == 0
    assert '"name": "hash"' in capsys.readouterr().out
