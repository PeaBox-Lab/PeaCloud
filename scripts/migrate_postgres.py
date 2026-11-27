"""Print or verify the offline Postgres/RLS migration scaffold.

PeaCloud never applies this migration automatically. ``--apply`` is a guarded
operator action that requires an explicit DSN and confirmation that the target
is a tested copy of live data; even then no driver is bundled, so the command
refuses to run without an optional locally installed psycopg.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import postgres  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--plan', action='store_true', help='print the migration plan as JSON')
    group.add_argument('--sql', action='store_true', help='print the migration SQL')
    group.add_argument('--verify', action='store_true', help='statically verify the SQL')
    group.add_argument('--apply', action='store_true', help='guarded operator apply (requires psycopg)')
    parser.add_argument('--dsn', help='Postgres DSN; required with --apply')
    parser.add_argument('--confirm-copy', action='store_true', help='confirm the target is a tested copy')
    args = parser.parse_args(argv)

    try:
        if args.plan:
            print(json.dumps(postgres.migration_plan(), indent=2, sort_keys=True))
            return 0
        if args.sql:
            print(postgres.migration_sql())
            return 0
        if args.verify:
            print(json.dumps(postgres.verify_sql(), indent=2, sort_keys=True))
            return 0 if postgres.verify_sql()['valid'] else 1
        if not args.dsn or not args.confirm_copy:
            print(
                'refusing to apply: --dsn and --confirm-copy are required; '
                'test on a copy of live data first',
                file=sys.stderr,
            )
            return 2
        try:
            import psycopg  # type: ignore
        except ImportError:
            print(
                'psycopg is not installed; install it locally or apply the SQL with '
                'your migration tool after testing on a copy',
                file=sys.stderr,
            )
            return 2
        sql = postgres.migration_sql()
        with psycopg.connect(args.dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql)
        print('migration applied to the explicitly supplied target')
        return 0
    except postgres.PostgresError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
