"""API/CLI integration tests for Phase 2 inventory, policy and query."""

import httpx
from fastapi.testclient import TestClient

from app.main import app
from pea.cli import main
from pea.sdk import PeaCloudClient

c = TestClient(app)
TENANT = 'phase2-api-test'


def headers(role='operator'):
    return {'X-Role': role, 'X-Tenant': TENANT}


def test_resources_use_normalized_inventory_shape():
    response = c.get('/api/resources', headers=headers())
    assert response.status_code == 200
    items = response.json()
    assert {item['id'] for item in items} >= {'vm-01', 'vm-02', 'db-01', 'obj-01'}
    assert all({'tags', 'extra', 'source', 'tenant'} <= set(item) for item in items)
    assert all(item['tenant'] == TENANT for item in items)


def test_sources_and_policies_catalogs():
    assert isinstance(c.get('/api/inventory/sources', headers=headers()).json(), list)
    policies = c.get('/api/policies', headers=headers()).json()
    assert {'untagged', 'publicly_accessible', 'idle'} <= {rule['name'] for rule in policies}


def test_refresh_populates_tenant_scoped_findings():
    refreshed = c.post('/api/inventory/refresh', headers=headers())
    assert refreshed.status_code == 200
    assert refreshed.json()['resources'] >= 4
    assert refreshed.json()['errors'] == []

    findings = c.get('/api/findings', headers=headers()).json()
    assert findings
    assert all(item['tenant'] == TENANT for item in findings)
    assert c.get('/api/findings', headers={'X-Role': 'operator', 'X-Tenant': 'other'}).json() == []


def test_query_reads_inventory_and_is_tenant_scoped():
    response = c.post(
        '/api/query',
        headers=headers(),
        json={'sql': 'SELECT provider, count(*) AS n FROM resources GROUP BY provider ORDER BY provider'},
    )
    assert response.status_code == 200
    data = response.json()
    assert data['columns'] == ['provider', 'n']
    assert sum(row['n'] for row in data['rows']) >= 4


def test_query_rejects_writes():
    response = c.post('/api/query', headers=headers(), json={'sql': 'DROP TABLE resources'})
    assert response.status_code == 400


def test_query_examples_execute():
    examples = c.get('/api/query/examples', headers=headers()).json()
    assert examples
    for example in examples:
        response = c.post('/api/query', headers=headers(), json={'sql': example['sql']})
        assert response.status_code == 200, example['name']


def test_sdk_query_uses_json_body(monkeypatch):
    seen = {}

    def handler(request):
        seen['body'] = request.content
        return httpx.Response(200, json={'columns': ['n'], 'rows': [{'n': 1}], 'row_count': 1, 'truncated': False})

    def factory(**kwargs):
        return PeaCloudClient(client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr('pea.cli.PeaCloudClient', factory)
    assert main(['--json', 'query', 'SELECT count(*) AS n FROM resources']) == 0
    import json
    body = json.loads(seen['body'])
    assert body == {'sql': 'SELECT count(*) AS n FROM resources', 'limit': 200}
