import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Set rate limit to 5 requests per minute for testing
os.environ['PEACLOUD_RATE_LIMIT_PER_MINUTE'] = '5'
os.environ['RATE_LIMIT_PER_MINUTE'] = '5'

from fastapi.testclient import TestClient
from app.main import app

c = TestClient(app)


def test_rate_limit(dev_headers):
    tenant = "test-rate-limit"
    headers = dev_headers(tenant=tenant)
    # Make 5 requests - should succeed
    for i in range(5):
        resp = c.post('/api/jobs/diagnostic', headers=headers)
        assert resp.status_code == 200, f"Request {i+1} failed with {resp.status_code}: {resp.text}"

    # 6th request should be rate limited with a clean JSON response
    resp = c.post('/api/jobs/diagnostic', headers=headers)
    assert resp.status_code == 429, f"Expected 429, got {resp.status_code}: {resp.text}"
    assert resp.json() == {'detail': 'Rate limit exceeded'}


def test_rate_limit_separate_tenants(dev_headers):
    """Ensure rate limits are per-tenant."""
    tenant_a = "tenant-a"
    tenant_b = "tenant-b"

    # Exhaust tenant A's limit
    for i in range(5):
        resp = c.post('/api/jobs/diagnostic', headers=dev_headers(tenant=tenant_a))
        assert resp.status_code == 200, f"Tenant A request {i+1} failed with {resp.status_code}: {resp.text}"

    # Tenant A should be rate limited
    resp = c.post('/api/jobs/diagnostic', headers=dev_headers(tenant=tenant_a))
    assert resp.status_code == 429, f"Expected 429, got {resp.status_code}: {resp.text}"
    assert resp.json() == {'detail': 'Rate limit exceeded'}

    # Tenant B should still have full quota
    resp = c.post('/api/jobs/diagnostic', headers=dev_headers(tenant=tenant_b))
    assert resp.status_code == 200, f"Tenant B request failed with {resp.status_code}: {resp.text}"


def test_health_exempt_from_rate_limit():
    for _ in range(10):
        assert c.get('/api/health').status_code == 200
