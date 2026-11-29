from __future__ import annotations


class DatabaseError(RuntimeError):
    """Raised when a database operation fails."""

    @classmethod
    def transaction_failed(cls, exc: Exception) -> DatabaseError:
        return cls(f"Database transaction failed ({exc.__class__.__name__}): {exc}")

    @classmethod
    def no_active_transaction(cls) -> DatabaseError:
        return cls("The unit of work has no active transaction.")

    @classmethod
    def transaction_already_active(cls) -> DatabaseError:
        return cls("The unit of work already has an active transaction.")

    @classmethod
    def wrong_query_result(cls) -> DatabaseError:
        return cls("Query did not return a result set.")

    @classmethod
    def read_failed(cls, exc: Exception) -> DatabaseError:
        return cls(f"Database read failed ({exc.__class__.__name__}): {exc}")

    @classmethod
    def insert_failed(cls, exc: Exception) -> DatabaseError:
        return cls(f"Database insert failed ({exc.__class__.__name__}): {exc}")

    @classmethod
    def write_failed(cls, exc: Exception) -> DatabaseError:
        return cls(f"Database write failed ({exc.__class__.__name__}): {exc}")

    @classmethod
    def missing_returning_id(cls) -> DatabaseError:
        return cls("INSERT did not return an id. Did you forget 'RETURNING id'?")

    @classmethod
    def invalid_returned_id_type(cls, value: object) -> DatabaseError:
        return cls(f"Expected returned id to be int, got {type(value).__name__}.")


class DatabaseConflictError(DatabaseError):
    """A recognized database constraint rejected a conflicting write (HTTP 409)."""

    def __init__(self, constraint_name: str, message: str) -> None:
        """Retain the recognized constraint and a fixed, safe public message.

        Args:
            constraint_name: Constraint identified from driver diagnostics.
            message: Fixed application text; never driver messages or row values.
        """
        self.constraint_name = constraint_name
        super().__init__(message)
