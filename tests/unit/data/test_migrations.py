"""Migration asset validation, immutable history, transaction ownership, and CLI behavior."""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from psycopg.errors import UniqueViolation
from psycopg.pq import TransactionStatus

from core.errors.migrations import MigrationError
from data.migrate import MigrationStatus, apply_migrations, main, migration_status
from data.migration_loader import discover_migrations


class MigrationFilesTests(TestCase):
    def setUp(self) -> None:
        self.directory = Path(
            self.enterContext(TemporaryDirectory(prefix=".tmp_migration_tests_", dir=Path.cwd()))
        )

    def write(self, name: str, sql: str) -> Path:
        path = self.directory / name
        path.write_text(sql, encoding="utf-8")
        return path

    def test_numeric_order_metadata_directories_and_portable_line_endings(self) -> None:
        self.write("010_later.sql", "SELECT 10;")
        path = self.write("002_earlier.sql", "SELECT 2;\nSELECT 3;\n")
        (self.directory / "metadata").mkdir()
        (self.directory / "metadata" / "lock.sql").write_text("SELECT 1;")
        first = discover_migrations(self.directory)
        self.assertEqual([migration.version for migration in first], [2, 10])
        path.write_bytes(b"SELECT 2;\r\nSELECT 3;\r\n")
        self.assertEqual(discover_migrations(self.directory), first)

    def test_missing_empty_and_invalid_utf8_assets_are_rejected(self) -> None:
        with self.assertRaises(MigrationError):
            discover_migrations(self.directory / "missing")
        with self.assertRaises(MigrationError):
            discover_migrations(self.directory)
        path = self.directory / "000_initial.sql"
        for contents in (b"", b" \n-- comment\n/* nested /* block */ comment */", b"\xff"):
            with self.subTest(contents=contents):
                path.write_bytes(contents)
                with self.assertRaises(MigrationError):
                    discover_migrations(self.directory)

    def test_invalid_filenames_and_oversized_versions_are_rejected(self) -> None:
        for name in (
            "notes.sql",
            "01_short.sql",
            "001_Bad.sql",
            "001_missing-name.sql",
            "9999999999999999999999_big.sql",
        ):
            with self.subTest(name=name):
                path = self.write(name, "SELECT 1;")
                with self.assertRaises(MigrationError):
                    discover_migrations(self.directory)
                path.unlink()

    def test_equivalent_numeric_versions_are_duplicates(self) -> None:
        self.write("001_first.sql", "SELECT 1;")
        self.write("0001_second.sql", "SELECT 2;")
        with self.assertRaises(MigrationError):
            discover_migrations(self.directory)

    def test_top_level_transaction_control_is_rejected_before_execution(self) -> None:
        for control in (
            "BEGIN",
            "BEGIN WORK",
            "START TRANSACTION",
            "COMMIT",
            "END",
            "ROLLBACK",
            "ABORT",
            "SAVEPOINT example",
            "RELEASE SAVEPOINT example",
            "PREPARE TRANSACTION 'example'",
        ):
            with self.subTest(control=control):
                self.write("000_initial.sql", f"/* preamble */ SELECT 1; -- comment\n{control};")
                with self.assertRaises(MigrationError):
                    discover_migrations(self.directory)

    def test_comments_quoted_values_and_dollar_bodies_do_not_trigger_control_rejection(self) -> None:
        source = """
            -- COMMIT;
            /* ROLLBACK; /* BEGIN; */ END; */
            SELECT 'COMMIT; it''s safe', E'escaped\\\' COMMIT;', "COMMIT";
            DO $body$ BEGIN RAISE NOTICE 'COMMIT'; END; $body$;
            DO $$ BEGIN NULL; END; $$;
        """
        self.write("000_initial.sql", source)
        self.assertEqual(len(discover_migrations(self.directory)), 1)

    def test_unterminated_quotes_comments_and_dollar_bodies_are_rejected(self) -> None:
        for source in ("/* open", "SELECT 'open", 'SELECT "open', "DO $tag$ BEGIN NULL;"):
            with self.subTest(source=source):
                self.write("000_initial.sql", source)
                with self.assertRaises(MigrationError):
                    discover_migrations(self.directory)


class MigrationRunnerTests(TestCase):
    def setUp(self) -> None:
        self.directory = Path(
            self.enterContext(TemporaryDirectory(prefix=".tmp_migration_tests_", dir=Path.cwd()))
        )
        (self.directory / "000_initial.sql").write_text("CREATE TABLE migration_first (id INTEGER);")
        (self.directory / "001_next.sql").write_text("CREATE TABLE migration_second (id INTEGER);")
        self.migrations = discover_migrations(self.directory)
        self.connection = MagicMock()
        self.connection.info.transaction_status = TransactionStatus.IDLE
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value = (False, False)
        self.cursor.fetchall.return_value = []
        self.transaction = self.connection.transaction.return_value
        self.logger = self.enterContext(patch("data.migrate.logger"))

    def record(self, index: int, *, baseline: bool = False) -> tuple[object, ...]:
        migration = self.migrations[index]
        return migration.version, migration.filename, migration.checksum, datetime.now(UTC), baseline

    def test_pending_files_are_executed_after_lock_and_recorded_in_order(self) -> None:
        actual = apply_migrations(self.connection, directory=self.directory)
        self.assertEqual(actual, self.migrations)
        queries = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertIn(b"pg_advisory_xact_lock", queries[0])
        self.assertLess(queries.index(self.migrations[0].sql), queries.index(self.migrations[1].sql))
        records = [call.args[1] for call in self.cursor.execute.call_args_list if len(call.args) == 2]
        self.assertEqual(
            records, [(item.version, item.filename, item.checksum, False) for item in self.migrations]
        )
        self.connection.close.assert_not_called()
        self.transaction.__exit__.assert_called_once_with(None, None, None)

    def test_already_applied_files_are_not_reexecuted(self) -> None:
        self.cursor.fetchone.return_value = (True, True)
        self.cursor.fetchall.return_value = [self.record(0), self.record(1)]
        self.assertEqual(apply_migrations(self.connection, directory=self.directory), ())
        queries = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertTrue(all(migration.sql not in queries for migration in self.migrations))
        self.logger.info.assert_not_called()

    def test_unknown_renamed_modified_missing_and_invalid_history_rows_are_rejected(self) -> None:
        first = self.record(0)
        cases: tuple[list[tuple[object, ...]], ...] = (
            [self.record(1)],
            [(999, *first[1:])],
            [(0, "000_renamed.sql", *first[2:])],
            [(0, first[1], "changed", *first[3:])],
            [(0, *first[1:3], "bad timestamp", False)],
            [(0, *first[1:4], "bad flag")],
            [first, self.record(1), (2, "002_unknown.sql", "hash", datetime.now(UTC), False)],
            [(0,)],
        )
        for records in cases:
            with self.subTest(records=records):
                self.cursor.reset_mock()
                self.cursor.fetchall.return_value = records
                with self.assertRaises(MigrationError):
                    apply_migrations(self.connection, directory=self.directory)
                self.assertTrue(
                    all(call.args[0] != self.migrations[1].sql for call in self.cursor.execute.call_args_list)
                )

    def test_existing_untracked_schema_requires_explicit_baseline(self) -> None:
        self.cursor.fetchone.return_value = (False, True)
        with self.assertRaisesRegex(MigrationError, "--baseline"):
            apply_migrations(self.connection, directory=self.directory)
        self.assertIs(self.transaction.__exit__.call_args.args[0], MigrationError)

    def test_baseline_stamps_old_files_and_executes_only_pending_files(self) -> None:
        self.cursor.fetchone.return_value = (False, True)
        actual = apply_migrations(self.connection, directory=self.directory, baseline=0)
        self.assertEqual(actual, (self.migrations[1],))
        queries = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertNotIn(self.migrations[0].sql, queries)
        records = [call.args[1] for call in self.cursor.execute.call_args_list if len(call.args) == 2]
        self.assertEqual([record[-1] for record in records], [True, False])

    def test_baseline_rejects_unknown_versions_empty_schemas_and_existing_history(self) -> None:
        with self.assertRaises(MigrationError):
            apply_migrations(self.connection, directory=self.directory, baseline=42)
        self.cursor.execute.assert_not_called()
        with self.assertRaises(MigrationError):
            apply_migrations(self.connection, directory=self.directory, baseline=0)
        self.cursor.fetchone.return_value = (True, True)
        self.cursor.fetchall.return_value = [self.record(0)]
        with self.assertRaises(MigrationError):
            apply_migrations(self.connection, directory=self.directory, baseline=0)

    def test_sql_failure_and_commit_failure_preserve_cause_and_never_log_success(self) -> None:
        for during_commit in (False, True):
            failure = UniqueViolation("private SQL details")
            self.cursor.execute.side_effect = None
            self.transaction.__exit__.side_effect = None
            if during_commit:
                self.transaction.__exit__.side_effect = failure
            else:

                def execute(query: bytes, _params: tuple[object, ...] = (), error: Exception = failure) -> None:
                    if query == self.migrations[1].sql:
                        raise error

                self.cursor.execute.side_effect = execute
            with self.subTest(commit=during_commit), self.assertRaises(MigrationError) as raised:
                apply_migrations(self.connection, directory=self.directory)
            self.assertIs(raised.exception.__cause__, failure)
            self.logger.info.assert_not_called()

    def test_success_logs_follow_transaction_exit(self) -> None:
        events = Mock()
        events.attach_mock(self.transaction.__exit__, "exit")
        events.attach_mock(self.logger.info, "success")
        apply_migrations(self.connection, directory=self.directory)
        self.assertEqual([call[0] for call in events.mock_calls], ["exit", "success", "success"])

    def test_status_never_creates_history_and_distinguishes_baselines(self) -> None:
        self.assertEqual(
            [item.state for item in migration_status(self.connection, directory=self.directory)],
            ["pending", "pending"],
        )
        self.assertEqual(self.cursor.execute.call_count, 1)
        self.cursor.fetchone.return_value = (True, True)
        self.cursor.fetchall.return_value = [self.record(0, baseline=True)]
        self.assertEqual(
            [item.state for item in migration_status(self.connection, directory=self.directory)],
            ["baseline", "pending"],
        )

    def test_apply_and_status_refuse_to_nest_inside_an_application_transaction(self) -> None:
        for state in (TransactionStatus.INTRANS, TransactionStatus.INERROR, TransactionStatus.ACTIVE):
            self.connection.info.transaction_status = state
            for operation in (apply_migrations, migration_status):
                with self.subTest(state=state), self.assertRaises(MigrationError):
                    operation(self.connection, directory=self.directory)
        self.connection.transaction.assert_not_called()


class MigrationCliTests(TestCase):
    def setUp(self) -> None:
        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection
        self.connect = self.enterContext(patch("data.migrate.get_connection", return_value=self.connection))
        self.configure = self.enterContext(patch("data.migrate.configure_logging"))
        self.apply = self.enterContext(patch("data.migrate.apply_migrations", return_value=()))
        self.status = self.enterContext(patch("data.migrate.migration_status", return_value=()))
        self.output = self.enterContext(patch("sys.stdout", new_callable=StringIO))

    def test_apply_and_baseline_configure_logging_before_database_access(self) -> None:
        calls = Mock()
        calls.attach_mock(self.configure, "logging")
        calls.attach_mock(self.connect, "connect")
        self.assertEqual(main(["--baseline", "001"]), 0)
        self.assertEqual([item[0] for item in calls.mock_calls], ["logging", "connect"])
        self.apply.assert_called_once_with(self.connection, baseline=1)
        self.connection.__exit__.assert_called_once_with(None, None, None)

    def test_status_prints_states_without_applying_migrations(self) -> None:
        migration = discover_migrations()[0]
        self.status.return_value = (MigrationStatus(migration),)
        self.assertEqual(main(["--status"]), 0)
        self.assertIn("000 pending", self.output.getvalue())
        self.apply.assert_not_called()

    def test_failure_returns_nonzero_and_connection_is_closed(self) -> None:
        self.apply.side_effect = MigrationError.invalid_history("changed")
        with self.assertLogs("data.migrate", level="ERROR"):
            self.assertEqual(main([]), 1)
        self.connection.__exit__.assert_called_once()

    def test_invalid_arguments_never_connect_to_a_database(self) -> None:
        with patch("sys.stderr", new_callable=StringIO), self.assertRaises(SystemExit) as raised:
            main(["--status", "--baseline", "001"])
        self.assertEqual(raised.exception.code, 2)
        self.connect.assert_not_called()
