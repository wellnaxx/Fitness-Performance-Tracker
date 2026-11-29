"""Server constraint diagnostics become safe HTTP conflicts, including at commit."""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import MagicMock, patch

from fastapi import FastAPI

from core.exception_handlers import register_exception_handlers
from data.executor import execute_insert
from tests.unit.data.test_database_conflicts import CONSTRAINTS, violation
from tests.unit.http.test_exception_handlers import request


class DatabaseConflictHttpTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        register_exception_handlers(self.app)

        def write() -> dict[str, int]:
            return {"id": execute_insert("unused SQL")}

        self.app.add_api_route("/write", write, methods=["POST"])

        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value = (17,)
        self.enterContext(patch("data.executor.get_connection", return_value=self.connection))
        self.enterContext(patch("data.executor.logger"))
        self.logger = self.enterContext(patch("core.exception_handlers.logger"))

    async def test_known_statement_and_commit_conflicts_are_409_without_server_error_logs(self) -> None:
        for name, table, kind in CONSTRAINTS:
            for step in ("execute", "commit"):
                self.cursor.execute.side_effect = None
                self.connection.commit.side_effect = None
                getattr(self.cursor if step == "execute" else self.connection, step).side_effect = violation(
                    name, table, kind
                )
                with self.subTest(constraint=name, step=step):
                    response = await request(self.app, "/write", "POST")
                    self.assertEqual(response.status, 409)
                    self.assertNotIn("private", response.body.decode())
                    self.assertNotIn(name, response.body.decode())
                    self.logger.error.assert_not_called()

    async def test_unrecognized_constraints_remain_sanitized_500_errors(self) -> None:
        self.cursor.execute.side_effect = violation("unknown_key")
        response = await request(self.app, "/write", "POST")
        self.assertEqual(response.status, 500)
        self.assertEqual(response.payload, {"detail": "Database operation failed."})
        self.logger.error.assert_called_once()
