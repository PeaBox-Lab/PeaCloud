# CI cost-gate examples

These are **examples**, not active CI workflows. Copy the one that matches your CI system into your own repository and provide a real FOCUS export produced by your billing account.

PeaCloud does not ship a FOCUS export or example savings numbers. A report is only meaningful when its `source.content_sha256` matches the export you supplied.

## Local gate

```bash
PYTHONPATH=. python -m pea.cli cost-reconcile \
  --file /path/to/real-focus-export.csv \
  --format csv \
  --source-name billing-account-1 \
  --period-start 2026-01-01 \
  --period-end 2026-01-31 \
  --cost-basis billed \
  --max-variance 10
```

Exit codes:

- `0`: reconciliation passed the configured variance gate.
- `1`: transport/input error.
- `2`: cost gate failed (variance above threshold or unmatched resources).

The command prints the full report as JSON on stdout; gate reasons are written to stderr.

## Files

- `github-actions.yml` — GitHub Actions job example.
- `gitlab-ci.yml` — GitLab CI job example.

Both examples expect `FOCUS_EXPORT` to point at a mounted/downloaded real export. They deliberately contain no cost figures.
