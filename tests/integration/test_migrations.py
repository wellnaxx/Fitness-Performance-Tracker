"""Fresh installs, legacy adoption, immutable history, atomic upgrades, and migration locks."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest.mock import patch

from psycopg.errors import UniqueViolation

from core.errors.migrations import MigrationError
from data.init_db import init_db
from data.migrate import apply_migrations, migration_status
from data.migration_loader import MIGRATIONS_DIR
from tests.integration.support import FIXTURES, ROOT, PostgresIntegrationTestCase


class PostgreSQLMigrationTests(PostgresIntegrationTestCase):
    def setUp(self) -> None:
        # Migration failure tests intentionally leave an empty database, so do
        # not load the application fixtures that require its tables to exist.
        self.connection = self.connect()
        self.connection.autocommit = True
        self.addCleanup(self.connection.close)
        self.connection.execute((MIGRATIONS_DIR / "metadata/reset.sql").read_bytes())
        self.directory = Path(self.enterContext(TemporaryDirectory(prefix=".tmp_migrations_pg_", dir=ROOT)))
        for path in MIGRATIONS_DIR.glob("*.sql"):
            (self.directory / path.name).write_bytes(path.read_bytes())

    def install(self, baseline: int | None = None) -> tuple[int, ...]:
        return tuple(
            item.version
            for item in apply_migrations(self.connection, directory=self.directory, baseline=baseline)
        )

    def history(self) -> list[tuple[object, ...]]:
        return self.connection.execute(
            "SELECT version, filename, checksum, baselined FROM public.schema_migrations ORDER BY version"
        ).fetchall()

    def original_schema(self) -> None:
        self.connection.execute((self.directory / "000_initial_schema.sql").read_bytes())
        self.connection.execute((FIXTURES / "base.sql").read_bytes())

    def test_empty_database_installs_every_migration_records_history_and_is_repeatable(self) -> None:
        self.assertEqual(self.install(), (0, 1))
        history = self.history()
        self.assertEqual([row[0] for row in history], [0, 1])
        self.assertTrue(all(row[3] is False and len(str(row[2])) == 64 for row in history))
        self.assertEqual(self.install(), ())
        self.assertEqual(self.history(), history)
        self.assertEqual(
            [item.state for item in migration_status(self.connection, directory=self.directory)],
            ["applied", "applied"],
        )

    def test_status_is_read_only_on_an_empty_or_untracked_database(self) -> None:
        self.assertEqual(
            [item.state for item in migration_status(self.connection, directory=self.directory)],
            ["pending", "pending"],
        )
        self.assertEqual(
            self.connection.execute("SELECT to_regclass('public.schema_migrations')").fetchone(), (None,)
        )
        self.original_schema()
        self.assertEqual(
            [item.state for item in migration_status(self.connection, directory=self.directory)],
            ["pending", "pending"],
        )
        self.assertEqual(
            self.connection.execute("SELECT to_regclass('public.schema_migrations')").fetchone(), (None,)
        )

    def test_original_schema_requires_explicit_baseline_then_upgrades_without_losing_rows(self) -> None:
        self.original_schema()
        with self.assertRaises(MigrationError):
            self.install()
        self.assertEqual(
            self.connection.execute("SELECT to_regclass('public.schema_migrations')").fetchone(), (None,)
        )
        self.assertEqual(self.install(baseline=0), (1,))
        self.assertEqual([row[3] for row in self.history()], [True, False])
        self.assertEqual(self.connection.execute("SELECT id FROM users ORDER BY id").fetchall(), [(7,), (8,)])

    def test_current_untracked_schema_is_stamped_without_reexecuting_invariant_upgrade(self) -> None:
        self.connection.execute((ROOT / "data/schema.sql").read_bytes())
        self.connection.execute((FIXTURES / "base.sql").read_bytes())
        self.assertEqual(self.install(baseline=1), ())
        self.assertEqual([row[3] for row in self.history()], [True, True])
        self.assertEqual(self.connection.execute("SELECT count(*) FROM users").fetchone(), (2,))
        self.assertEqual(self.install(), ())

    def test_invalid_baselines_are_rejected_without_recording_history(self) -> None:
        for baseline in (-1, 0, 999):
            with self.subTest(baseline=baseline), self.assertRaises(MigrationError):
                self.install(baseline)
        self.install()
        history = self.history()
        with self.assertRaises(MigrationError):
            self.install(baseline=1)
        self.assertEqual(self.history(), history)

    def test_conflicting_legacy_rows_roll_back_baseline_history_and_schema_changes(self) -> None:
        self.original_schema()
        self.connection.execute((FIXTURES / "ordered_entries.sql").read_bytes())
        self.connection.execute("""INSERT INTO workout_exercises (workout_id, exercise_id, order_index)
            VALUES (11, 13, 0)""")
        with self.assertRaises(MigrationError) as raised:
            self.install(baseline=0)
        self.assertIsInstance(raised.exception.__cause__, UniqueViolation)
        self.assertEqual(
            self.connection.execute("SELECT to_regclass('public.schema_migrations')").fetchone(), (None,)
        )
        self.assertEqual(self.connection.execute("SELECT count(*) FROM workout_exercises").fetchone(), (4,))
        self.assertEqual(
            self.connection.execute(
                "SELECT count(*) FROM pg_extension WHERE extname = 'btree_gist'"
            ).fetchone(),
            (0,),
        )

    def test_failed_pending_batch_rolls_back_ddl_data_and_history_and_can_be_retried(self) -> None:
        self.install()
        (self.directory / "002_marker.sql").write_text(
            "CREATE TABLE migration_marker (id INTEGER PRIMARY KEY);"
        )
        failure = self.directory / "003_populate.sql"
        failure.write_text("INSERT INTO migration_marker VALUES (1), (1);")
        with self.assertRaises(MigrationError) as raised:
            self.install()
        self.assertIsInstance(raised.exception.__cause__, UniqueViolation)
        self.assertEqual([row[0] for row in self.history()], [0, 1])
        self.assertEqual(
            self.connection.execute("SELECT to_regclass('public.migration_marker')").fetchone(), (None,)
        )
        failure.write_text("INSERT INTO migration_marker VALUES (1);")
        self.assertEqual(self.install(), (2, 3))
        self.assertEqual(self.connection.execute("SELECT * FROM migration_marker").fetchall(), [(1,)])

    def test_failure_during_initial_install_leaves_no_partial_schema_or_history(self) -> None:
        (self.directory / "002_fail.sql").write_text("INSERT INTO nonexistent_migration_table VALUES (1);")
        with self.assertRaises(MigrationError):
            self.install()
        self.assertEqual(
            self.connection.execute(
                "SELECT to_regclass('public.users'), to_regclass('public.schema_migrations')"
            ).fetchone(),
            (None, None),
        )

    def test_deferred_commit_failure_rolls_back_schema_and_pending_history(self) -> None:
        self.install()
        self.connection.execute((FIXTURES / "base.sql").read_bytes())
        self.connection.execute((FIXTURES / "ordered_entries.sql").read_bytes())
        (self.directory / "002_duplicate.sql").write_text(
            "CREATE TABLE migration_marker (id INTEGER); UPDATE set_entries SET set_number = 1 WHERE id = 32;"
        )
        with self.assertNoLogs("data.migrate", level="INFO"), self.assertRaises(MigrationError) as raised:
            self.install()
        self.assertIsInstance(raised.exception.__cause__, UniqueViolation)
        self.assertEqual([row[0] for row in self.history()], [0, 1])
        self.assertEqual(
            self.connection.execute("SELECT to_regclass('public.migration_marker')").fetchone(), (None,)
        )
        self.assertEqual(
            self.connection.execute("SELECT set_number FROM set_entries WHERE id = 32").fetchone(), (2,)
        )

    def test_changed_renamed_missing_and_unknown_applied_files_stop_upgrades(self) -> None:
        self.install()
        initial = self.directory / "000_initial_schema.sql"
        original = initial.read_bytes()
        initial.write_bytes(original + b"\n-- changed after application\n")
        with self.assertRaises(MigrationError):
            self.install()
        initial.write_bytes(original)
        renamed = initial.rename(self.directory / "000_renamed.sql")
        with self.assertRaises(MigrationError):
            self.install()
        renamed.unlink()
        with self.assertRaises(MigrationError):
            migration_status(self.connection, directory=self.directory)
        initial.write_bytes(original)
        self.connection.execute(
            "INSERT INTO schema_migrations (version, filename, checksum) VALUES (999, '999_unknown.sql', %s)",
            ("a" * 64,),
        )
        with self.assertRaises(MigrationError):
            self.install()

    def test_applied_history_must_be_a_prefix_of_the_available_versions(self) -> None:
        self.install()
        self.connection.execute("DELETE FROM schema_migrations WHERE version = 0")
        with self.assertRaises(MigrationError):
            self.install()

    def test_transaction_control_is_rejected_before_it_can_commit_any_ddl(self) -> None:
        (self.directory / "002_bad.sql").write_text("CREATE TABLE escaped_transaction (id INTEGER); COMMIT;")
        with self.assertRaises(MigrationError):
            self.install()
        self.assertEqual(
            self.connection.execute(
                "SELECT to_regclass('public.users'), to_regclass('public.escaped_transaction')"
            ).fetchone(),
            (None, None),
        )

    def test_simultaneous_runners_apply_each_version_only_once(self) -> None:
        self.install()
        (self.directory / "002_wait.sql").write_text(
            "SELECT pg_advisory_xact_lock(1179669588, 2); CREATE TABLE migration_once (id INTEGER);"
        )
        pids: Queue[int] = Queue()

        def run() -> tuple[int, ...]:
            with self.connect() as connection:
                pids.put(connection.info.backend_pid)
                return tuple(item.version for item in apply_migrations(connection, directory=self.directory))

        with ThreadPoolExecutor(max_workers=2) as pool, self.connect() as blocker:
            blocker.execute("SELECT pg_advisory_xact_lock(1179669588, 2)")
            first = pool.submit(run)
            self.wait_for_lock(pids.get(timeout=5))
            second = pool.submit(run)
            try:
                self.wait_for_lock(pids.get(timeout=5))
            finally:
                blocker.commit()
            self.assertEqual(first.result(timeout=12), (2,))
            self.assertEqual(second.result(timeout=12), ())
        self.assertEqual([row[0] for row in self.history()], [0, 1, 2])

    def test_init_db_records_migrations_and_no_reset_preserves_data(self) -> None:
        with patch("data.init_db.get_connection", side_effect=self.connect):
            init_db(reset=False, seed=False)
            self.connection.execute((FIXTURES / "base.sql").read_bytes())
            history = self.history()
            init_db(reset=False, seed=False)
        self.assertEqual(self.history(), history)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM users").fetchone(), (2,))

    def test_migrations_match_the_current_schema_snapshot(self) -> None:
        self.install()
        constraints = """SELECT c.conrelid::regclass::text, c.conname, pg_get_constraintdef(c.oid)
            FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace
            WHERE n.nspname = 'public' AND c.conrelid <> 'schema_migrations'::regclass
            ORDER BY 1, 2"""
        indexes = """SELECT tablename, indexname, indexdef FROM pg_indexes
            WHERE schemaname = 'public' AND tablename <> 'schema_migrations' ORDER BY 1, 2"""
        columns = """SELECT table_name, ordinal_position, column_name, data_type, udt_name,
                is_nullable, column_default, is_identity, character_maximum_length,
                numeric_precision, numeric_scale
            FROM information_schema.columns WHERE table_schema = 'public' AND table_name <> 'schema_migrations'
            ORDER BY table_name, ordinal_position"""
        actual_constraints = self.connection.execute(constraints).fetchall()
        actual_indexes = self.connection.execute(indexes).fetchall()
        actual_columns = self.connection.execute(columns).fetchall()
        self.connection.execute((MIGRATIONS_DIR / "metadata/reset.sql").read_bytes())
        self.connection.execute((ROOT / "data/schema.sql").read_bytes())
        # A temporary empty history table lets the same query exclude its own metadata.
        self.connection.execute((MIGRATIONS_DIR / "metadata/create_history.sql").read_bytes())
        self.assertEqual(self.connection.execute(constraints).fetchall(), actual_constraints)
        self.assertEqual(self.connection.execute(indexes).fetchall(), actual_indexes)
        self.assertEqual(self.connection.execute(columns).fetchall(), actual_columns)
