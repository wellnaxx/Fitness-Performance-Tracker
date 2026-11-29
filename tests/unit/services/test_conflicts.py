"""Write-time conflicts use the same public errors as preflight validation."""

from unittest import TestCase
from unittest.mock import create_autospec, patch

from core.errors.database import DatabaseConflictError
from core.errors.exercise import ExerciseNameAlreadyExistsError
from core.errors.user import EmailAlreadyExistsError, UsernameAlreadyExistsError
from data.conflicts import conflict_from
from ports.repositories.exercise_repository import ExerciseRepositoryPort
from ports.repositories.user_repository import UserRepositoryPort
from schemas.exercise_schema import ExerciseCreate, ExerciseUpdate
from schemas.user_schema import UserCreate, UserUpdate
from services.exercise_service import ExerciseService
from services.user_service import UserService
from tests.fixtures import EXERCISE_ID, USER_ID, exercise, user
from tests.unit.data.test_database_conflicts import violation


class ServiceConflictTests(TestCase):
    def setUp(self) -> None:
        self.users = create_autospec(UserRepositoryPort, instance=True, spec_set=True)
        self.exercises = create_autospec(ExerciseRepositoryPort, instance=True, spec_set=True)
        self.users.username_exists.return_value = False
        self.users.email_exists.return_value = False
        self.exercises.name_exists_visible.return_value = False
        self.exercises.get_visible_by_id.return_value = exercise()
        self.user_service = UserService(self.users)
        self.exercise_service = ExerciseService(self.exercises)
        self.user_log = self.enterContext(patch.object(self.user_service, "logger"))
        self.exercise_log = self.enterContext(patch.object(self.exercise_service, "logger"))
        self.enterContext(patch("services.user_service.hash_password", return_value="hash"))
        self.registration = UserCreate.model_validate({**user().model_dump(), "password": "Original123!"})
        self.creation = ExerciseCreate.model_validate(exercise().model_dump())

    def test_registration_translates_races_on_username_and_email(self) -> None:
        for constraint, error_type in (
            ("users_username_key", UsernameAlreadyExistsError),
            ("users_email_key", EmailAlreadyExistsError),
        ):
            conflict = conflict_from(violation(constraint))
            assert conflict is not None
            self.users.create.side_effect = conflict
            with self.subTest(constraint=constraint), self.assertRaises(error_type) as raised:
                self.user_service.register_user(self.registration)
            self.assertIs(raised.exception.__cause__, conflict)
            self.user_log.info.assert_not_called()
            self.user_log.exception.assert_not_called()

    def test_profile_email_race_is_a_conflict_after_availability_check(self) -> None:
        conflict = conflict_from(violation("users_email_key"))
        assert conflict is not None
        self.users.update.side_effect = conflict
        with self.assertRaises(EmailAlreadyExistsError) as raised:
            self.user_service.update_my_profile(user(), UserUpdate(email="changed@example.com"))
        self.assertIs(raised.exception.__cause__, conflict)
        self.users.email_exists.assert_called_once_with("changed@example.com")
        self.user_log.info.assert_not_called()

    def test_exercise_insert_and_rename_races_preserve_existing_conflict_messages(self) -> None:
        conflict = DatabaseConflictError("exercises_visible_name_excl", "safe conflict")
        self.exercises.create.side_effect = conflict
        self.exercises.update_owned.side_effect = conflict
        for operation, name in (
            (lambda: self.exercise_service.create(USER_ID, self.creation), self.creation.name),
            (lambda: self.exercise_service.update(USER_ID, EXERCISE_ID, ExerciseUpdate(name="New")), "New"),
        ):
            with self.subTest(name=name), self.assertRaises(ExerciseNameAlreadyExistsError) as raised:
                operation()
            self.assertIs(raised.exception.__cause__, conflict)
            self.assertEqual(str(raised.exception), f"An exercise with the name '{name}' already exists.")
        self.exercise_log.exception.assert_not_called()
        self.exercise_log.info.assert_not_called()

    def test_services_do_not_misclassify_other_constraint_conflicts(self) -> None:
        conflict = DatabaseConflictError("set_entries_workout_exercise_id_set_number_key", "safe conflict")
        self.users.create.side_effect = conflict
        self.users.update.side_effect = conflict
        self.exercises.create.side_effect = conflict
        self.exercises.update_owned.side_effect = conflict
        for operation in (
            lambda: self.user_service.register_user(self.registration),
            lambda: self.user_service.update_my_profile(user(), UserUpdate(email="changed@example.com")),
            lambda: self.exercise_service.create(USER_ID, self.creation),
            lambda: self.exercise_service.update(USER_ID, EXERCISE_ID, ExerciseUpdate(name="New")),
        ):
            with self.assertRaises(DatabaseConflictError) as raised:
                operation()
            self.assertIs(raised.exception, conflict)
