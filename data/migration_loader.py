"""Discover immutable, numbered SQL migrations independently of the working directory."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from core.errors.migrations import MigrationError

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_FILENAME = re.compile(r"(?P<version>[0-9]{3,})_[a-z][a-z0-9_]*\.sql\Z")
_WORD = re.compile(r"[A-Za-z_][A-Za-z_0-9$]*")
_DOLLAR = re.compile(r"\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$")


@dataclass(frozen=True, slots=True)
class Migration:
    """One migration's version, filename, normalized SQL, and portable checksum."""

    version: int
    filename: str
    sql: bytes
    checksum: str


def _validate_sql(source: str, filename: str) -> None:
    """Reject transaction control outside SQL strings, comments, and quoted bodies."""
    tokens: list[str] = []
    has_sql = False
    index = 0
    while index < len(source):
        if source[index].isspace():
            index += 1
        elif source.startswith("--", index):
            end = source.find("\n", index)
            index = len(source) if end < 0 else end + 1
        elif source.startswith("/*", index):
            depth = 1
            index += 2
            while index < len(source) and depth:
                if source.startswith("/*", index):
                    depth += 1
                    index += 2
                elif source.startswith("*/", index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
            if depth:
                raise MigrationError.invalid_file(filename, "unterminated block comment")
        elif source[index] in "'\"":
            quote = source[index]
            escaped = quote == "'" and index > 0 and source[index - 1] in "eE"
            index += 1
            while index < len(source):
                if escaped and source[index] == "\\":
                    index += 2
                elif source[index] == quote:
                    index += 1
                    if index < len(source) and source[index] == quote:
                        index += 1
                    else:
                        break
                else:
                    index += 1
            else:
                raise MigrationError.invalid_file(filename, "unterminated quoted value")
            has_sql = True
        elif match := _DOLLAR.match(source, index):
            end = source.find(match[0], match.end())
            if end < 0:
                raise MigrationError.invalid_file(filename, "unterminated dollar-quoted body")
            index = end + len(match[0])
            has_sql = True
        elif match := _WORD.match(source, index):
            has_sql = True
            tokens.append(match[0].upper())
            if tokens[0] in {"BEGIN", "COMMIT", "END", "ROLLBACK", "ABORT", "SAVEPOINT", "RELEASE"} or tokens[
                :2
            ] in (
                ["START", "TRANSACTION"],
                ["PREPARE", "TRANSACTION"],
            ):
                raise MigrationError.invalid_file(
                    filename, "transaction control belongs to the migration runner"
                )
            index = match.end()
        else:
            if source[index] == ";":
                tokens = []
            index += 1
    if not has_sql:
        raise MigrationError.invalid_file(filename, "no SQL statements")


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> tuple[Migration, ...]:
    """Load numbered SQL files, ignoring metadata subdirectories.

    Args:
        directory: Directory containing files such as 000_initial_schema.sql.

    Returns:
        Migrations sorted by numeric version. Checksums normalize line endings
        so Windows and Unix checkouts describe the same SQL asset.

    Raises:
        MigrationError: If assets are missing, malformed, duplicated, empty, or contain transaction control.
        OSError: If a migration cannot be read.
    """
    if not directory.is_dir():
        raise MigrationError.invalid_file(str(directory), "directory does not exist")
    migrations: dict[int, Migration] = {}
    for path in sorted(directory.glob("*.sql")):
        match = _FILENAME.fullmatch(path.name)
        if match is None:
            raise MigrationError.invalid_file(path.name, "expected a numeric version and lowercase description")
        version = int(match["version"])
        if version > 2**63 - 1 or version in migrations:
            raise MigrationError.invalid_file(path.name, "duplicate or out-of-range version")
        try:
            source = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise MigrationError.invalid_file(path.name, "SQL must be UTF-8") from exc
        _validate_sql(source, path.name)
        contents = source.encode("utf-8")
        migrations[version] = Migration(version, path.name, contents, sha256(contents).hexdigest())
    if not migrations:
        raise MigrationError.invalid_file(str(directory), "no numbered SQL files")
    return tuple(migrations[version] for version in sorted(migrations))
