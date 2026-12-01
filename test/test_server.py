import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from server import DatabaseError, ItemStore, create_app
from werkzeug.security import generate_password_hash


class ItemsAPITest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        store = ItemStore(Path(self.temp_dir.name) / "items.db")
        self.client = create_app(store).test_client()
        response = self.client.post(
            "/signup",
            json={"username": "test-user", "pw": "correct horse"},
        )
        self.assertEqual(response.status_code, 201)
        self.token = json.loads(response.data)["token"]

    def tearDown(self):
        self.temp_dir.cleanup()

    def request(self, method, path, item=None, authenticated=True):
        data = None if item is None else json.dumps(item).encode("utf-8")
        response = self.client.open(
            path,
            data=data,
            method=method,
            content_type="application/json" if data is not None else None,
            headers={"Authorization": "Bearer " + self.token}
            if authenticated
            else None,
        )
        return response.status_code, response.data

    def test_signup_login_and_duplicate_account(self):
        response = self.client.post(
            "/signup",
            json={"username": "alice", "pw": "secret"},
        )
        self.assertEqual(response.status_code, 201)
        signup_token = json.loads(response.data)
        self.assertEqual(signup_token["token_type"], "Bearer")
        self.assertEqual(signup_token["expires_in"], 86400)

        response = self.client.post(
            "/signup",
            json={"username": "ALICE", "pw": "secret"},
        )
        self.assertEqual(response.status_code, 409)

        response = self.client.post(
            "/login",
            json={"username": "alice", "pw": "secret"},
        )
        self.assertEqual(response.status_code, 200)
        login_token = json.loads(response.data)["token"]
        response = self.client.get(
            "/getItems/", headers={"Authorization": "Bearer " + login_token}
        )
        self.assertEqual(response.status_code, 200)

    def test_signup_accepts_non_email_usernames_and_validates_credentials(self):
        response = self.client.post(
            "/signup",
            json={"username": "plain-name", "pw": "secret"},
        )
        self.assertEqual(response.status_code, 201)

        for path, payload, expected_status in (
            ("/signup", {"username": "", "pw": "secret"}, 400),
            ("/signup", {"username": "valid-name", "pw": ""}, 400),
            ("/login", {"username": "test-user", "pw": "wrong"}, 401),
            ("/login", {"email": "test@example.com", "pw": "correct horse"}, 400),
        ):
            response = self.client.post(path, json=payload)
            self.assertEqual(response.status_code, expected_status)

    def test_existing_email_column_is_migrated_to_username(self):
        database_path = Path(self.temp_dir.name) / "legacy.db"
        connection = sqlite3.connect(database_path)
        try:
            connection.execute(
                "CREATE TABLE users ("
                "id INTEGER PRIMARY KEY, "
                "email TEXT NOT NULL UNIQUE COLLATE NOCASE, "
                "password_hash TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO users (email, password_hash) VALUES (?, ?)",
                ("legacy-name", generate_password_hash("secret")),
            )
            connection.commit()
        finally:
            connection.close()

        store = ItemStore(database_path)
        client = create_app(store).test_client()
        response = client.post(
            "/login",
            json={"username": "legacy-name", "pw": "secret"},
        )
        self.assertEqual(response.status_code, 200)

    def test_crud_routes_require_a_valid_bearer_token(self):
        routes = (
            ("GET", "/getItems/", None),
            ("POST", "/putItem/", {"value": "item"}),
            ("PATCH", "/patchItem/", {"id": 1, "value": "item"}),
            ("DELETE", "/deleteItem/", {"id": 1}),
        )
        for method, path, payload in routes:
            status, body = self.request(method, path, payload, authenticated=False)
            self.assertEqual(status, 401)
            self.assertEqual(json.loads(body), {"error": "Authentication required"})

        response = self.client.get(
            "/getItems/", headers={"Authorization": "Bearer invalid"}
        )
        self.assertEqual(response.status_code, 401)

    def test_create_list_update_and_delete(self):
        self.assertEqual(self.request("GET", "/getItems/"), (200, b"[]"))
        self.assertEqual(
            self.request("POST", "/putItem/", {"value": "first"})[0],
            201,
        )
        item = json.loads(self.request("GET", "/getItems/")[1])[0]
        self.assertEqual(
            json.loads(self.request("GET", "/getItems/")[1]),
            [{"id": item["id"], "value": "first"}],
        )
        self.assertEqual(
            self.request(
                "PATCH",
                "/patchItem/",
                {"id": item["id"], "value": "updated"},
            )[0],
            200,
        )
        self.assertEqual(
            json.loads(self.request("GET", "/getItems/")[1])[0]["value"],
            "updated",
        )
        self.assertEqual(
            self.request("DELETE", "/deleteItem/", {"id": item["id"]})[0], 200
        )
        self.assertEqual(self.request("GET", "/getItems/"), (200, b"[]"))

    def test_swagger_ui_is_served_at_root_index_and_docs_paths(self):
        for path in ("/", "/index.html", "/docs", "/docs/"):
            status, body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn(b"<!doctype html>", body)
            self.assertIn(b"Swagger UI", body)
            self.assertIn(b'url: "/api.yml"', body)

    def test_swagger_ui_loads_the_openapi_spec(self):
        response = self.client.get("/")
        self.assertIn(b"swagger-ui-dist@5.17.14/swagger-ui.css", response.data)

        response = self.client.get("/api.yml")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/yaml")
        self.assertIn(b"openapi: 3.0.0", response.data)

    def test_health_check(self):
        for path in ("/health", "/health/", "/healthz"):
            status, body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"status": "ok"})

    def test_update_and_delete_report_missing_ids(self):
        status, body = self.request(
            "PATCH", "/patchItem/", {"id": 999, "value": "x"}
        )
        self.assertEqual(status, 404)
        self.assertIn("999", json.loads(body)["error"])

        status, body = self.request("DELETE", "/deleteItem/", {"id": 999})
        self.assertEqual(status, 404)
        self.assertIn("999", json.loads(body)["error"])

    def test_create_generates_ids_and_missing_delete_reports_not_found(self):
        self.request("POST", "/putItem/", {"value": "first"})
        self.request("POST", "/putItem/", {"value": "second"})
        items = json.loads(self.request("GET", "/getItems/")[1])
        self.assertEqual([item["id"] for item in items], [1, 2])
        status, body = self.request("DELETE", "/deleteItem/", {"id": 999})
        self.assertEqual(status, 404)
        self.assertIn("999", json.loads(body)["error"])

    def test_database_error_uses_app_error_handler(self):
        class FailingStore:
            def is_auth_token_valid(self, _token_hash):
                return True

            def get_items(self):
                raise DatabaseError("database unavailable")

        client = create_app(FailingStore()).test_client()
        response = client.get(
            "/getItems/", headers={"Authorization": "Bearer valid"}
        )
        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            json.loads(response.data),
            {"error": "Internal server error"},
        )


if __name__ == "__main__":
    unittest.main()
