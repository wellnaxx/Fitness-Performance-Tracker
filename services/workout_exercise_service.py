"""
Workout Exercise Service - Business Logic Layer for Workout Exercise operations.

This module handles the business logic for workout exercise-related operations including:
- Adding exercises to workouts
- Retrieving exercises within a workout
- Updating exercises within a workout
- Removing exercises from workouts

Responsibilities:
- Ensure users only modify exercises within their own workouts
- Coordinate repository operations
"""

import logging

from core.errors.exercise import ExerciseNotFoundError
from core.errors.repository import WorkoutExerciseRepositoryError
from core.errors.workout import WorkoutNotFoundError
from core.errors.workout_exercise import (
    WorkoutExerciseCreationError,
    WorkoutExerciseDeleteError,
    WorkoutExerciseNotFoundError,
    WorkoutExerciseUpdateError,
    WorkoutExerciseValidationError,
)
from ports.repositories.workout_exercise_repository import WorkoutExerciseRepositoryPort
from ports.repositories.workout_repository import WorkoutRepositoryPort
from ports.unit_of_work import UnitOfWorkPort, UnitOfWorkWorkoutExerciseRepositoryPort
from schemas.workout_exercises_schema import (
    WorkoutExerciseCreate,
    WorkoutExercisePublic,
    WorkoutExerciseUpdate,
)
from services.ownership import require_owned_workout


class WorkoutExerciseService:
    def __init__(
        self,
        workout_exercise_repository: WorkoutExerciseRepositoryPort,
        workout_repository: WorkoutRepositoryPort,
        unit_of_work: UnitOfWorkPort,
    ) -> None:
        """
        Initialize WorkoutExerciseService with repository dependencies.

        Args:
            workout_exercise_repository: WorkoutExerciseRepositoryPort instance for database operations
            workout_repository: WorkoutRepositoryPort instance for database operations
            unit_of_work: Transaction boundary for locked ordering writes
        """
        self.workout_exercise_repository = workout_exercise_repository
        self.workout_repository = workout_repository
        self.unit_of_work = unit_of_work
        self.logger = logging.getLogger(__name__)

    def create(
        self, user_id: int, workout_id: int, workout_exercise_data: WorkoutExerciseCreate
    ) -> WorkoutExercisePublic:
        """
        Add an exercise after locking the owned workout and visible catalog exercise.

        Count, position validation, shifting, insertion, and readback share one
        transaction. Commit explicitly after mapping succeeds; failures roll back.

        Args:
            user_id: ID of the user adding the exercise
            workout_id: ID of the workout to add the exercise to
            workout_exercise_data: WorkoutExerciseCreate schema with exercise details

        Returns:
            WorkoutExercisePublic schema of the created workout exercise

        Raises:
            DatabaseConflictError: If a recognized database constraint rejects the write or commit.
            WorkoutExerciseCreationError: If insertion or its readback fails.
            WorkoutExerciseValidationError: If the position is outside 0..current_count.
            WorkoutNotFoundError: If the workout does not exist or is not accessible to the user
            ExerciseNotFoundError: If the exercise does not exist or is not accessible to the user
            DatabaseError: If opening, locking, counting, committing, or cleanup fails.
            RowValidationError: If an existing sibling row cannot be mapped.
            ValidationError: If an existing sibling violates the public schema.
        """
        try:
            with self.unit_of_work as uow:
                repo = uow.workout_exercise
                self._lock_owned_workout(repo, user_id, workout_id)
                self._validate_target_exercise(repo, user_id, workout_exercise_data.exercise_id)
                current_count = len(repo.list_by_workout(workout_id))
                self._validate_order_index(workout_exercise_data.order_index, current_count)
                workout_exercise = repo.create(workout_id, workout_exercise_data)
                uow.commit()
        except WorkoutExerciseRepositoryError as exc:
            self.logger.exception("Failed to add exercise to workout for user %s!", user_id)
            raise WorkoutExerciseCreationError.create_failed() from exc

        self.logger.info(
            "Exercise added successfully to workout for user %s with workout exercise ID %s",
            user_id,
            workout_exercise.id,
        )
        return workout_exercise

    def get_by_id(self, user_id: int, workout_id: int, workout_exercise_id: int) -> WorkoutExercisePublic:
        """Retrieve a workout exercise by ID that is visible to the user.

        Args:
            workout_id: Parent workout ID.
            workout_exercise_id: ID of the workout exercise to retrieve
            user_id: ID of the user requesting the workout exercise

        Returns:
            WorkoutExercisePublic schema of the retrieved workout exercise

        Raises:
            WorkoutExerciseNotFoundError: If the workout exercise is not found, not in the specified workout,
            or not visible to the user
            WorkoutNotFoundError: If the workout does not exist or is not accessible to the user
        """
        require_owned_workout(self.workout_repository, user_id, workout_id, logger=self.logger)
        workout_exercise = self._get_workout_exercise_or_raise(
            self.workout_exercise_repository, workout_id, workout_exercise_id
        )

        self.logger.debug(
            "Workout exercise with ID %s retrieved successfully for user %s.", workout_exercise_id, user_id
        )
        return workout_exercise

    def list_by_workout(self, user_id: int, workout_id: int) -> list[WorkoutExercisePublic]:
        """
        List all exercises in a workout that are visible to the user.

        Args:
            workout_id: ID of the workout to list exercises from
            user_id: ID of the user requesting the workout exercises

        Returns:
            List of WorkoutExercisePublic schemas of the exercises in the workout

        Raises:
            WorkoutNotFoundError: If the workout does not exist or is not accessible to the user
        """
        require_owned_workout(self.workout_repository, user_id, workout_id, logger=self.logger)

        workout_exercises = self.workout_exercise_repository.list_by_workout(workout_id)
        self.logger.debug(
            "Listed %s exercises for workout %s and user %s.", len(workout_exercises), workout_id, user_id
        )
        return workout_exercises

    def update(
        self,
        user_id: int,
        workout_id: int,
        workout_exercise_id: int,
        workout_exercise_data: WorkoutExerciseUpdate,
    ) -> WorkoutExercisePublic:
        """Update details and positions under the owned workout lock.

        Validation and readback use the active transaction. A missing target or
        failed readback aborts all shifts; success is logged after commit and cleanup.

        Args:
            workout_id: Parent workout ID.
            workout_exercise_id: ID of the workout exercise to update
            workout_exercise_data: WorkoutExerciseUpdate schema with updated details
            user_id: ID of the user requesting the update

        Returns:
            WorkoutExercisePublic schema of the updated workout exercise

        Raises:
            DatabaseConflictError: If a recognized database constraint rejects the write or commit.
            WorkoutExerciseNotFoundError: If the workout exercise is not found, not in the specified workout,
            or not visible to the user
            WorkoutNotFoundError: If the workout does not exist or is not accessible to the user
            ExerciseNotFoundError: If the new exercise does not exist or is not accessible to the user
            WorkoutExerciseUpdateError: If updating the workout exercise fails
            WorkoutExerciseValidationError: If the requested position is outside the existing range.
            DatabaseError: If opening, locking, reading, committing, or cleanup fails.
            RowValidationError: If an existing child or sibling row cannot be mapped.
            ValidationError: If an existing row violates the public schema.
        """
        try:
            with self.unit_of_work as uow:
                repo = uow.workout_exercise
                self._lock_owned_workout(repo, user_id, workout_id)
                self._get_workout_exercise_or_raise(repo, workout_id, workout_exercise_id)
                if workout_exercise_data.exercise_id is not None:
                    self._validate_target_exercise(repo, user_id, workout_exercise_data.exercise_id)
                if workout_exercise_data.order_index is not None:
                    current_count = len(repo.list_by_workout(workout_id))
                    self._validate_update_order_index(workout_exercise_data.order_index, current_count)
                updated = repo.update(workout_id, workout_exercise_id, workout_exercise_data)
                if updated is None:
                    self.logger.warning(
                        "Workout exercise disappeared during update | user_id=%s workout_exercise_id=%s",
                        user_id,
                        workout_exercise_id,
                    )
                    raise WorkoutExerciseNotFoundError.not_found(workout_exercise_id)
                uow.commit()
        except WorkoutExerciseRepositoryError as exc:
            self.logger.exception(
                "Failed to update workout exercise with ID %s for user %s.", workout_exercise_id, user_id
            )
            raise WorkoutExerciseUpdateError.update_failed(workout_exercise_id=workout_exercise_id) from exc

        self.logger.info(
            "Workout exercise with ID %s updated successfully for user %s.", workout_exercise_id, user_id
        )
        return updated

    def delete(self, user_id: int, workout_id: int, workout_exercise_id: int) -> None:
        """Delete an entry and normalize siblings under the owned workout lock.

        Missing targets and failed writes abort the transaction, preserving ordering.

        Args:
            user_id: ID of the user requesting the deletion
            workout_id: ID of the workout to remove the exercise from
            workout_exercise_id: ID of the workout exercise to delete

        Returns:
            None after successful completion.

        Raises:
            DatabaseConflictError: If a recognized database constraint rejects the write or commit.
            WorkoutExerciseNotFoundError: If the workout exercise is not found, not in the specified
            workout, or not visible to the user
            WorkoutNotFoundError: If the workout does not exist or is not accessible to the user
            WorkoutExerciseDeleteError: If deleting the workout exercise fails
            DatabaseError: If opening, locking, reading, committing, or cleanup fails.
            RowValidationError: If the stored child cannot be mapped.
            ValidationError: If the stored child violates the public schema.
        """
        try:
            with self.unit_of_work as uow:
                repo = uow.workout_exercise
                self._lock_owned_workout(repo, user_id, workout_id)
                self._get_workout_exercise_or_raise(repo, workout_id, workout_exercise_id)
                if not repo.delete(workout_id, workout_exercise_id):
                    self.logger.warning(
                        "Workout exercise disappeared during deletion | user_id=%s workout_exercise_id=%s",
                        user_id,
                        workout_exercise_id,
                    )
                    raise WorkoutExerciseNotFoundError.not_found(workout_exercise_id)
                uow.commit()
        except WorkoutExerciseRepositoryError as exc:
            self.logger.exception(
                "Failed to delete workout exercise with ID %s for user %s.", workout_exercise_id, user_id
            )
            raise WorkoutExerciseDeleteError.delete_failed(workout_exercise_id=workout_exercise_id) from exc

        self.logger.info(
            "Workout exercise with ID %s deleted successfully for user %s.", workout_exercise_id, user_id
        )

    def _get_workout_exercise_or_raise(
        self,
        repository: WorkoutExerciseRepositoryPort,
        workout_id: int,
        workout_exercise_id: int,
    ) -> WorkoutExercisePublic:
        """Resolve an entry within a workout whose ownership was already verified.

        Args:
            repository: Read repository or the active transaction repository.
            workout_id: Owned parent workout ID.
            workout_exercise_id: Requested child entry ID.

        Returns:
            The entry belonging to the requested workout.

        Raises:
            WorkoutExerciseNotFoundError: If the entry is absent from the workout.
            DatabaseError: If the lookup fails.
            RowValidationError: If a stored row cannot be mapped.
        """
        workout_exercise = repository.get_by_workout_and_id(
            workout_id,
            workout_exercise_id,
        )
        if workout_exercise is None:
            self.logger.warning(
                "Workout exercise with ID %s not found in workout %s.", workout_exercise_id, workout_id
            )
            raise WorkoutExerciseNotFoundError.not_in_workout(
                workout_exercise_id=workout_exercise_id,
                workout_id=workout_id,
            )
        return workout_exercise

    def _lock_owned_workout(
        self, repository: UnitOfWorkWorkoutExerciseRepositoryPort, user_id: int, workout_id: int
    ) -> None:
        """Authorize and lock the workout before reading its child records.

        Args:
            repository: Active transaction repository.
            user_id: Authenticated owner ID.
            workout_id: Requested parent workout ID.

        Returns:
            None while the owned workout remains locked until transaction completion.

        Raises:
            WorkoutNotFoundError: If the workout is missing, global, or foreign-owned.
            DatabaseError: If the lock query fails.
        """
        if not repository.lock_for_workout(user_id, workout_id):
            self.logger.warning(
                "Workout unavailable for ordering write | user_id=%s workout_id=%s", user_id, workout_id
            )
            raise WorkoutNotFoundError.not_accessible(workout_id)

    def _validate_target_exercise(
        self, repository: UnitOfWorkWorkoutExerciseRepositoryPort, user_id: int, exercise_id: int
    ) -> None:
        """Lock a visible catalog exercise until the write completes.

        Args:
            user_id: Authenticated user ID.
            exercise_id: Requested catalog exercise ID.
            repository: Active transaction repository providing the visibility lock.

        Returns:
            None after successful validation.

        Raises:
            ExerciseNotFoundError: If the exercise is missing or not visible.
            DatabaseError: If the lookup fails.
        """
        if not repository.lock_visible_exercise(user_id, exercise_id):
            self.logger.warning(
                "Exercise with ID %s not found or not visible to user %s.", exercise_id, user_id
            )
            raise ExerciseNotFoundError.not_accessible(exercise_id=exercise_id)

    def _validate_order_index(self, order_index: int, current_count: int) -> None:
        """Validate a new entry's zero-based insertion position.

        Args:
            order_index: Requested position in the inclusive range 0..current_count.
            current_count: Number of entries already in the workout.

        Returns:
            None for a valid position.

        Raises:
            WorkoutExerciseValidationError: If the position is outside the permitted range.
        """
        if order_index < 0 or order_index > current_count:
            self.logger.warning("Invalid order index %s for workout.", order_index)
            raise WorkoutExerciseValidationError.invalid_create_order_index(order_index=order_index)

    def _validate_update_order_index(self, order_index: int, current_count: int) -> None:
        """Validate a moved entry's position without allowing an extra slot.

        Args:
            order_index: Requested position in the inclusive range 0..current_count - 1.
            current_count: Number of entries in the workout, including the target.

        Returns:
            None for a valid position.

        Raises:
            WorkoutExerciseValidationError: If the position is outside the permitted range.
        """
        max_index = current_count - 1
        if order_index < 0 or order_index > max_index:
            self.logger.warning("Invalid order index %s for workout update.", order_index)
            raise WorkoutExerciseValidationError.invalid_update_order_index(order_index=order_index)
