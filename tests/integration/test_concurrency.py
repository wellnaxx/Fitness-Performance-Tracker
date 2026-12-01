"""Prove row-lock ordering with independent connections and server-observed lock waits."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from typing import TYPE_CHECKING
from unittest.mock import patch

from core.errors.set_entry import SetEntryValidationError
from core.errors.workout_exercise import WorkoutExerciseNotFoundError, WorkoutExerciseValidationError
from data.unit_of_work import PostgresUnitOfWork
from repositories.exercise_repository import ExerciseRepository
from repositories.set_entry_repository import SetEntryRepository
from repositories.user_goals_repository import UserGoalsRepository
from repositories.workout_exercise_repository import WorkoutExerciseRepository
from repositories.workout_repository import WorkoutRepository
from schemas.exercise_schema import ExerciseUpdate
from schemas.set_entry_schema import SetEntryCreate, SetEntryUpdate
from schemas.user_goals_schema import UserGoalCreate
from schemas.workout_exercises_schema import WorkoutExerciseCreate, WorkoutExerciseUpdate
from services.set_entry_service import SetEntryService
from services.user_goals_service import UserGoalsService
from services.workout_exercise_service import WorkoutExerciseService
from tests.fixtures import goal
from tests.integration.support import PostgresIntegrationTestCase

if TYPE_CHECKING:
    from collections.abc import Callable

    from psycopg import Connection

    from data.executor import Row


class PostgreSQLConcurrencyTests(PostgresIntegrationTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.entries = WorkoutExerciseRepository()
        self.workouts = WorkoutRepository()
        self.sets = SetEntryRepository()
        self.entry_service = WorkoutExerciseService(self.entries, self.workouts, PostgresUnitOfWork())
        self.set_service = SetEntryService(self.sets, self.entries, self.workouts, PostgresUnitOfWork())

    def run_waiting[T](
        self,
        owner: PostgresUnitOfWork,
        operation: Callable[[], T],
        connection_target: str = "data.unit_of_work.get_connection",
        *,
        rollback: bool = False,
    ) -> T:
        """Observe the competitor blocked in PostgreSQL before releasing the owning transaction.

        Args:
            owner: Unit of work already holding the relevant parent or catalog lock.
            operation: Service/repository operation using its own connection and transaction.
            connection_target: Factory used by the competing operation.
            rollback: Release the owner's lock by rolling back instead of committing.

        Returns:
            The competitor's result after the owner releases its lock and the competitor finishes.

        Raises:
            Exception: Propagates operation/commit failures; the database bounds statement waits.
        """
        pids: Queue[int] = Queue()

        def connect() -> Connection[Row]:
            connection = self.connect()
            pids.put(connection.info.backend_pid)
            return connection

        with ThreadPoolExecutor(max_workers=1) as pool, patch(connection_target, side_effect=connect):
            future = pool.submit(operation)
            try:
                self.wait_for_lock(pids.get(timeout=5))
                self.assertFalse(future.done())
            finally:
                try:
                    if rollback:
                        owner.rollback()
                    else:
                        owner.commit()
                except BaseException:
                    owner.rollback()
                    raise
            return future.result(timeout=12)

    def test_two_inserts_into_an_empty_workout_serialize_and_keep_unique_order(self) -> None:
        data = WorkoutExerciseCreate(exercise_id=13, order_index=0)
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.workout_exercise.lock_for_workout(7, 11))
            first = owner.workout_exercise.create(11, data)
            second = self.run_waiting(owner, lambda: self.entry_service.create(7, 11, data))
        entries = self.entries.list_by_workout(11)
        self.assertEqual([(item.id, item.order_index) for item in entries], [(second.id, 0), (first.id, 1)])

    def test_two_inserts_into_an_empty_exercise_serialize_and_recount_sets(self) -> None:
        self.seed_entries()
        self.connection.execute("DELETE FROM set_entries WHERE workout_exercise_id = 17")
        data = SetEntryCreate(workout_exercise_id=17, set_number=1, reps=5, weight=20)
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.set_entry.lock_for_workout_exercise(17))
            first = owner.set_entry.create(data)
            second = self.run_waiting(owner, lambda: self.set_service.create(7, data))
        entries = self.sets.list_by_workout_exercise(17)
        self.assertEqual([(item.id, item.set_number) for item in entries], [(second.id, 1), (first.id, 2)])

    def test_waiting_workout_insert_uses_current_rows_after_the_owner_rolls_back(self) -> None:
        data = WorkoutExerciseCreate(exercise_id=13, order_index=0)
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.workout_exercise.lock_for_workout(7, 11))
            abandoned = owner.workout_exercise.create(11, data)
            created = self.run_waiting(owner, lambda: self.entry_service.create(7, 11, data), rollback=True)
        self.assertNotEqual(abandoned.id, created.id)
        self.assertEqual(
            [(item.id, item.order_index) for item in self.entries.list_by_workout(11)], [(created.id, 0)]
        )

    def test_waiting_set_insert_uses_current_rows_after_the_owner_rolls_back(self) -> None:
        self.seed_entries()
        self.connection.execute("DELETE FROM set_entries WHERE workout_exercise_id = 17")
        data = SetEntryCreate(workout_exercise_id=17, set_number=1, reps=5, weight=20)
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.set_entry.lock_for_workout_exercise(17))
            abandoned = owner.set_entry.create(data)
            created = self.run_waiting(owner, lambda: self.set_service.create(7, data), rollback=True)
        self.assertNotEqual(abandoned.id, created.id)
        self.assertEqual(
            [(item.id, item.set_number) for item in self.sets.list_by_workout_exercise(17)], [(created.id, 1)]
        )

    def test_waiting_set_insert_reports_a_parent_deleted_before_the_lock_is_acquired(self) -> None:
        self.seed_entries()
        data = SetEntryCreate(workout_exercise_id=17, set_number=1, reps=5, weight=20)
        with self.assertRaises(WorkoutExerciseNotFoundError), PostgresUnitOfWork() as owner:
            self.assertTrue(owner.workout_exercise.lock_for_workout(7, 11))
            self.assertTrue(owner.workout_exercise.delete(11, 17))
            self.run_waiting(owner, lambda: self.set_service.create(7, data))
        self.assertIsNone(self.entries.get_by_id(17))
        self.assertEqual(self.sets.list_by_workout_exercise(17), [])

    def test_workout_move_revalidates_its_position_after_waiting_for_a_delete(self) -> None:
        self.seed_entries()
        with self.assertRaises(WorkoutExerciseValidationError), PostgresUnitOfWork() as owner:
            self.assertTrue(owner.workout_exercise.lock_for_workout(7, 11))
            self.assertTrue(owner.workout_exercise.delete(11, 19))
            self.run_waiting(
                owner, lambda: self.entry_service.update(7, 11, 17, WorkoutExerciseUpdate(order_index=2))
            )
        self.assertEqual(
            [(item.id, item.order_index) for item in self.entries.list_by_workout(11)], [(17, 0), (18, 1)]
        )

    def test_set_move_revalidates_its_position_after_waiting_for_a_delete(self) -> None:
        self.seed_entries()
        with self.assertRaises(SetEntryValidationError), PostgresUnitOfWork() as owner:
            self.assertTrue(owner.set_entry.lock_for_workout_exercise(17))
            self.assertTrue(owner.set_entry.delete_in_workout_exercise(17, 33))
            owner.set_entry.normalize_set_numbers(17)
            self.run_waiting(owner, lambda: self.set_service.update(7, 17, 31, SetEntryUpdate(set_number=3)))
        self.assertEqual(
            [(item.id, item.set_number) for item in self.sets.list_by_workout_exercise(17)], [(31, 1), (32, 2)]
        )

    def test_goal_replacement_waits_for_user_lock_and_deactivates_the_committed_goal(self) -> None:
        data = UserGoalCreate.model_validate(goal().model_dump()).model_copy(update={"is_active": True})
        service = UserGoalsService(UserGoalsRepository(), PostgresUnitOfWork())
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.goals.lock_for_user(7))
            first = owner.goals.create(7, data)
            replacement = self.run_waiting(owner, lambda: service.create(7, data))
        goals = UserGoalsRepository().get_all(7)
        self.assertEqual({item.id for item in goals if item.is_active}, {replacement.id})
        self.assertFalse(next(item for item in goals if item.id == first.id).is_active)

    def test_workout_exercise_deletion_waits_for_set_parent_lock_then_cascades(self) -> None:
        self.seed_entries()
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.set_entry.lock_for_workout_exercise(17))
            self.run_waiting(owner, lambda: self.entry_service.delete(7, 11, 17))
        self.assertIsNone(self.entries.get_by_id(17))
        self.assertEqual(self.sets.list_by_workout_exercise(17), [])
        self.assertEqual([item.order_index for item in self.entries.list_by_workout(11)], [0, 1])

    def test_shared_catalog_lock_blocks_deletion_until_the_write_transaction_finishes(self) -> None:
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.workout_exercise.lock_for_workout(7, 11))
            self.assertTrue(owner.workout_exercise.lock_visible_exercise(7, 19))
            result = self.run_waiting(
                owner, lambda: ExerciseRepository().delete_owned(7, 19), "data.executor.get_connection"
            )
        self.assertTrue(result)
        self.assertIsNone(ExerciseRepository().get_by_id(19))

    def test_shared_catalog_lock_blocks_updates_until_the_write_transaction_finishes(self) -> None:
        with PostgresUnitOfWork() as owner:
            self.assertTrue(owner.workout_exercise.lock_for_workout(7, 11))
            self.assertTrue(owner.workout_exercise.lock_visible_exercise(7, 19))
            updated = self.run_waiting(
                owner,
                lambda: ExerciseRepository().update_owned(7, 19, ExerciseUpdate(name="Changed")),
                "data.executor.get_connection",
            )
        assert updated is not None
        self.assertEqual(updated.name, "Changed")

    def test_different_workouts_can_write_without_waiting_on_each_others_parent(self) -> None:
        with ThreadPoolExecutor(max_workers=1) as pool, PostgresUnitOfWork() as owner:
            self.assertTrue(owner.workout_exercise.lock_for_workout(7, 11))
            future = pool.submit(
                self.entry_service.create, 8, 12, WorkoutExerciseCreate(exercise_id=13, order_index=0)
            )
            try:
                created = future.result(timeout=5)
            finally:
                owner.rollback()
        self.assertEqual((created.workout_id, created.order_index), (12, 0))
        self.assertEqual(self.entries.list_by_workout(11), [])
