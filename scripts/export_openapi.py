"""Export the PeaCloud OpenAPI schema to docs/api/openapi.json.

Usage:
    python scripts/export_openapi.py
"""

import json
import os
import sys
from pathlib import Path

# The app imports fine without credentials, but set dev mode explicitly so the
# generated schema is deterministic in CI and on developer machines.
os.environ.setdefault('PEACLOUD_DEV_MODE', 'true')

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.openapi.utils import get_openapi  # noqa: E402

from app.main import app  # noqa: E402


def main() -> int:
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=(
            'PeaCloud control-plane API. Authenticate with a Bearer JWT in '
            'production, or explicit X-Role/X-Tenant headers in developer preview.'
        ),
        routes=app.routes,
    )
    destination = ROOT / 'docs' / 'api' / 'openapi.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(schema, indent=2) + '\n', encoding='utf-8')
    print(f'Wrote {destination.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
