"""Precise conflict recognition at statement and commit boundaries."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from psycopg import OperationalError
from psycopg.errors import CheckViolation, ExclusionViolation, UniqueViolation
from psycopg.pq import DiagnosticField

from core.errors.database import DatabaseConflictError, DatabaseError
from data import executor
from data.conflicts import conflict_from
from data.unit_of_work import PostgresUnitOfWork
from repositories.workout_exercise_repository import WorkoutExerciseRepository
from schemas.workout_exercises_schema import WorkoutExerciseCreate, WorkoutExerciseUpdate
from tests.fixtures import ENTRY_ID, EXERCISE_ID, WORKOUT_ID, entry

CONSTRAINTS = (
    ("users_username_key", "users", UniqueViolation),
    ("users_email_key", "users", UniqueViolation),
    ("exercises_visible_name_excl", "exercises", ExclusionViolation),
    ("user_goals_one_active_per_user", "user_goals", UniqueViolation),
    ("workout_exercises_workout_id_order_index_key", "workout_exercises", UniqueViolation),
    ("set_entries_workout_exercise_id_set_number_key", "set_entries", UniqueViolation),
    ("workout_template_exercises_template_order_key", "workout_template_exercises", UniqueViolation),
)


def violation(
    name: str | None = "users_username_key",
    table: str | None = "users",
    error_type: type[UniqueViolation] | type[ExclusionViolation] = UniqueViolation,
    schema: str | None = "public",
) -> UniqueViolation | ExclusionViolation:
    """Construct real driver exceptions without relying on a database connection."""
    info: dict[int, bytes | None] = {
        DiagnosticField.CONSTRAINT_NAME: name.encode() if name else None,
        DiagnosticField.TABLE_NAME: table.encode() if table else None,
        DiagnosticField.SCHEMA_NAME: schema.encode() if schema else None,
    }
    return error_type("private SQL, credentials, and conflicting row details", info=info)


class DatabaseConflictTests(TestCase):
    def test_every_known_constraint_produces_a_safe_typed_conflict(self) -> None:
        for name, table, kind in CONSTRAINTS:
            with self.subTest(constraint=name):
                result = conflict_from(violation(name, table, kind))
                self.assertIsInstance(result, DatabaseConflictError)
                assert result is not None
                self.assertEqual(result.constraint_name, name)
                self.assertNotIn("private", str(result))
                self.assertNotIn(name, str(result))

    def test_wrong_type_schema_table_name_and_message_text_are_not_classified(self) -> None:
        errors = (
            violation("unknown_key"),
            violation(None),
            violation(schema="another_schema"),
            violation(schema=None),
            violation(table="other_table"),
            violation(table=None),
            violation(error_type=ExclusionViolation),
            violation("exercises_visible_name_excl", "exercises", UniqueViolation),
            CheckViolation("users_username_key"),
            OperationalError("users_username_key"),
            RuntimeError("users_username_key"),
        )
        for error in errors:
            with self.subTest(error=error):
                self.assertIsNone(conflict_from(error))

    def test_standalone_insert_and_write_translate_statement_and_commit_conflicts(self) -> None:
        for operation in (executor.execute_insert, executor.execute_write):
            for step in ("execute", "commit"):
                for name, table, kind in CONSTRAINTS:
                    conn = MagicMock()
                    conn.__enter__.return_value = conn
                    cursor = conn.cursor.return_value.__enter__.return_value
                    cursor.fetchone.return_value = (17,)
                    cursor.rowcount = 1
                    error = violation(name, table, kind)
                    getattr(cursor if step == "execute" else conn, step).side_effect = error
                    with (
                        self.subTest(operation=operation, step=step, constraint=name),
                        patch("data.executor.get_connection", return_value=conn),
                        patch("data.executor.logger") as logger,
                        self.assertRaises(DatabaseConflictError) as raised,
                    ):
                        operation("unused SQL", ())
                    self.assertIs(raised.exception.__cause__, error)
                    self.assertEqual(raised.exception.constraint_name, name)
                    logger.exception.assert_not_called()
                    self.assertIs(conn.__exit__.call_args.args[0], kind)

    def test_unknown_constraint_stays_a_database_error_with_original_diagnostics(self) -> None:
        conn = MagicMock()
        conn.__enter__.return_value = conn
        error = violation("unrelated_key")
        conn.cursor.return_value.__enter__.return_value.execute.side_effect = error
        with (
            patch("data.executor.get_connection", return_value=conn),
            patch("data.executor.logger"),
            self.assertRaises(DatabaseError) as raised,
        ):
            executor.execute_write("unused SQL")
        self.assertNotIsInstance(raised.exception, DatabaseConflictError)
        self.assertIs(raised.exception.__cause__, error)

    def test_shared_cursor_writes_translate_conflicts_without_committing(self) -> None:
        for operation in (executor.execute_insert_tx, executor.execute_write_tx):
            cursor = MagicMock()
            error = violation()
            cursor.execute.side_effect = error
            with self.assertRaises(DatabaseConflictError) as raised:
                operation(cursor, "unused SQL")
            self.assertIs(raised.exception.__cause__, error)

    def test_legacy_transaction_cursor_rolls_back_before_translating_conflict(self) -> None:
        conn = MagicMock()
        conn.__enter__.return_value = conn
        error = violation()
        with (
            patch("data.executor.get_connection", return_value=conn),
            self.assertRaises(DatabaseConflictError),
            executor.transaction_cursor(),
        ):
            raise error
        conn.commit.assert_not_called()
        conn.rollback.assert_called_once_with()

    def test_uow_translates_body_and_deferred_commit_conflicts_after_rollback(self) -> None:
        for during_commit in (False, True):
            for name, table, kind in CONSTRAINTS:
                conn = MagicMock()
                error = violation(name, table, kind)
                if during_commit:
                    conn.commit.side_effect = error
                uow = PostgresUnitOfWork()
                with (
                    self.subTest(commit=during_commit, constraint=name),
                    patch("data.unit_of_work.get_connection", return_value=conn),
                    patch.object(uow, "logger") as logger,
                    self.assertRaises(DatabaseConflictError) as raised,
                    uow,
                ):
                    if during_commit:
                        uow.commit()
                    else:
                        raise error
                self.assertIs(raised.exception.__cause__, error)
                conn.rollback.assert_called_once_with()
                conn.close.assert_called_once_with()
                logger.error.assert_not_called()
                logger.exception.assert_not_called()
                with self.assertRaises(DatabaseError):
                    _ = uow.workout_exercise

    def test_workout_repository_does_not_wrap_a_recognized_conflict_as_server_failure(self) -> None:
        cursor = MagicMock()
        cursor.description = [SimpleNamespace(name=name) for name in entry().model_dump()]
        cursor.fetchone.return_value = tuple(entry().model_dump().values())
        repo = WorkoutExerciseRepository(executor.TransactionExecutor(cursor))
        error = violation("workout_exercises_workout_id_order_index_key", "workout_exercises")
        for operation in (
            lambda: repo.create(WORKOUT_ID, WorkoutExerciseCreate(exercise_id=EXERCISE_ID, order_index=0)),
            lambda: repo.update(WORKOUT_ID, ENTRY_ID, WorkoutExerciseUpdate(order_index=1)),
            lambda: repo.delete(WORKOUT_ID, ENTRY_ID),
        ):
            # Reads must still succeed so update reaches its first write.
            def execute(sql: str, _params: tuple[object, ...]) -> None:
                if not sql.startswith("SELECT"):
                    raise error

            cursor.execute.side_effect = execute
            with self.assertRaises(DatabaseConflictError) as raised:
                operation()
            self.assertIs(raised.exception.__cause__, error)
