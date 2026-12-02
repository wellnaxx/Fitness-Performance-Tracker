# Fitness Performance Tracker

A Python 3.13+ backend built with FastAPI and PostgreSQL for tracking fitness and nutrition.

The API supports authentication, profiles, goals, workouts, nutrition, body measurements,
and progress photos. The frontend is a placeholder.

## Setup

Run commands from the repository root.

1. Create a virtual environment:

   ```bash
   python -m venv .venv
   ```

   Activate it with `.venv\Scripts\Activate.ps1` in PowerShell or
   `source .venv/bin/activate` on macOS/Linux.

2. Install dependencies:

   ```bash
   python -m pip install -r requirements.txt
   ```

3. Copy [.env.example](.env.example) to `.env`. Set the database connection values
   and replace `JWT_SECRET_KEY` with your own secret.

4. Create the database in PostgreSQL:

   ```sql
   CREATE DATABASE fitness_performance_tracker;
   ```

5. Initialize the schema and seed data:

   ```bash
   python -m data.init_db
   ```

   This drops and recreates the `public` schema by default. Use `--no-reset` to
   skip that step and `--no-seed` to skip seed data.

6. Start the API:

   ```bash
   uvicorn main:app --reload
   ```

API documentation: [Swagger UI](http://127.0.0.1:8000/docs) or
[ReDoc](http://127.0.0.1:8000/redoc).

## Code Structure

| Directory | Purpose |
| --- | --- |
| `routers/` | HTTP endpoints |
| `services/` | Business rules and ownership checks |
| `ports/` | Repository and unit-of-work protocols |
| `repositories/` | SQL execution and persistence |
| `data/` | SQL files, query loading, row mappers, validation, and transactions |
| `schemas/` | Pydantic request and response models |
| `dependencies/` | Dependency providers, authentication, and pagination |
| `auth/` | Password hashing and JWT handling |
| `core/` | Configuration, logging, and centralized error handling |
| `utils/` | Shared helpers |
| `tests/` | Unit and PostgreSQL integration tests |

Services depend on repository protocols; `dependencies/providers.py` supplies
implementations. HTTP error mappings live in `core/exception_handlers.py`.

Queries live in `data/sql/<entity>/<operation>.sql` and are registered in
`data/queries.py`. Bind runtime values through `%s` parameters; dynamic SQL
structure must use whitelisted columns. Include the SQL files when deploying and
restart the process after editing cached queries.

Row conversion lives in `data/mappers/`. Goal, set-entry, and workout-exercise writes
use `data/unit_of_work.py` for locking, explicit commits, and rollback on failure.

Paginated list endpoints use `limit=100` and `offset=0` by default. Limits must be
from 1 to 1000; offsets must be nonnegative. Set-entry, workout-exercise, and
meal-item lists return all matching entries without pagination.

## Tests

Run the unit suite:

```bash
python -m unittest discover -s tests/unit -t . -v
```

Unit tests use mocks and SQLite; they do not require a PostgreSQL server.

Run the PostgreSQL integration tests in PowerShell:

```powershell
$env:FITNESS_TEST_POSTGRES_DSN = 'postgresql://postgres@localhost/postgres'
python -m unittest discover -s tests/integration -t . -v
```

The test account needs permission to create/drop databases and install `btree_gist`.
Tests use disposable databases; the database in the DSN is not reset. Integration
tests are skipped when `FITNESS_TEST_POSTGRES_DSN` is unset.

To run both suites, set the test DSN above and run:

```bash
python -m unittest discover -s tests -v
```

Optional development tools:

```bash
python -m pip install ruff coverage
python -m ruff check .
python -m coverage run --branch --source=services,auth,schemas,utils.validators -m unittest discover -s tests
python -m coverage report -m
```

Coverage measures only the modules listed in `--source`.

For manual API testing, import the
[Postman collection](postman/Fitness-Performance-Tracker.postman_collection.json).
It does not yet include sets, meal items, body measurements, body-weight entries,
or progress photos; use Swagger UI for those routes.

## Logging

`LOG_LEVEL` defaults to `INFO`. Set `LOG_FILE` to enable file output, rotating at
10 MiB with five backups. Relative log paths resolve from the working directory.
Configuration lives in `core/logging_config.py`.

## Database

The schema is defined in [data/schema.sql](data/schema.sql) and requires `btree_gist`.

The database enforces unique usernames/emails, one active goal per user, and
unique exercise/set positions within their parent. Position constraints are
checked at commit to allow reordering; services maintain contiguous numbering.
Known uniqueness and exercise-name conflicts return HTTP 409; other database
failures return sanitized 500 responses.

Exercise names remain case-sensitive: custom names may be shared by different
users, but cannot duplicate a global name or another name owned by the same user.
Account deletion sets exercise owners to NULL and returns 409 if that would create
conflicting global names.

For a database created before these constraints, apply the upgrade once:

```bash
psql -d fitness_performance_tracker -v ON_ERROR_STOP=1 --single-transaction -f data/migrations/001_enforce_invariants.sql
```

The upgrade rejects conflicting data without deleting or renumbering it. Fresh
databases already receive these constraints from `schema.sql`.
`init_db --no-reset` does not apply upgrades.

![Database diagram](docs/images/database-diagram.png)
