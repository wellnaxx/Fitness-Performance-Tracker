"""Application-wide translation of exceptions into HTTP responses."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi import status
from fastapi.responses import JSONResponse

from core.errors.base import AppError, RepositoryError, RowValidationError
from core.errors.body_measurement import (
    BodyMeasurementCreationError,
    BodyMeasurementDateConflictError,
    BodyMeasurementNotFoundError,
    BodyMeasurementUpdateError,
)
from core.errors.body_weight_entry import (
    BodyWeightEntryCreationError,
    BodyWeightEntryDateConflictError,
    BodyWeightEntryNotFoundError,
    BodyWeightEntryUpdateError,
)
from core.errors.database import DatabaseConflictError, DatabaseError
from core.errors.exercise import (
    ExerciseCreationError,
    ExerciseDeleteError,
    ExerciseNameAlreadyExistsError,
    ExerciseNotFoundError,
    ExerciseUpdateError,
    ExerciseValidationError,
)
from core.errors.goals import UserGoalCreationError, UserGoalNotFoundError, UserGoalValidationError
from core.errors.meal import MealCreationError, MealDeleteError, MealNotFoundError, MealUpdateError
from core.errors.meal_item import (
    MealItemCreationError,
    MealItemDeleteError,
    MealItemNotFoundError,
    MealItemUpdateError,
)
from core.errors.progress_photo import (
    ProgressPhotoCreationError,
    ProgressPhotoDeleteError,
    ProgressPhotoNotFoundError,
    ProgressPhotoUpdateError,
)
from core.errors.set_entry import (
    SetEntryCreationError,
    SetEntryDeleteError,
    SetEntryNotFoundError,
    SetEntryValidationError,
)
from core.errors.user import (
    EmailAlreadyExistsError,
    IdenticalPasswordsError,
    IncorrectOldPasswordError,
    InvalidAccessTokenError,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    UserCreationError,
    UserDeleteError,
    UsernameAlreadyExistsError,
    UserNotFoundError,
)
from core.errors.validation import InputValidationError
from core.errors.workout import (
    WorkoutCreationError,
    WorkoutDeleteError,
    WorkoutNotFoundError,
    WorkoutUpdateError,
)
from core.errors.workout_exercise import (
    WorkoutExerciseCreationError,
    WorkoutExerciseDeleteError,
    WorkoutExerciseNotFoundError,
    WorkoutExerciseUpdateError,
    WorkoutExerciseValidationError,
)

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

logger = logging.getLogger(__name__)

# None means the exception's message is intended for the client. Explicit text
# hides internal details for persistence failures and other unexpected errors.
_ERROR_RESPONSES: dict[type[Exception], tuple[int, str | None]] = {
    InvalidCredentialsError: (status.HTTP_401_UNAUTHORIZED, None),
    InvalidAccessTokenError: (status.HTTP_401_UNAUTHORIZED, None),
    InvalidRefreshTokenError: (status.HTTP_401_UNAUTHORIZED, None),
    UsernameAlreadyExistsError: (status.HTTP_409_CONFLICT, None),
    EmailAlreadyExistsError: (status.HTTP_409_CONFLICT, None),
    ExerciseNameAlreadyExistsError: (status.HTTP_409_CONFLICT, None),
    DatabaseConflictError: (status.HTTP_409_CONFLICT, None),
    BodyMeasurementDateConflictError: (status.HTTP_409_CONFLICT, None),
    BodyWeightEntryDateConflictError: (status.HTTP_409_CONFLICT, None),
    UserNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    UserGoalNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    ExerciseNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    WorkoutNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    WorkoutExerciseNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    MealNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    MealItemNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    SetEntryNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    BodyMeasurementNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    BodyWeightEntryNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    ProgressPhotoNotFoundError: (status.HTTP_404_NOT_FOUND, None),
    IncorrectOldPasswordError: (status.HTTP_400_BAD_REQUEST, None),
    IdenticalPasswordsError: (status.HTTP_400_BAD_REQUEST, None),
    UserDeleteError: (status.HTTP_400_BAD_REQUEST, None),
    UserGoalValidationError: (status.HTTP_400_BAD_REQUEST, None),
    ExerciseValidationError: (status.HTTP_400_BAD_REQUEST, None),
    WorkoutExerciseValidationError: (status.HTTP_400_BAD_REQUEST, None),
    SetEntryValidationError: (status.HTTP_400_BAD_REQUEST, None),
    InputValidationError: (status.HTTP_422_UNPROCESSABLE_ENTITY, None),
    UserCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, "Failed to create user."),
    UserGoalCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    ExerciseCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    ExerciseUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    ExerciseDeleteError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    WorkoutCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    WorkoutUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    WorkoutDeleteError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    WorkoutExerciseCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    WorkoutExerciseUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    WorkoutExerciseDeleteError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    MealCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    MealUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    MealDeleteError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    MealItemCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    MealItemUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    MealItemDeleteError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    SetEntryCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    SetEntryDeleteError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    BodyMeasurementCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    BodyMeasurementUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    BodyWeightEntryCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    BodyWeightEntryUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    ProgressPhotoCreationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    ProgressPhotoUpdateError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    ProgressPhotoDeleteError: (status.HTTP_500_INTERNAL_SERVER_ERROR, None),
    DatabaseError: (status.HTTP_500_INTERNAL_SERVER_ERROR, "Database operation failed."),
    RepositoryError: (status.HTTP_500_INTERNAL_SERVER_ERROR, "Database operation failed."),
    RowValidationError: (status.HTTP_500_INTERNAL_SERVER_ERROR, "Database operation failed."),
    AppError: (status.HTTP_500_INTERNAL_SERVER_ERROR, "Internal server error."),
    Exception: (status.HTTP_500_INTERNAL_SERVER_ERROR, "Internal server error."),
}


async def application_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return the most specific error response and log server-side failures."""
    status_code, public_detail = _ERROR_RESPONSES[Exception]
    for error_type in type(exc).__mro__:
        if error_type in _ERROR_RESPONSES:
            status_code, public_detail = _ERROR_RESPONSES[error_type]
            break

    if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        logger.error(
            "Request failed: %s %s",
            request.method,
            request.url.path,
            exc_info=(type(exc), exc, exc.__traceback__),
        )

    headers = {"WWW-Authenticate": "Bearer"} if status_code == status.HTTP_401_UNAUTHORIZED else None
    return JSONResponse(
        status_code=status_code,
        content={"detail": str(exc) if public_detail is None else public_detail},
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Install application handlers alongside FastAPI's built-in HTTP and validation handlers."""
    for error_type in _ERROR_RESPONSES:
        app.add_exception_handler(error_type, application_exception_handler)
