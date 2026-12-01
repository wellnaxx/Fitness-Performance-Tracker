"""Real PostgreSQL transaction boundaries shared across all UoW repositories."""

from psycopg.errors import CheckViolation

from core.errors.database import DatabaseConflictError, DatabaseError
from data.unit_of_work import PostgresUnitOfWork
from repositories.set_entry_repository import SetEntryRepository
from repositories.user_goals_repository import UserGoalsRepository
from repositories.workout_exercise_repository import WorkoutExerciseRepository
from schemas.set_entry_schema import SetEntryUpdate
from schemas.user_goals_schema import UserGoalCreate, UserGoalUpdate
from schemas.workout_exercises_schema import WorkoutExerciseUpdate
from tests.fixtures import goal
from tests.integration.support import PostgresIntegrationTestCase


class PostgreSQLUnitOfWorkTests(PostgresIntegrationTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.seed_entries()
        self.data = UserGoalCreate.model_validate(goal().model_dump()).model_copy(update={"is_active": False})

    def change_all_repositories(self, uow: PostgresUnitOfWork) -> int:
        """Modify three resources without committing; return the new goal ID."""
        self.assertTrue(uow.goals.lock_for_user(7))
        self.assertTrue(uow.workout_exercise.lock_for_workout(7, 11))
        self.assertTrue(uow.set_entry.lock_for_workout_exercise(17))
        created = uow.goals.create(7, self.data)
        uow.workout_exercise.update(11, 17, WorkoutExerciseUpdate(order_index=2))
        uow.set_entry.update_in_workout_exercise(17, 31, SetEntryUpdate(reps=9))
        return created.id

    def assert_original_rows(self, goal_id: int) -> None:
        self.assertIsNone(UserGoalsRepository().get_by_id(goal_id))
        self.assertEqual([item.id for item in WorkoutExerciseRepository().list_by_workout(11)], [17, 18, 19])
        current = SetEntryRepository().get_by_id(31)
        assert current is not None
        self.assertEqual(current.reps, 5)

    def test_uncommitted_exit_rolls_back_changes_across_all_repositories(self) -> None:
        with PostgresUnitOfWork() as uow:
            goal_id = self.change_all_repositories(uow)
        self.assert_original_rows(goal_id)

    def test_commit_makes_all_three_resources_visible_to_other_connections(self) -> None:
        with PostgresUnitOfWork() as uow:
            goal_id = self.change_all_repositories(uow)
            self.assertIsNone(UserGoalsRepository().get_by_id(goal_id))
            uow.commit()
        self.assertIsNotNone(UserGoalsRepository().get_by_id(goal_id))
        self.assertEqual([item.id for item in WorkoutExerciseRepository().list_by_workout(11)], [18, 19, 17])
        current = SetEntryRepository().get_by_id(31)
        assert current is not None
        self.assertEqual(current.reps, 9)

    def test_explicit_rollback_discards_all_writes(self) -> None:
        with PostgresUnitOfWork() as uow:
            goal_id = self.change_all_repositories(uow)
            uow.rollback()
        self.assert_original_rows(goal_id)

    def test_driver_constraint_error_rolls_back_other_repository_writes(self) -> None:
        goal_id = 0
        with self.assertRaises(DatabaseError) as raised, PostgresUnitOfWork() as uow:
            goal_id = self.change_all_repositories(uow)
            invalid = SetEntryUpdate(reps=1).model_copy(update={"reps": -1})
            uow.set_entry.update_in_workout_exercise(17, 31, invalid)
        self.assertIsInstance(raised.exception.__cause__, CheckViolation)
        self.assert_original_rows(goal_id)

    def test_deferred_conflict_rolls_back_all_repositories_at_commit(self) -> None:
        goal_id = 0
        with self.assertRaises(DatabaseConflictError), PostgresUnitOfWork() as uow:
            goal_id = self.change_all_repositories(uow)
            uow.set_entry.update_in_workout_exercise(17, 32, SetEntryUpdate(set_number=1))
            uow.commit()
        self.assert_original_rows(goal_id)

    def test_contexts_share_one_connection_close_it_and_reset_commit_state_on_reuse(self) -> None:
        uow = PostgresUnitOfWork()
        active_backends = (
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
        )
        with uow:
            goal_id = self.change_all_repositories(uow)
            self.assertEqual(len(self.connection.execute(active_backends).fetchall()), 1)
            uow.commit()
        self.wait_for_no_other_backends()
        with uow:
            uow.goals.update(goal_id, UserGoalUpdate(weekly_workout_target=0))
        current = UserGoalsRepository().get_by_id(goal_id)
        assert current is not None
        self.assertEqual(current.weekly_workout_target, self.data.weekly_workout_target)
        self.wait_for_no_other_backends()
        for repository in ("goals", "set_entry", "workout_exercise"):
            with self.assertRaises(DatabaseError):
                getattr(uow, repository)
