# Savings case study template — v0.33.0

Status: **not populated**. PeaCloud does not include a savings case study with invented numbers. Publish this document only after reconciling a real FOCUS export from the billing account you are describing. No FOCUS export, savings figure or provider-console proof is bundled with PeaCloud.

## Inputs (required)

| Field | Value |
| --- | --- |
| Billing account / provider | _replace with real account identifier_ |
| Export period | _replace with real ISO `period_start` and `period_end` dates_ |
| Export file | _replace with real filename; do not commit the export_ |
| FOCUS content SHA-256 | _copy from `source.content_sha256` in the reconciliation report_ |
| Reconciliation ID | _copy from the stored report; case-study publishing requires it_ |
| Cost basis | `billed` or `effective` |
| Expected-value source | operator plan (`operator-supplied`) or `rightsizing-rate-card` (illustrative, not a cloud price list) |
| Variance threshold | _copy from `gate.threshold_pct`_ |
| Assumptions | _at least one explicit assumption is required_ |

## Assumptions (required)

- _List each assumption used to compare the export with the expected plan._
- _State whether credits/refunds are included and how they were normalized._
- _State the currency and any conversion used by the billing exporter, and confirm the declared currency matched the detected currency._
- _State the ISO export period and the 30-day linear proration basis for monthly expected values._
- _State that rate-card estimates are illustrative, not a cloud price list or a savings claim._

## Measured result (copy from the report only)

| Metric | Value |
| --- | --- |
| Actual cost | _copy from `totals.actual_usd`_ |
| Expected cost | _copy from `totals.expected_usd`_ |
| Variance | _copy from `totals.variance_usd`_ |
| Variance % | _copy from `totals.variance_pct`_ |
| Gate result | _copy from `gate.passed` and `gate.reasons`_ |
| Unmatched resources | _copy from `gate.unmatched_resources`_ |
| Evidence content hash | _copy from `evidence.content_hash`_ |
| Evidence attestation | _`attested` HMAC (deployment-local integrity hint) or `unattested`; never a signed software release_ |
| Verified savings (optional) | _only if separately verified and supplied to the case-study API; otherwise `unclaimed`_ |

## Reproduction

```bash
PYTHONPATH=. python -m pea --role operator --tenant demo cost-reconcile \
  --file /path/to/real-focus-export.csv \
  --format csv \
  --source-name <billing-account> \
  --period-start <ISO-start-date> \
  --period-end <ISO-end-date> \
  --cost-basis billed \
  --max-variance <threshold>
python -m pea --role operator --tenant demo cost-reconciliations
python -m pea --role operator --tenant demo case-study-publish <reconciliation-id> --assumptions '["<assumption>"]'
```

`cost-reconcile` exits `0` on a passing gate, `2` on gate failure and `1` on transport/input error. Compare the printed `source.content_sha256`, `evidence.content_hash` and `totals` with the values above. A case study generated through `POST /api/cost-proof/case-study` stores the same inputs and assumptions with its own content hash; every action enters the hash-chained audit trail and `GET /api/evidence/pack` includes a `cost_proof` section.

## Non-claims

- No savings number is asserted until an operator supplies a verified figure tied to a real reconciliation report; otherwise savings are `unclaimed`.
- Rate-card projections and rightsizing recommendations are estimates, not measured savings, and the rate card is not a cloud price list.
- A passing variance gate is evidence about the supplied export and expected values, not provider-console proof, a production-readiness or compliance claim.
- Rightsizing acceptance is a plan-only AWS tag handoff; it never approves, executes, stops, resizes or deletes.
- Preview teardown verification proves observed resources are stopped or absent, not proven destruction; `delivered_in_time` is wall-clock time since plan creation, not measured provider delivery time.
- Report HMAC is a deployment-local integrity hint, not a signed software release, SBOM signing, third-party attestation or SOC2 evidence. Reports are process-local by default; `PEACLOUD_COST_PROOF_FILE` optionally persists them as an atomic tenant-keyed JSON file. `POST /api/cost-proof/export` produces a hash-addressed read-only bundle and retention is an explicit, audited operator action with no background cleanup.
