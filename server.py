import hashlib
import json
import os
import secrets
import time
from functools import wraps
from pathlib import Path
from flask import Flask, Response, current_app, render_template_string, request
from sqlitedb import DatabaseError, ItemStore
from werkzeug.security import check_password_hash, generate_password_hash

MAX_REQUEST_SIZE = 1024 * 1024
AUTH_TOKEN_TTL = 24 * 60 * 60


def create_app(store):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_SIZE

    def validate_item_json(item_json, require_id=False):
        if (
            not isinstance(item_json, dict)
            or not isinstance(item_json.get("value"), str)
            or (
                require_id
                and (
                    not isinstance(item_json.get("id"), int)
                    or isinstance(item_json.get("id"), bool)
                )
            )
        ):
            return None, json_response(
                400,
                {
                    "error": (
                        "Item must contain integer field 'id' and string field 'value'"
                        if require_id
                        else "Item must contain string field 'value'"
                    )
                },
            )
        return item_json, None

    def validate_item_id_json(item_json):
        if (
            not isinstance(item_json, dict)
            or not isinstance(item_json.get("id"), int)
            or isinstance(item_json.get("id"), bool)
        ):
            return None, json_response(
                400,
                {"error": "Request body must contain integer field 'id'"},
            )
        return item_json["id"], None

    def json_response(status, payload):
        return Response(
            json.dumps(payload),
            status=status,
            mimetype="application/json",
        )

    def validate_credentials(payload):
        if not isinstance(payload, dict):
            return None
        username = payload.get("username")
        password = payload.get("pw")
        if (
            not isinstance(username, str)
            or not username.strip()
            or not isinstance(password, str)
            or not password
        ):
            return None
        return username.strip().lower(), password

    def issue_auth_token(user_id):
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        expires_at = int(time.time()) + AUTH_TOKEN_TTL
        store.create_auth_token(user_id, token_hash, expires_at)
        return {
            "token": token,
            "token_type": "Bearer",
            "expires_in": AUTH_TOKEN_TTL,
        }

    def require_auth(view):
        @wraps(view)
        def authenticated_view(*args, **kwargs):
            authorization = request.headers.get("Authorization", "")
            scheme, separator, token = authorization.partition(" ")
            if (
                not separator
                or scheme.lower() != "bearer"
                or not token
                or token.strip() != token
                or " " in token
            ):
                response = json_response(401, {"error": "Authentication required"})
                response.headers["WWW-Authenticate"] = "Bearer"
                return response

            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            if not store.is_auth_token_valid(token_hash):
                response = json_response(401, {"error": "Authentication required"})
                response.headers["WWW-Authenticate"] = "Bearer"
                return response
            return view(*args, **kwargs)

        return authenticated_view

    @app.errorhandler(DatabaseError)
    def database_error(error):
        current_app.logger.error("Database operation failed: %s", error)
        return json_response(500, {"error": "Internal server error"})

    @app.errorhandler(404)
    def not_found(_error):
        return json_response(404, {"error": "Not found"})

    @app.errorhandler(413)
    def request_too_large(_error):
        return json_response(413, {"error": "Request body is too large"})

    @app.get("/")
    @app.get("/index.html")
    @app.get("/docs")
    @app.get("/docs/")
    def swagger_ui():
        return render_template_string("""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Items API - Swagger UI</title>
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui.css">
  </head>
  <body>
    <div id="swagger-ui"></div>
    <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14/swagger-ui-bundle.js"></script>
    <script>
      window.onload = function() {
        SwaggerUIBundle({
          url: "{{ url_for('openapi_spec') }}",
          dom_id: "#swagger-ui"
        });
      };
    </script>
  </body>
</html>""")

    @app.get("/api.yml")
    def openapi_spec():
        spec = Path(__file__).with_name("api.yml").read_text(encoding="utf-8")
        return Response(spec, mimetype="application/yaml")

    @app.get("/health")
    @app.get("/health/")
    @app.get("/healthz")
    def health():
        return json_response(200, {"status": "ok"})

    @app.post("/signup")
    def signup():
        credentials = validate_credentials(request.get_json(silent=True))
        if credentials is None:
            return json_response(
                400, {"error": "A non-empty username and pw are required"}
            )

        username, password = credentials
        user_id = store.create_user(username, generate_password_hash(password))
        if user_id is None:
            return json_response(409, {"error": "An account with that username exists"})
        return json_response(201, issue_auth_token(user_id))

    @app.post("/login")
    def login():
        credentials = validate_credentials(request.get_json(silent=True))
        if credentials is None:
            return json_response(
                400, {"error": "A non-empty username and pw are required"}
            )

        username, password = credentials
        user = store.get_user(username)
        if user is None or not check_password_hash(user[1], password):
            return json_response(401, {"error": "Invalid username or pw"})
        return json_response(200, issue_auth_token(user[0]))

    @app.get("/getItems/")
    @require_auth
    def get_items():
        return json_response(200, store.get_items())

    @app.post("/putItem/")
    @require_auth
    def put_item():
        item, error = validate_item_json(request.get_json(silent=True))
        if error is not None:
            return error

        store.put_item(item)
        return "", 201

    @app.patch("/patchItem/")
    @require_auth
    def patch_item():
        item, error = validate_item_json(request.get_json(silent=True), require_id=True)
        if error is not None:
            return error

        item_id = item["id"]
        if not store.patch_item(item_id, item):
            return json_response(
                404, {"error": "Item with ID '{}' not found".format(item_id)}
            )
        return "", 200

    @app.delete("/deleteItem/")
    @require_auth
    def delete_item():
        item_id, error = validate_item_id_json(request.get_json(silent=True))
        if error is not None:
            return error
        if not store.delete_item(item_id):
            return json_response(
                404, {"error": "Item with ID '{}' not found".format(item_id)}
            )
        return "", 200

    return app


database_path = os.environ.get(
    "ITEMS_DB_PATH", str(Path(__file__).with_name("items.db"))
)
app = create_app(ItemStore(database_path))


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    print("Serving items API at http://{}:{}".format(host, port))
    app.run(host=host, port=port, threaded=True)


if __name__ == "__main__":
    main()
