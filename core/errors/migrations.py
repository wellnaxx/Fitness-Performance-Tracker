"""Actionable failures for SQL migration discovery, history, and execution."""

from __future__ import annotations


class MigrationError(RuntimeError):
    """Migration execution cannot proceed safely."""

    @classmethod
    def invalid_file(cls, filename: str, reason: str) -> MigrationError:
        """Describe a malformed or unsafe migration asset without exposing SQL contents."""
        return cls(f"Invalid migration {filename}: {reason}.")

    @classmethod
    def invalid_history(cls, reason: str) -> MigrationError:
        """Reject unknown, missing, reordered, renamed, or modified applied migrations."""
        return cls(f"Migration history is inconsistent: {reason}.")

    @classmethod
    def invalid_schema_result(cls) -> MigrationError:
        """Reject a malformed schema inspection result."""
        return cls.invalid_history("invalid schema inspection result")

    @classmethod
    def unknown_history(cls) -> MigrationError:
        """Reject unknown versions or malformed history rows."""
        return cls.invalid_history("unknown version or invalid history row")

    @classmethod
    def changed_history(cls) -> MigrationError:
        """Reject renamed, missing, inserted, or reordered applied versions."""
        return cls.invalid_history("applied versions must be an unchanged prefix of local files")

    @classmethod
    def checksum_mismatch(cls, filename: str) -> MigrationError:
        """Identify an applied SQL file whose contents changed."""
        return cls.invalid_history(f"checksum mismatch for {filename}")

    @classmethod
    def invalid_history_values(cls) -> MigrationError:
        """Reject malformed application timestamps or baseline flags."""
        return cls.invalid_history("invalid application timestamp or baseline flag")

    @classmethod
    def baseline_required(cls) -> MigrationError:
        """Require an explicit version before adopting an existing untracked schema."""
        return cls(
            "The public schema already contains tables but has no migration history. "
            "Use --baseline 000 for the original schema, or --baseline 001 only if "
            "the invariant upgrade is already present."
        )

    @classmethod
    def invalid_baseline(cls, reason: str) -> MigrationError:
        """Reject a baseline that cannot describe this database's migration history."""
        return cls(f"Cannot baseline migrations: {reason}.")

    @classmethod
    def unknown_baseline(cls) -> MigrationError:
        """Reject a baseline version absent from the local SQL files."""
        return cls.invalid_baseline("version does not exist locally")

    @classmethod
    def baseline_unavailable(cls) -> MigrationError:
        """Prevent stamping empty databases or rewriting existing migration history."""
        return cls.invalid_baseline("requires an existing schema with no applied history")

    @classmethod
    def active_transaction(cls) -> MigrationError:
        """Refuse to take ownership of an application transaction already in progress."""
        return cls("Migrations require an idle connection; commit or roll back existing work first.")

    @classmethod
    def failed(cls, filename: str) -> MigrationError:
        """Identify the failed migration while preserving driver diagnostics as its cause."""
        return cls(f"Migration {filename} failed; this run's schema and history changes were rolled back.")
