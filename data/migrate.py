"""Apply versioned SQL migrations atomically with an advisory lock and validated history."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from psycopg import Error
from psycopg.pq import TransactionStatus

from core.errors.migrations import MigrationError
from core.logging_config import configure_logging
from data.connection import get_connection
from data.migration_loader import MIGRATIONS_DIR, Migration, discover_migrations

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from psycopg import Connection, Cursor

    from data.executor import Row

logger = logging.getLogger(__name__)
_METADATA_DIR = MIGRATIONS_DIR / "metadata"


@dataclass(frozen=True, slots=True)
class MigrationStatus:
    """A local migration and its recorded application or baseline state."""

    migration: Migration
    applied_at: datetime | None = None
    baselined: bool = False

    @property
    def state(self) -> Literal["pending", "applied", "baseline"]:
        """Return the state shown by the status command."""
        if self.applied_at is None:
            return "pending"
        return "baseline" if self.baselined else "applied"


def _metadata(name: str) -> bytes:
    return (_METADATA_DIR / f"{name}.sql").read_bytes()


def _schema_state(cursor: Cursor[Row]) -> tuple[bool, bool]:
    cursor.execute(_metadata("inspect_schema"))
    row = cursor.fetchone()
    if row is None or len(row) != 2 or not all(isinstance(value, bool) for value in row):
        raise MigrationError.invalid_schema_result()
    return bool(row[0]), bool(row[1])


def _statuses(cursor: Cursor[Row], migrations: tuple[Migration, ...]) -> tuple[MigrationStatus, ...]:
    cursor.execute(_metadata("read_history"))
    records = cursor.fetchall()
    statuses: list[MigrationStatus] = []
    for index, row in enumerate(records):
        if len(row) != 5 or index >= len(migrations):
            raise MigrationError.unknown_history()
        version, filename, checksum, applied_at, baselined = row
        migration = migrations[index]
        if version != migration.version or filename != migration.filename:
            raise MigrationError.changed_history()
        if checksum != migration.checksum:
            raise MigrationError.checksum_mismatch(migration.filename)
        if not isinstance(applied_at, datetime) or not isinstance(baselined, bool):
            raise MigrationError.invalid_history_values()
        statuses.append(MigrationStatus(migration, applied_at, baselined))
    statuses.extend(MigrationStatus(migration) for migration in migrations[len(records) :])
    return tuple(statuses)


def _require_idle(connection: Connection[Row]) -> None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise MigrationError.active_transaction()


def apply_migrations(
    connection: Connection[Row],
    *,
    directory: Path = MIGRATIONS_DIR,
    baseline: int | None = None,
) -> tuple[Migration, ...]:
    """Apply all pending SQL and record history in one transaction.

    Args:
        connection: Idle PostgreSQL connection; remains open for its caller.
        directory: Numbered SQL migrations to discover and validate.
        baseline: Explicit last-applied version for an existing untracked schema.
            Files through this version are recorded without executing their SQL.

    Returns:
        Migrations executed by this run, excluding baseline records. A successful
        transaction commits before returning; failures roll back the entire batch.

    Raises:
        MigrationError: If history/files changed, the baseline is invalid, an
            application transaction is active, or migration SQL/commit fails.
        OSError: If SQL assets cannot be read.
    """
    migrations = discover_migrations(directory)
    if baseline is not None and baseline not in {migration.version for migration in migrations}:
        raise MigrationError.unknown_baseline()
    _require_idle(connection)
    current = "migration history"
    executed: list[Migration] = []
    try:
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute(_metadata("lock"))
            _has_history, has_tables = _schema_state(cursor)
            cursor.execute(_metadata("create_history"))
            statuses = _statuses(cursor, migrations)
            has_applied = any(status.applied_at is not None for status in statuses)
            if baseline is not None:
                if has_applied or not has_tables:
                    raise MigrationError.baseline_unavailable()
            elif has_tables and not has_applied:
                raise MigrationError.baseline_required()
            for status in statuses:
                if status.applied_at is not None:
                    continue
                migration = status.migration
                current = migration.filename
                stamp = baseline is not None and migration.version <= baseline
                if not stamp:
                    cursor.execute(migration.sql)
                    executed.append(migration)
                cursor.execute(
                    _metadata("record"), (migration.version, migration.filename, migration.checksum, stamp)
                )
        for migration in executed:
            logger.info("Migration applied | version=%s file=%s", migration.version, migration.filename)
        if baseline is not None:
            logger.info("Migration baseline recorded | version=%s", baseline)
    except Error as exc:
        raise MigrationError.failed(current) from exc
    return tuple(executed)


def migration_status(
    connection: Connection[Row],
    *,
    directory: Path = MIGRATIONS_DIR,
) -> tuple[MigrationStatus, ...]:
    """Inspect pending, applied, and baselined versions without creating history.

    Args:
        connection: Idle PostgreSQL connection; remains open for its caller.
        directory: Numbered SQL migrations whose history should be checked.

    Returns:
        Validated migration states. An untracked schema reports pending files;
        applying them requires an explicit baseline when tables already exist.

    Raises:
        MigrationError: If history is inconsistent, SQL assets are invalid, the
            connection is not idle, or inspection fails.
        OSError: If SQL assets cannot be read.
    """
    migrations = discover_migrations(directory)
    _require_idle(connection)
    try:
        with connection.transaction(), connection.cursor() as cursor:
            has_history, _has_tables = _schema_state(cursor)
            return (
                _statuses(cursor, migrations)
                if has_history
                else tuple(MigrationStatus(item) for item in migrations)
            )
    except Error as exc:
        raise MigrationError.failed("schema_migrations") from exc


def main(argv: Sequence[str] | None = None) -> int:
    """Configure logging and run the migration or status command.

    Args:
        argv: CLI arguments, or None to read the process arguments.

    Returns:
        Zero on success, one on migration/connection failure. No application
        database is touched until this command is explicitly invoked.
    """
    parser = argparse.ArgumentParser(
        description="Apply pending PostgreSQL SQL migrations without resetting data."
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--status", action="store_true", help="Show versions without applying migrations.")
    actions.add_argument(
        "--baseline", type=int, help="Record an existing schema through this version, then upgrade."
    )
    args = parser.parse_args(argv)
    configure_logging()
    try:
        with get_connection() as connection:
            if args.status:
                for status in migration_status(connection):
                    sys.stdout.write(
                        f"{status.migration.version:03d} {status.state:8} {status.migration.filename}\n"
                    )
            else:
                migrations = apply_migrations(connection, baseline=args.baseline)
                sys.stdout.write(f"Applied {len(migrations)} migration(s).\n")
    except (MigrationError, Error, OSError) as exc:
        logger.error("Migration command failed: %s", exc)  # noqa: TRY400 - CLI output excludes driver row details.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
