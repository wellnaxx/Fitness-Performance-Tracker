# Fitness Performance Tracker

A Python 3.13+ backend built with FastAPI and PostgreSQL for tracking fitness and nutrition.

The API supports authentication and profiles, goals, exercises, workouts, workout
exercises, set entries, meals, meal items, body measurements, body-weight entries,
and progress photos.
The frontend is a placeholder.

## Setup

Requires Python 3.13+ and PostgreSQL. Run commands from the repository root.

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
| `tests/unit/` | Tests grouped by application responsibility |

Services depend on repository protocols; `dependencies/providers.py` supplies
implementations. HTTP error mappings live in `core/exception_handlers.py`.
CRUD service methods use `create`, `get_by_id`, `update`, and `delete`, with the
authenticated user ID first. Repository lookups and updates return `None` for
missing records; deletes return `False`. Services decide when to raise domain errors.
Repository, service, and unit-of-work instances use `self.logger`; shared ownership
helpers receive the calling service's logger. Public operations document Args,
Returns, and Raises. Routers validate positive IDs and declare their HTTP error responses.

Queries live in `data/sql/<entity>/<operation>.sql` and are registered in
`data/queries.py`. Bind runtime values through `%s` parameters; dynamic SQL
structure must use whitelisted columns. Include the SQL files when deploying and
restart the process after editing cached queries.

Known PostgreSQL uniqueness and exercise-name conflicts become HTTP 409, including
conflicts detected at commit. Classification uses driver diagnostics and exact
schema, table, and constraint names; other database failures remain sanitized 500s.

Row conversion belongs in `data/mappers/`, using the shared helpers in
`data/validation.py`. Goal, set-entry, and workout-exercise writes use the unit of work in
`data/unit_of_work.py` with explicit commits and rollback on failure. Goal writes
lock the user row; set writes lock the parent workout exercise.
Workout-exercise writes authorize and lock the parent workout before looking up
children or validating positions. Catalog exercise references are locked for shared
access to preserve visibility through the write. Counts, reordering, write readbacks,
and mapping share the same cursor, with rollback if any step fails.

Paginated list endpoints use `limit=100` and `offset=0` by default. Limits must be
from 1 to 1000; offsets must be nonnegative. Set-entry, workout-exercise, and
meal-item lists return all matching entries without pagination.

## Tests

Run the unit suite:

```bash
python -m unittest discover -s tests/unit -t . -v
```

Run one module:

```bash
python -m unittest tests.unit.services.test_user_goals_service -v
```

Shared model fixtures live in `tests/fixtures.py`. Tests use mocks and SQLite-backed
SQL flow tests without requiring a running PostgreSQL server. PostgreSQL constraints,
locking, and concurrent writes require integration tests against PostgreSQL.

Run the PostgreSQL integration tests in PowerShell:

```powershell
$env:FITNESS_TEST_POSTGRES_DSN = 'postgresql://postgres@localhost/postgres'
python -m unittest discover -s tests/integration -t . -v
```

The test account needs permission to create and drop databases and install
`btree_gist`. Tests create and remove a UUID-named database; they do not reset the
database in the DSN. Without the variable, integration tests are skipped.
Fixtures load the real schema and redirect repository/UoW connections to each
test class's database. Integration coverage includes repository CRUD and ownership,
filters, numeric/time values, constraints, cascades, migrations, transaction rollback,
and concurrent writers. Lock tests wait for PostgreSQL to report a blocked backend
before releasing the owning transaction; connection and statement waits are bounded.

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

The coverage command measures only the listed modules.

For manual API testing, import the
[Postman collection](postman/Fitness-Performance-Tracker.postman_collection.json).
It does not yet include sets, meal items, body measurements, body-weight entries,
or progress photos; use Swagger UI for those routes.

## Logging

`LOG_LEVEL` defaults to `INFO`. Set `LOG_FILE` to enable file output, rotating at
10 MiB with five backups. Relative log paths resolve from the working directory.
API startup and the database bootstrap configure logging through
`core/logging_config.py`.

Services log completed writes at INFO and rejected operations at WARNING;
read summaries and transaction lifecycle events use DEBUG. Repositories warn
about missing write readbacks and unsupported update fields. SQL traces contain
parameter counts. Use IDs and counts in messages; omit credentials and payloads.
Routers share Uvicorn access logs and the global exception handlers.

## Database

The schema is defined in [data/schema.sql](data/schema.sql).

The database enforces unique usernames/emails, one active goal per user, and
unique exercise/set positions within their parent. Position constraints are
[deferred until commit](https://www.postgresql.org/docs/18/sql-createtable.html),
allowing intermediate collisions during transactional reordering. Contiguous
numbering remains a service responsibility.

Exercise names remain case-sensitive: custom names may be shared by different
users, but cannot duplicate a global name or another name owned by the same user.
This uses PostgreSQL's `btree_gist` extension. The existing account-deletion policy
sets exercise owners to NULL; deletion is rejected with 409 if that would create
conflicting global names, and the transaction is rolled back.

For a database created before these constraints, apply the upgrade once:

```bash
psql -d fitness_performance_tracker -v ON_ERROR_STOP=1 --single-transaction -f data/migrations/001_enforce_invariants.sql
```

The upgrade requires `btree_gist` and rejects existing conflicting data without
deleting or renumbering it. Fresh databases receive these constraints from
`schema.sql`; do not apply this upgrade to them. `init_db --no-reset` is not an upgrade command.

![Database diagram](docs/images/database-diagram.png)
