"""Generate the PeaCloud SBOM from declarative source files.

Usage:
    python scripts/generate_sbom.py
    python scripts/generate_sbom.py --root . --output docs/security/sbom.json
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.sbom import write_sbom  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Generate a deterministic offline SBOM.')
    parser.add_argument(
        '--root',
        default=None,
        help='Repository root to scan (defaults to the PeaCloud repository root).',
    )
    parser.add_argument(
        '--output',
        default='docs/security/sbom.json',
        help='Destination JSON path (default: docs/security/sbom.json).',
    )
    args = parser.parse_args(argv)

    destination = Path(args.output)
    if not destination.is_absolute():
        destination = ROOT / destination
    written = write_sbom(destination, args.root)

    try:
        display = Path(written).relative_to(ROOT)
    except ValueError:
        display = Path(written)
    print(f'Wrote {display}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
