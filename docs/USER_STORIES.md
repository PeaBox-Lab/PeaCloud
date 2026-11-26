# PeaCloud v0.18 User Stories

1. A viewer can read inventory and jobs but receives 403 when enqueueing.
2. An operator queues a job with an idempotency key and receives a stable job ID.
3. A failed job is not reclaimable until its backoff time has elapsed.
4. After maximum attempts, work moves to dead letter and can be retried by an operator.
5. An operator cancels a queued job in the same tenant.
6. Tenant B cannot read or cancel Tenant A's job or audit entries.
7. An auditor reads the audit trail for their tenant only.
8. In production, a request without a valid JWT receives 401; a viewer token cannot enqueue.
9. Admin constrains attempts to 1–10; other values receive 400.
10. The GUI renders Prometheus text metrics without a parse error.
11. The GUI shows worker status and a retry button for dead letters.
12. DevOps runs the API and worker separately against shared Redis.
13. Rate limits return HTTP 429 with a JSON body.
14. Support diagnoses using sanitized job metadata, never credentials.
15. Release Manager validates backend tests, frontend build and Compose config in CI.

Each story is accepted when the corresponding automated RBAC/lifecycle/tenant/UI test passes and the behavior is visible in the React workspace.
