"""Run with FITNESS_TEST_POSTGRES_DSN pointing to a server allowing test database creation.

The supplied database is never reset or used for application tables. Each run
creates a UUID-named database and removes only that database after testing.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic
from unittest import SkipTest, TestCase
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import ExclusionViolation, UniqueViolation

from core.errors.database import DatabaseConflictError
from core.errors.exercise import ExerciseNameAlreadyExistsError
from core.errors.user import EmailAlreadyExistsError, UsernameAlreadyExistsError
from data.unit_of_work import PostgresUnitOfWork
from repositories.exercise_repository import ExerciseRepository
from repositories.set_entry_repository import SetEntryRepository
from repositories.user_goals_repository import UserGoalsRepository
from repositories.user_repository import UserRepository
from repositories.workout_exercise_repository import WorkoutExerciseRepository
from repositories.workout_repository import WorkoutRepository
from schemas.exercise_schema import ExerciseCreate, ExerciseUpdate
from schemas.set_entry_schema import SetEntryCreate, SetEntryUpdate
from schemas.user_goals_schema import UserGoalCreate, UserGoalUpdate
from schemas.user_schema import UserCreate, UserUpdate
from schemas.workout_exercises_schema import WorkoutExerciseCreate, WorkoutExerciseUpdate
from services.exercise_service import ExerciseService
from services.set_entry_service import SetEntryService
from services.user_goals_service import UserGoalsService
from services.user_service import UserService
from services.workout_exercise_service import WorkoutExerciseService
from tests.fixtures import goal, user

ROOT = Path(__file__).resolve().parents[2]
ORDER_CONSTRAINTS = (
    ("workout_exercises", "workout_exercises_workout_id_order_index_key"),
    ("set_entries", "set_entries_workout_exercise_id_set_number_key"),
    ("workout_template_exercises", "workout_template_exercises_template_order_key"),
)


class PostgreSQLInvariantTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.admin_dsn = os.environ.get("FITNESS_TEST_POSTGRES_DSN", "")
        if not cls.admin_dsn:
            raise SkipTest("Set FITNESS_TEST_POSTGRES_DSN to run PostgreSQL integration tests")  # noqa: TRY003
        cls.database_name = f"fitness_invariants_test_{uuid4().hex}"
        cls.dsn = make_conninfo(cls.admin_dsn, dbname=cls.database_name)
        with psycopg.connect(cls.admin_dsn, autocommit=True) as admin:
            admin.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(cls.database_name))
            )
        cls.addClassCleanup(cls.drop_database)
        with psycopg.connect(cls.dsn) as connection:
            connection.execute((ROOT / "data/schema.sql").read_bytes())

    @classmethod
    def drop_database(cls) -> None:
        # The name is generated above, never taken from the supplied DSN.
        if not cls.database_name.startswith("fitness_invariants_test_"):
            raise RuntimeError("Refusing to remove a database outside the test namespace")  # noqa: TRY003
        with psycopg.connect(cls.admin_dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(cls.database_name)))

    def setUp(self) -> None:
        self.connection = psycopg.connect(self.dsn, autocommit=True)
        self.addCleanup(self.connection.close)
        self.connection.execute("TRUNCATE users RESTART IDENTITY CASCADE")
        self.connection.execute("""
            INSERT INTO users (id, username, email, first_name, last_name, date_of_birth, password_hash)
            OVERRIDING SYSTEM VALUE VALUES
                (7, 'owner', 'owner@example.com', 'Test', 'Owner', '2000-01-01', 'hash'),
                (8, 'other', 'other@example.com', 'Test', 'Other', '2000-01-01', 'hash');
            SELECT setval(pg_get_serial_sequence('users', 'id'), 100);
            INSERT INTO exercises (id, name, muscle_group, is_compound, is_custom, created_by)
            OVERRIDING SYSTEM VALUE VALUES
                (13, 'Global', 'legs', TRUE, FALSE, NULL),
                (19, 'Custom', 'legs', TRUE, TRUE, 7);
            SELECT setval(pg_get_serial_sequence('exercises', 'id'), 100);
            INSERT INTO workouts (id, user_id, name, workout_date)
            OVERRIDING SYSTEM VALUE VALUES (11, 7, 'Workout', '2026-01-01'), (12, 8, 'Other', '2026-01-01');
        """)
        self.enterContext(patch("data.executor.get_connection", side_effect=lambda: psycopg.connect(self.dsn)))
        self.enterContext(
            patch("data.unit_of_work.get_connection", side_effect=lambda: psycopg.connect(self.dsn))
        )

    def add_exercise(self, name: str, owner: int | None) -> None:
        self.connection.execute(
            "INSERT INTO exercises (name, muscle_group, is_compound, is_custom, created_by) "
            "VALUES (%s, 'legs', TRUE, %s, %s)",
            (name, owner is not None, owner),
        )

    def seed_entries(self) -> None:
        self.connection.execute("""
            INSERT INTO workout_exercises (id, workout_id, exercise_id, order_index)
            OVERRIDING SYSTEM VALUE VALUES (17, 11, 13, 0), (18, 11, 19, 1), (19, 11, 13, 2);
            SELECT setval(pg_get_serial_sequence('workout_exercises', 'id'), 100);
            INSERT INTO set_entries (id, workout_exercise_id, set_number, reps, weight)
            OVERRIDING SYSTEM VALUE VALUES (31, 17, 1, 5, 20), (32, 17, 2, 5, 20), (33, 17, 3, 5, 20);
            SELECT setval(pg_get_serial_sequence('set_entries', 'id'), 100);
        """)

    def test_exercise_visibility_names_and_case_sensitivity(self) -> None:
        self.add_exercise("Shared", 7)
        self.add_exercise("Shared", 8)
        self.add_exercise("global", 7)  # Exact, case-sensitive comparison remains intentional.
        for name, owner in (("Shared", 7), ("Global", 7), ("Global", None), ("Shared", None)):
            with self.subTest(name=name, owner=owner), self.assertRaises(ExclusionViolation) as raised:
                self.add_exercise(name, owner)
            self.assertEqual(raised.exception.diag.constraint_name, "exercises_visible_name_excl")
        with self.assertRaises(ExclusionViolation):
            self.connection.execute("UPDATE exercises SET name = 'Global' WHERE id = 19")
        self.connection.execute("UPDATE exercises SET name = name WHERE id = 19")

    def test_account_deletion_cannot_publish_conflicting_orphaned_custom_names(self) -> None:
        self.add_exercise("Shared", 7)
        self.add_exercise("Shared", 8)
        with self.assertRaises(ExclusionViolation):
            self.connection.execute("DELETE FROM users WHERE id = 7")
        self.assertEqual(self.connection.execute("SELECT count(*) FROM users WHERE id = 7").fetchone(), (1,))

    def test_one_active_goal_and_multiple_inactive_goals(self) -> None:
        statement = """INSERT INTO user_goals
            (user_id, daily_calorie_target, protein_target, carbs_target, fat_target,
             weekly_workout_target, target_body_weight, start_date, is_active)
            VALUES (%s, 2000, 100, 200, 70, 3, 75, '2026-01-01', %s)"""
        for owner, active in ((7, True), (7, False), (7, False), (8, True)):
            self.connection.execute(statement, (owner, active))
        with self.assertRaises(UniqueViolation) as raised:
            self.connection.execute(statement, (7, True))
        self.assertEqual(raised.exception.diag.constraint_name, "user_goals_one_active_per_user")
        with self.assertRaises(UniqueViolation):
            self.connection.execute(
                "UPDATE user_goals SET is_active = TRUE WHERE user_id = 7 AND NOT is_active"
            )

    def test_goal_service_activation_and_replacement_satisfy_the_unique_active_index(self) -> None:
        service = UserGoalsService(UserGoalsRepository(), PostgresUnitOfWork())
        data = UserGoalCreate.model_validate(goal().model_dump())
        first = service.create(7, data.model_copy(update={"is_active": True}))
        second = service.create(7, data.model_copy(update={"is_active": False}))
        for target in (second.id, first.id, second.id):
            self.assertTrue(service.activate_goal(7, target).is_active)
            self.assertEqual(
                self.connection.execute("SELECT id FROM user_goals WHERE user_id = 7 AND is_active").fetchall(),
                [(target,)],
            )
        self.assertTrue(service.update(7, first.id, UserGoalUpdate(is_active=True)).is_active)
        replacement = service.create(7, data.model_copy(update={"is_active": True}))
        self.assertEqual(
            self.connection.execute("SELECT id FROM user_goals WHERE user_id = 7 AND is_active").fetchall(),
            [(replacement.id,)],
        )
        self.assertFalse(service.deactivate_goal(7, replacement.id).is_active)

    def test_real_user_and_exercise_conflicts_survive_stale_preflight_checks(self) -> None:
        users = UserRepository()
        service = UserService(users)
        self.enterContext(patch.object(users, "username_exists", return_value=False))
        self.enterContext(patch.object(users, "email_exists", return_value=False))
        self.enterContext(patch("services.user_service.hash_password", return_value="hash"))
        for username, email, error in (
            ("owner", "new@example.com", UsernameAlreadyExistsError),
            ("newowner", "owner@example.com", EmailAlreadyExistsError),
        ):
            data = UserCreate.model_validate(
                {**user().model_dump(), "username": username, "email": email, "password": "Original123!"}
            )
            with self.subTest(error=error), self.assertRaises(error):
                service.register_user(data)
        with self.assertRaises(EmailAlreadyExistsError):
            service.update_my_profile(user(), UserUpdate(email="other@example.com"))
        exercises = ExerciseRepository()
        service_exercises = ExerciseService(exercises)
        self.enterContext(patch.object(exercises, "name_exists_visible", return_value=False))
        with self.assertRaises(ExerciseNameAlreadyExistsError):
            service_exercises.create(7, ExerciseCreate(name="Global", muscle_group="legs", is_compound=True))
        with self.assertRaises(ExerciseNameAlreadyExistsError):
            service_exercises.update(7, 19, ExerciseUpdate(name="Global"))

    def test_duplicate_sibling_positions_fail_at_commit_and_rollback(self) -> None:
        self.seed_entries()
        for statement, constraint in (
            ("UPDATE workout_exercises SET order_index = 0 WHERE id = 18", ORDER_CONSTRAINTS[0][1]),
            ("UPDATE set_entries SET set_number = 1 WHERE id = 32", ORDER_CONSTRAINTS[1][1]),
        ):
            with psycopg.connect(self.dsn) as connection:
                # The statement succeeds; commit must reject the final state.
                connection.execute(statement.encode())
                with self.assertRaises(UniqueViolation) as raised:
                    connection.commit()
                self.assertEqual(raised.exception.diag.constraint_name, constraint)
                connection.rollback()
        self.assertEqual(
            self.connection.execute("SELECT order_index FROM workout_exercises WHERE id = 18").fetchone(), (1,)
        )
        self.assertEqual(
            self.connection.execute("SELECT set_number FROM set_entries WHERE id = 32").fetchone(), (2,)
        )

    def test_workout_and_set_service_moves_inserts_and_deletes_work_with_deferred_constraints(self) -> None:
        self.seed_entries()
        entries = WorkoutExerciseRepository()
        workouts = WorkoutRepository()
        service = WorkoutExerciseService(entries, workouts, PostgresUnitOfWork())
        service.update(7, 11, 17, WorkoutExerciseUpdate(order_index=2))
        service.update(7, 11, 17, WorkoutExerciseUpdate(order_index=0))
        created = service.create(7, 11, WorkoutExerciseCreate(exercise_id=13, order_index=1))
        service.delete(7, 11, created.id)
        self.assertEqual([item.order_index for item in service.list_by_workout(7, 11)], [0, 1, 2])
        sets = SetEntryService(SetEntryRepository(), entries, workouts, PostgresUnitOfWork())
        sets.update(7, 17, 31, SetEntryUpdate(set_number=3))
        sets.update(7, 17, 31, SetEntryUpdate(set_number=1))
        created_set = sets.create(7, SetEntryCreate(workout_exercise_id=17, set_number=2, reps=0, weight=0))
        sets.delete(7, 17, created_set.id)
        self.assertEqual([item.set_number for item in sets.list_by_workout_exercise(7, 17)], [1, 2, 3])

    def test_uow_translates_deferred_commit_conflict_and_restores_all_changes(self) -> None:
        self.seed_entries()
        with self.assertRaises(DatabaseConflictError) as raised, PostgresUnitOfWork() as uow:
            uow.set_entry.update_in_workout_exercise(17, 32, SetEntryUpdate(set_number=1))
            uow.commit()
        self.assertEqual(raised.exception.constraint_name, ORDER_CONSTRAINTS[1][1])
        self.assertEqual(
            self.connection.execute("SELECT set_number FROM set_entries WHERE id = 32").fetchone(), (2,)
        )

    def test_template_positions_are_unique_only_within_their_parent(self) -> None:
        self.connection.execute("""
            INSERT INTO workout_templates (id, user_id, name) OVERRIDING SYSTEM VALUE
                VALUES (51, 7, 'First'), (52, 8, 'Second');
            INSERT INTO workout_template_exercises (workout_template_id, exercise_id, order_index)
                VALUES (51, 13, 0), (52, 13, 0);
        """)
        with psycopg.connect(self.dsn) as connection:
            connection.execute("""INSERT INTO workout_template_exercises
                (workout_template_id, exercise_id, order_index) VALUES (51, 13, 0)""")
            with self.assertRaises(UniqueViolation) as raised:
                connection.commit()
            connection.rollback()
        self.assertEqual(raised.exception.diag.constraint_name, ORDER_CONSTRAINTS[2][1])

    def wait_for_lock(self, pid: int) -> None:
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = self.connection.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (pid,)
            ).fetchone()
            if state == ("Lock",):
                return
            Event().wait(0.01)
        self.fail("Second writer did not wait on the database constraint")

    def test_concurrent_identity_and_visibility_conflicts_are_enforced(self) -> None:
        user_insert = """INSERT INTO users
            (username, email, first_name, last_name, date_of_birth, password_hash)
            VALUES (%s, %s, 'Test', 'User', '2000-01-01', 'hash')"""
        exercise_insert = """INSERT INTO exercises (name, muscle_group, is_compound, created_by)
            VALUES (%s, 'legs', TRUE, %s)"""
        goal_insert = """INSERT INTO user_goals
            (user_id, daily_calorie_target, protein_target, carbs_target, fat_target,
             weekly_workout_target, target_body_weight, start_date, is_active)
            VALUES (%s, 2000, 100, 200, 70, 3, 75, '2026-01-01', TRUE)"""
        for statement, first, second, error_type, constraint in (
            (
                user_insert,
                ("race", "first@example.com"),
                ("race", "second@example.com"),
                UniqueViolation,
                "users_username_key",
            ),
            (
                user_insert,
                ("email1", "race@example.com"),
                ("email2", "race@example.com"),
                UniqueViolation,
                "users_email_key",
            ),
            (
                exercise_insert,
                ("Concurrent", None),
                ("Concurrent", 7),
                ExclusionViolation,
                "exercises_visible_name_excl",
            ),
            (
                exercise_insert,
                ("Reverse", 7),
                ("Reverse", None),
                ExclusionViolation,
                "exercises_visible_name_excl",
            ),
            (
                exercise_insert,
                ("Same owner", 7),
                ("Same owner", 7),
                ExclusionViolation,
                "exercises_visible_name_excl",
            ),
            (goal_insert, (7,), (7,), UniqueViolation, "user_goals_one_active_per_user"),
        ):
            with self.subTest(constraint=constraint), psycopg.connect(self.dsn) as first_connection:
                first_connection.execute(statement.encode(), first)
                pid_queue: Queue[int] = Queue()

                def competing_write(
                    query: str = statement,
                    values: tuple[object, ...] = second,
                    queue: Queue[int] = pid_queue,
                ) -> None:
                    with psycopg.connect(self.dsn, options="-c statement_timeout=7000") as second_connection:
                        queue.put(second_connection.info.backend_pid)
                        second_connection.execute(query.encode(), values)

                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(competing_write)
                    try:
                        self.wait_for_lock(pid_queue.get(timeout=5))
                    finally:
                        first_connection.commit()
                    with self.assertRaises(error_type) as raised:
                        future.result(timeout=10)
                self.assertEqual(raised.exception.diag.constraint_name, constraint)

    def test_upgrade_rejects_conflicting_old_data_without_repairing_or_deleting_it(self) -> None:
        self.seed_entries()
        with self.connection.transaction():
            for table, constraint in (*ORDER_CONSTRAINTS, ("exercises", "exercises_visible_name_excl")):
                self.connection.execute(
                    sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                        sql.Identifier(table), sql.Identifier(constraint)
                    )
                )
            self.connection.execute("DROP INDEX user_goals_one_active_per_user")
            self.connection.execute("UPDATE workout_exercises SET order_index = 0 WHERE id = 18")
            with self.assertRaises(UniqueViolation), self.connection.transaction():
                self.connection.execute((ROOT / "data/migrations/001_enforce_invariants.sql").read_bytes())
            self.assertEqual(
                self.connection.execute(
                    "SELECT count(*) FROM workout_exercises WHERE workout_id = 11 AND order_index = 0"
                ).fetchone(),
                (2,),
            )
            self.assertEqual(
                self.connection.execute(
                    "SELECT count(*) FROM pg_indexes WHERE indexname = 'user_goals_one_active_per_user'"
                ).fetchone(),
                (0,),
            )
            raise psycopg.Rollback()  # Restore this test's schema and rows without committing any changes.

    def test_upgrade_matches_fresh_schema_and_preserves_existing_data(self) -> None:
        self.seed_entries()
        with psycopg.connect(self.dsn) as connection:
            for table, constraint in (*ORDER_CONSTRAINTS, ("exercises", "exercises_visible_name_excl")):
                connection.execute(
                    sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                        sql.Identifier(table), sql.Identifier(constraint)
                    )
                )
            connection.execute("DROP INDEX user_goals_one_active_per_user")
            connection.execute((ROOT / "data/migrations/001_enforce_invariants.sql").read_bytes())
        for _table, constraint in ORDER_CONSTRAINTS:
            self.assertEqual(
                self.connection.execute(
                    "SELECT condeferrable, condeferred FROM pg_constraint WHERE conname = %s", (constraint,)
                ).fetchone(),
                (True, True),
            )
        self.assertEqual(self.connection.execute("SELECT count(*) FROM set_entries").fetchone(), (3,))
