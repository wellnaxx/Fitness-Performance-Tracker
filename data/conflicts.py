"""Translate only recognized PostgreSQL constraint diagnostics into safe conflicts."""

from psycopg.errors import ExclusionViolation, UniqueViolation

from core.errors.database import DatabaseConflictError

# Constraint name -> expected error class, table, and fixed public response.
_CONFLICTS: dict[str, tuple[type[UniqueViolation] | type[ExclusionViolation], str, str]] = {
    "users_username_key": (UniqueViolation, "users", "This username is already registered."),
    "users_email_key": (UniqueViolation, "users", "This email is already registered."),
    "exercises_visible_name_excl": (
        ExclusionViolation,
        "exercises",
        "An exercise with this name is already visible to the user.",
    ),
    "user_goals_one_active_per_user": (UniqueViolation, "user_goals", "The user already has an active goal."),
    "workout_exercises_workout_id_order_index_key": (
        UniqueViolation,
        "workout_exercises",
        "A workout exercise already occupies this position.",
    ),
    "set_entries_workout_exercise_id_set_number_key": (
        UniqueViolation,
        "set_entries",
        "A set already occupies this position in the exercise.",
    ),
    "workout_template_exercises_template_order_key": (
        UniqueViolation,
        "workout_template_exercises",
        "A template exercise already occupies this position.",
    ),
}


def conflict_from(error: Exception) -> DatabaseConflictError | None:
    """Recognize a constraint by driver type, schema, table, and exact name.

    Args:
        error: Original driver error from statement execution or commit.

    Returns:
        A safe conflict for a known public-schema constraint; None for unknown
        constraints, other schemas/tables, or non-conflict errors. Message text
        is never parsed, and the caller preserves the driver error as the cause.
    """
    if not isinstance(error, (UniqueViolation, ExclusionViolation)):
        return None
    constraint = error.diag.constraint_name
    if constraint is None:
        return None
    expected = _CONFLICTS.get(constraint)
    if expected is None:
        return None
    error_type, table, message = expected
    if (
        not isinstance(error, error_type)
        or error.diag.schema_name != "public"
        or error.diag.table_name != table
    ):
        return None
    return DatabaseConflictError(constraint, message)
