"""Shared, opt-in PostgreSQL fixtures that never reset the database supplied in the DSN."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Event
from time import monotonic
from typing import TYPE_CHECKING
from unittest import SkipTest, TestCase
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from data.migrate import apply_migrations

if TYPE_CHECKING:
    from data.executor import Row

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


class PostgresIntegrationTestCase(TestCase):
    """Create a disposable database per test class and reset only that database per test."""

    @classmethod
    def setUpClass(cls) -> None:
        """Install the real schema in a new database, or skip when no test DSN is configured."""
        cls.admin_dsn = os.environ.get("FITNESS_TEST_POSTGRES_DSN", "")
        if not cls.admin_dsn:
            raise SkipTest("Set FITNESS_TEST_POSTGRES_DSN to run PostgreSQL integration tests")  # noqa: TRY003
        cls.database_name = f"fitness_integration_test_{uuid4().hex}"
        cls.dsn = make_conninfo(
            cls.admin_dsn,
            dbname=cls.database_name,
            connect_timeout=5,
            options="-c statement_timeout=10000",
        )
        with psycopg.connect(cls.admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(cls.database_name))
            )
            cls.addClassCleanup(cls.drop_database)
        with psycopg.connect(cls.dsn) as connection:
            apply_migrations(connection)

    @classmethod
    def drop_database(cls) -> None:
        """Remove only the database whose random name this test class generated."""
        suffix = cls.database_name.removeprefix("fitness_integration_test_")
        if (
            not cls.database_name.startswith("fitness_integration_test_")
            or len(suffix) != 32
            or any(character not in "0123456789abcdef" for character in suffix)
        ):
            raise RuntimeError("Invalid test database name")  # noqa: TRY003
        with psycopg.connect(cls.admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(cls.database_name)))

    def connect(self) -> psycopg.Connection[Row]:
        """Open a real connection to the disposable database, with a bounded statement timeout."""
        return psycopg.connect(self.dsn)

    def setUp(self) -> None:
        """Reset fixtures and redirect repository/UoW connections to this class's database."""
        self.connection = psycopg.connect(self.dsn, autocommit=True)
        self.addCleanup(self.connection.close)
        self.connection.execute((FIXTURES / "base.sql").read_bytes())
        self.enterContext(patch("data.executor.get_connection", side_effect=self.connect))
        self.enterContext(patch("data.unit_of_work.get_connection", side_effect=self.connect))

    def seed_entries(self) -> None:
        """Add three workout exercises and three sets to the owned workout."""
        self.connection.execute((FIXTURES / "ordered_entries.sql").read_bytes())

    def wait_for_lock(self, pid: int) -> None:
        """Wait for PostgreSQL to report a blocked writer, failing after five seconds.

        Args:
            pid: Backend PID of the competing transaction.

        Returns:
            None once the server reports a lock wait, without relying on fixed sleeps.
        """
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = self.connection.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (pid,)
            ).fetchone()
            if state == ("Lock",):
                return
            Event().wait(0.01)
        self.fail("Second writer did not wait on a PostgreSQL lock")

    def wait_for_no_other_backends(self) -> None:
        """Allow asynchronous backend shutdown to finish, failing if a connection leaks.

        Returns:
            None once only this test's monitoring connection remains in the database.
        """
        deadline = monotonic() + 5
        while monotonic() < deadline:
            rows = self.connection.execute(
                "SELECT pid FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid()"
            ).fetchall()
            if not rows:
                return
            Event().wait(0.01)
        self.fail("PostgreSQL connections remain open after transaction cleanup")
