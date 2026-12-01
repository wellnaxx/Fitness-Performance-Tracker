"""Repository SQL, row mapping, ownership scopes, and PostgreSQL type round trips."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from psycopg.errors import CheckViolation, ForeignKeyViolation

from core.errors.database import DatabaseError
from core.errors.repository import (
    BodyMeasurementDateConflictRepositoryError,
    BodyWeightEntryDateConflictRepositoryError,
)
from data.unit_of_work import PostgresUnitOfWork
from repositories.body_measurement_repository import BodyMeasurementRepository
from repositories.body_weight_entry_repository import BodyWeightEntryRepository
from repositories.exercise_repository import ExerciseRepository
from repositories.meal_item_repository import MealItemRepository
from repositories.meal_repository import MealRepository
from repositories.progress_photo_repository import ProgressPhotoRepository
from repositories.set_entry_repository import SetEntryRepository
from repositories.user_goals_repository import UserGoalsRepository
from repositories.user_repository import UserRepository
from repositories.workout_exercise_repository import WorkoutExerciseRepository
from repositories.workout_repository import WorkoutRepository
from schemas.body_measurement_schema import BodyMeasurementCreate, BodyMeasurementUpdate
from schemas.body_weight_entry_schema import BodyWeightEntryCreate, BodyWeightEntryUpdate
from schemas.exercise_schema import ExerciseCreate, ExerciseUpdate
from schemas.meal_item_schema import MealItemCreate, MealItemUpdate
from schemas.meal_schema import MealCreate, MealUpdate
from schemas.progress_photo_schema import ProgressPhotoCreate, ProgressPhotoUpdate
from schemas.set_entry_schema import SetEntryUpdate
from schemas.user_goals_schema import UserGoalCreate, UserGoalUpdate
from schemas.user_schema import UserCreate
from schemas.workout_schema import WorkoutCreate, WorkoutUpdate
from tests.fixtures import goal, user
from tests.integration.support import PostgresIntegrationTestCase

DAY = date(2026, 1, 2)
AT = datetime(2026, 1, 2, 12, 30, tzinfo=UTC)


class PostgreSQLRepositoryTests(PostgresIntegrationTestCase):
    def test_user_crud_lookups_and_missing_results(self) -> None:
        repo = UserRepository()
        data = UserCreate.model_validate({**user().model_dump(), "password": "Original123!"})
        created = repo.create(data, "stored-test-hash")
        self.assertEqual(repo.get_by_id(created.id), created)
        self.assertEqual(repo.get_by_username(data.username), created)
        self.assertEqual(repo.get_by_email(data.email), created)
        self.assertTrue(repo.username_exists(data.username))
        self.assertTrue(repo.email_exists(data.email))
        self.assertEqual(repo.get_all(limit=1), [created])
        updated = repo.update(created.id, first_name="Changed", last_name=None)
        assert updated is not None
        self.assertEqual((updated.first_name, updated.last_name), ("Changed", data.last_name))
        self.assertTrue(repo.delete(created.id))
        self.assertFalse(repo.delete(created.id))
        self.assertIsNone(repo.get_by_username(data.username))
        self.assertIsNone(repo.get_by_email(data.email))
        self.assertIsNone(repo.update(created.id, first_name="Missing"))

    def test_user_preferences_avatar_clearing_and_password_token_revocation(self) -> None:
        repo = UserRepository()
        self.assertIsNotNone(repo.set_profile_picture_url(7, "https://example.com/avatar.jpg"))
        cleared = repo.set_profile_picture_url(7, None)
        assert cleared is not None
        self.assertIsNone(cleared.profile_picture_url)
        weight_preference = repo.set_weight_unit_preference(7, "lb")
        measurement_preference = repo.set_measurement_unit_preference(7, "in")
        assert weight_preference is not None and measurement_preference is not None
        self.assertEqual(weight_preference.weight_unit_preference, "lb")
        self.assertEqual(measurement_preference.measurement_unit_preference, "in")
        self.assertTrue(repo.update_password(7, "replacement-hash"))
        self.assertTrue(repo.bump_token_version(7))
        updated = repo.get_by_id(7)
        assert updated is not None
        self.assertEqual((updated.password_hash, updated.token_version), ("replacement-hash", 2))
        self.assertFalse(repo.update_password(999, "missing"))
        self.assertFalse(repo.bump_token_version(999))
        self.assertIsNone(repo.set_profile_picture_url(999, None))

    def test_database_check_failure_rolls_back_without_poisoning_later_connections(self) -> None:
        repo = UserRepository()
        with self.assertRaises(DatabaseError) as raised:
            repo.set_weight_unit_preference(7, "invalid")
        self.assertIsInstance(raised.exception.__cause__, CheckViolation)
        updated = repo.set_weight_unit_preference(7, "lb")
        assert updated is not None
        self.assertEqual(updated.weight_unit_preference, "lb")

    def test_exercise_crud_visibility_and_false_boolean_updates(self) -> None:
        repo = ExerciseRepository()
        created = repo.create(7, ExerciseCreate(name="New", muscle_group="legs", is_compound=True))
        self.assertEqual(repo.get_visible_by_id(7, created.id), created)
        self.assertIsNone(repo.get_visible_by_id(8, created.id))
        self.assertIsNotNone(repo.get_visible_by_id(8, 13))
        self.assertIsNone(repo.update_owned(8, created.id, ExerciseUpdate(name="Foreign")))
        self.assertFalse(repo.delete_owned(8, created.id))
        updated = repo.update_owned(7, created.id, ExerciseUpdate(is_compound=False, description=""))
        assert updated is not None
        self.assertEqual((updated.is_compound, updated.description), (False, ""))
        self.assertFalse(repo.name_exists_visible(7, "New", exclude_exercise_id=created.id))
        self.assertTrue(repo.delete_owned(7, created.id))
        self.assertIsNone(repo.get_by_id(created.id))

    def test_exercise_search_escapes_wildcards_and_binds_injection_text(self) -> None:
        repo = ExerciseRepository()
        literal = repo.create(7, ExerciseCreate(name=r"Lift 50%_\kg", muscle_group="legs", is_compound=False))
        repo.create(7, ExerciseCreate(name="Lift 500", muscle_group="legs", is_compound=True))
        repo.create(8, ExerciseCreate(name="Foreign 50%", muscle_group="legs", is_compound=False))
        self.assertEqual(repo.list_visible(7, search=r"50%_\kg", is_compound=False), [literal])
        self.assertEqual(repo.list_visible(7, search="' OR TRUE --"), [])
        self.assertEqual(repo.list_visible(7, search="LIFT 50%_", is_custom=True), [literal])

    def test_workout_crud_visibility_pagination_and_date_boundaries(self) -> None:
        repo = WorkoutRepository()
        first = repo.create(7, WorkoutCreate(name="First", workout_date=DAY, started_at=AT))
        last = repo.create(7, WorkoutCreate(name="Last", workout_date=DAY, started_at=AT))
        self.assertEqual(repo.list_by_user(7, date_from=DAY, date_to=DAY), [last, first])
        self.assertEqual(repo.get_all_visible_for_user(7, limit=1, offset=1, date_from=DAY), [first])
        self.assertEqual(repo.get_all_visible_for_user(7, search="FIRST"), [first])
        self.assertIsNone(repo.get_by_user_and_id(8, first.id))
        self.assertIsNone(repo.update_owned(8, first.id, WorkoutUpdate(notes="Foreign")))
        updated = repo.update_owned(7, first.id, WorkoutUpdate(notes="", completed_at=AT + timedelta(hours=1)))
        assert updated is not None
        self.assertEqual((updated.notes, updated.completed_at), ("", AT + timedelta(hours=1)))
        self.assertTrue(repo.delete_owned(7, first.id))
        self.assertFalse(repo.delete_owned(7, first.id))
        self.assertIsNone(repo.get_by_id(first.id))

    def test_global_workouts_are_visible_but_not_owned(self) -> None:
        self.connection.execute(
            "INSERT INTO workouts (name, workout_date) VALUES ('Global workout', '2026-01-03')"
        )
        repo = WorkoutRepository()
        visible = repo.get_all_visible_for_user(7, search="Global workout")
        self.assertEqual(len(visible), 1)
        global_id = visible[0].id
        self.assertIsNotNone(repo.get_visible_by_id(8, global_id))
        self.assertIsNone(repo.get_by_user_and_id(7, global_id))
        self.assertFalse(repo.delete_owned(7, global_id))

    def test_meal_crud_timezone_roundtrip_filters_and_tied_pagination(self) -> None:
        repo = MealRepository()
        data = MealCreate(name="Lunch", eaten_at=AT, meal_type="lunch")
        first, last = repo.create(7, data), repo.create(7, data)
        repo.create(8, data)
        self.assertEqual(first.eaten_at, AT)
        self.assertEqual(repo.list_by_user(7, date_from=DAY, date_to=DAY, meal_type="lunch"), [last, first])
        self.assertEqual(repo.list_by_user(7, limit=1, offset=1), [first])
        self.assertEqual(repo.list_by_user(7, date_from=DAY + timedelta(days=1)), [])
        self.assertIsNone(repo.get_by_user_and_id(8, first.id))
        self.assertIsNone(repo.update_owned(8, first.id, MealUpdate(notes="Foreign")))
        self.assertFalse(repo.delete_owned(8, first.id))
        updated = repo.update_owned(7, first.id, MealUpdate(notes="", meal_type="snack"))
        assert updated is not None
        self.assertEqual((updated.notes, updated.meal_type), ("", "snack"))
        self.assertTrue(repo.delete_owned(7, first.id))
        self.assertIsNone(repo.get_by_id(first.id))

    def test_meal_items_preserve_decimals_zero_values_parent_scope_and_cascade(self) -> None:
        meals, repo = MealRepository(), MealItemRepository()
        parent = meals.create(7, MealCreate(name="Lunch", eaten_at=AT, meal_type="lunch"))
        foreign = meals.create(8, MealCreate(name="Other", eaten_at=AT, meal_type="lunch"))
        data = MealItemCreate(
            meal_id=parent.id,
            name="Oats",
            calories=Decimal("190.75"),
            protein=Decimal("6.50"),
            carbs=Decimal(0),
            fats=Decimal(0),
        )
        item = repo.create(data)
        self.assertEqual((item.calories, item.protein), (Decimal("190.75"), Decimal("6.50")))
        self.assertEqual(repo.list_by_meal(parent.id), [item])
        self.assertIsNone(repo.get_by_meal_and_id(foreign.id, item.id))
        self.assertIsNone(repo.update_in_meal(foreign.id, item.id, MealItemUpdate(calories=Decimal(0))))
        self.assertFalse(repo.delete_in_meal(foreign.id, item.id))
        updated = repo.update_in_meal(
            parent.id, item.id, MealItemUpdate(calories=Decimal(0), serving_size=Decimal(0))
        )
        assert updated is not None
        self.assertEqual((updated.calories, updated.serving_size), (Decimal(0), Decimal(0)))
        self.assertTrue(meals.delete_owned(7, parent.id))
        self.assertIsNone(repo.get_by_id(item.id))
        self.assertFalse(repo.delete_in_meal(parent.id, item.id))

    def test_body_weight_crud_date_lookup_latest_and_filters(self) -> None:
        repo = BodyWeightEntryRepository()
        self.assertIsNone(repo.get_latest_for_user(7))
        first = repo.create(7, BodyWeightEntryCreate(entry_date=DAY, weight=Decimal("75.55")))
        last = repo.create(
            7, BodyWeightEntryCreate(entry_date=DAY + timedelta(days=1), weight=Decimal("74.25"))
        )
        repo.create(8, BodyWeightEntryCreate(entry_date=DAY, weight=Decimal("90")))
        self.assertEqual(repo.get_by_user_and_date(7, DAY), first)
        self.assertEqual(repo.get_latest_for_user(7), last)
        self.assertEqual(repo.list_by_user(7, date_from=DAY, date_to=DAY), [first])
        self.assertEqual(repo.list_by_user(7, limit=1, offset=1), [first])
        self.assertIsNone(repo.get_by_user_and_id(8, first.id))
        self.assertIsNone(repo.update_owned(8, first.id, BodyWeightEntryUpdate(weight=Decimal("60"))))
        updated = repo.update_owned(7, first.id, BodyWeightEntryUpdate(weight=Decimal("75.25")))
        assert updated is not None
        self.assertEqual(updated.weight, Decimal("75.25"))
        self.assertFalse(repo.delete_owned(8, first.id))
        self.assertTrue(repo.delete_owned(7, first.id))
        self.assertIsNone(repo.get_by_id(first.id))

    def test_body_weight_insert_and_date_update_conflicts_keep_original_rows(self) -> None:
        repo = BodyWeightEntryRepository()
        first = repo.create(7, BodyWeightEntryCreate(entry_date=DAY, weight=Decimal("75.25")))
        other = repo.create(7, BodyWeightEntryCreate(entry_date=DAY + timedelta(days=1), weight=Decimal("76")))
        with self.assertRaises(BodyWeightEntryDateConflictRepositoryError):
            repo.create(7, BodyWeightEntryCreate(entry_date=DAY, weight=Decimal("99")))
        with self.assertRaises(BodyWeightEntryDateConflictRepositoryError):
            repo.update_owned(7, other.id, BodyWeightEntryUpdate(entry_date=DAY))
        self.assertEqual(repo.get_by_id(first.id), first)
        self.assertEqual(repo.get_by_id(other.id), other)

    def test_measurement_crud_decimal_nulls_ownership_and_date_filters(self) -> None:
        repo = BodyMeasurementRepository()
        self.assertIsNone(repo.get_latest_for_user(7))
        first = repo.create(7, BodyMeasurementCreate(entry_date=DAY, waist=Decimal("80.25"), notes="First"))
        last = repo.create(7, BodyMeasurementCreate(entry_date=DAY + timedelta(days=1), waist=Decimal("79.50")))
        self.assertEqual((first.waist, first.neck), (Decimal("80.25"), None))
        self.assertEqual(repo.get_by_user_and_date(7, DAY), first)
        self.assertEqual(repo.get_latest_for_user(7), last)
        self.assertEqual(repo.list_by_user(7, date_from=DAY, date_to=DAY), [first])
        self.assertIsNone(repo.get_by_user_and_id(8, first.id))
        self.assertIsNone(repo.update_owned(8, first.id, BodyMeasurementUpdate(notes="Foreign")))
        updated = repo.update_owned(7, first.id, BodyMeasurementUpdate(notes="", waist=Decimal("80.50")))
        assert updated is not None
        self.assertEqual((updated.notes, updated.waist), ("", Decimal("80.50")))
        self.assertFalse(repo.delete_owned(8, first.id))
        self.assertTrue(repo.delete_owned(7, first.id))
        self.assertIsNone(repo.get_by_id(first.id))

    def test_measurement_date_conflicts_and_different_users_same_date(self) -> None:
        repo = BodyMeasurementRepository()
        first = repo.create(7, BodyMeasurementCreate(entry_date=DAY, waist=Decimal("80")))
        repo.create(8, BodyMeasurementCreate(entry_date=DAY, waist=Decimal("85")))
        other = repo.create(7, BodyMeasurementCreate(entry_date=DAY + timedelta(days=1), waist=Decimal("79")))
        with self.assertRaises(BodyMeasurementDateConflictRepositoryError):
            repo.create(7, BodyMeasurementCreate(entry_date=DAY, waist=Decimal("99")))
        with self.assertRaises(BodyMeasurementDateConflictRepositoryError):
            repo.update_owned(7, other.id, BodyMeasurementUpdate(entry_date=DAY))
        self.assertEqual(repo.get_by_id(first.id), first)
        self.assertEqual(repo.get_by_id(other.id), other)

    def test_progress_photos_allow_repeated_dates_and_urls_with_stable_pagination(self) -> None:
        repo = ProgressPhotoRepository()
        data = ProgressPhotoCreate.model_validate(
            {"entry_date": DAY, "photo_url": "https://example.com/photo.jpg"}
        )
        first, last = repo.create(7, data), repo.create(7, data)
        self.assertEqual(repo.list_by_user(7, date_from=DAY, date_to=DAY), [last, first])
        self.assertEqual(repo.list_by_user(7, limit=1, offset=1), [first])
        self.assertIsNone(repo.get_by_user_and_id(8, first.id))
        self.assertIsNone(repo.update_owned(8, first.id, ProgressPhotoUpdate(notes="Foreign")))
        self.assertFalse(repo.delete_owned(8, first.id))
        updated = repo.update_owned(7, first.id, ProgressPhotoUpdate(notes=""))
        assert updated is not None
        self.assertEqual(updated.notes, "")
        self.assertTrue(repo.delete_owned(7, first.id))
        self.assertIsNone(repo.get_by_id(first.id))

    def test_goal_history_scopes_pagination_and_transactional_updates(self) -> None:
        data = UserGoalCreate.model_validate(goal().model_dump()).model_copy(update={"is_active": False})
        with PostgresUnitOfWork() as uow:
            self.assertTrue(uow.goals.lock_for_user(7))
            first = uow.goals.create(7, data)
            last = uow.goals.create(7, data)
            updated = uow.goals.update(first.id, UserGoalUpdate(weekly_workout_target=0))
            assert updated is not None
            self.assertEqual(updated.weekly_workout_target, 0)
            uow.commit()
        repo = UserGoalsRepository()
        self.assertEqual(repo.get_all(7, limit=1), [last])
        self.assertEqual(repo.get_all(7, limit=1, offset=1), [updated])
        self.assertIsNone(repo.get_by_user_and_id(8, first.id))
        self.assertIsNone(repo.get_active_goal(7))

    def test_workout_exercise_and_set_reads_retain_parent_scopes(self) -> None:
        self.seed_entries()
        entries, sets = WorkoutExerciseRepository(), SetEntryRepository()
        self.assertEqual([item.id for item in entries.list_by_workout(11)], [17, 18, 19])
        self.assertEqual([item.id for item in sets.list_by_workout_exercise(17)], [31, 32, 33])
        self.assertIsNone(entries.get_by_workout_and_id(12, 17))
        self.assertIsNone(sets.get_by_workout_exercise_and_id(18, 31))
        with PostgresUnitOfWork() as uow:
            self.assertTrue(uow.set_entry.lock_for_workout_exercise(17))
            result = uow.set_entry.update_in_workout_exercise(
                17, 31, SetEntryUpdate(reps=0, weight=0, completed=False, is_warmup=True)
            )
            assert result is not None
            self.assertEqual(
                (result.reps, result.weight, result.completed, result.is_warmup), (0, 0, False, True)
            )
            self.assertIsNone(uow.set_entry.update_in_workout_exercise(18, 31, SetEntryUpdate(reps=20)))
            self.assertFalse(uow.set_entry.delete_in_workout_exercise(18, 31))
            uow.commit()

    def test_workout_deletion_cascades_through_exercises_and_sets(self) -> None:
        self.seed_entries()
        self.assertTrue(WorkoutRepository().delete_owned(7, 11))
        self.assertEqual(WorkoutExerciseRepository().list_by_workout(11), [])
        self.assertIsNone(SetEntryRepository().get_by_id(31))
        self.assertIsNotNone(ExerciseRepository().get_by_id(13))
        self.assertIsNotNone(WorkoutRepository().get_by_id(12))

    def test_referenced_exercises_reject_deletion_and_keep_driver_diagnostics(self) -> None:
        self.seed_entries()
        with self.assertRaises(DatabaseError) as raised:
            ExerciseRepository().delete_owned(7, 19)
        self.assertIsInstance(raised.exception.__cause__, ForeignKeyViolation)
        self.assertIsNotNone(ExerciseRepository().get_by_id(19))
        self.assertIsNotNone(WorkoutExerciseRepository().get_by_id(18))
