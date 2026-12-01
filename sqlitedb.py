import sqlite3
import time
from contextlib import contextmanager


class DatabaseError(Exception):
    pass


class ItemStore:
    def __init__(self, database_path):
        self.database_path = str(database_path)
        self._execute("""
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY,
                value TEXT NOT NULL
            )
            """)
        self._execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL
            )
            """)
        user_columns, _ = self._execute("PRAGMA table_info(users)")
        column_names = {column[1] for column in user_columns}
        if "email" in column_names and "username" not in column_names:
            self._execute("ALTER TABLE users RENAME COLUMN email TO username")
        self._execute("""
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                expires_at INTEGER NOT NULL
            )
            """)

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.database_path)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _execute(self, query, params=None):
        try:
            with self._connection() as connection:
                cursor = connection.execute(query, params or ())
                return cursor.fetchall(), cursor.rowcount
        except sqlite3.Error as error:
            raise DatabaseError(str(error)) from error

    def get_items(self):
        rows, _ = self._execute("SELECT * FROM items ORDER BY id")
        return [{"id": item_id, "value": value} for item_id, value in rows]

    def put_item(self, item):
        self._execute("INSERT INTO items (value) VALUES (?)", (item["value"],))

    def patch_item(self, item_id, item):
        _, updated = self._execute(
            "UPDATE items SET value = ? WHERE id = ?",
            (item["value"], item_id),
        )
        return updated > 0

    def delete_item(self, item_id):
        _, deleted = self._execute("DELETE FROM items WHERE id = ?", (item_id,))
        return deleted > 0

    def create_user(self, username, password_hash):
        _, inserted = self._execute(
            "INSERT OR IGNORE INTO users (username, password_hash) VALUES (?, ?)",
            (username, password_hash),
        )
        if not inserted:
            return None
        rows, _ = self._execute("SELECT id FROM users WHERE username = ?", (username,))
        return rows[0][0]

    def get_user(self, username):
        rows, _ = self._execute(
            "SELECT id, password_hash FROM users WHERE username = ?", (username,)
        )
        return rows[0] if rows else None

    def create_auth_token(self, user_id, token_hash, expires_at):
        self._execute(
            "INSERT INTO auth_tokens (token_hash, user_id, expires_at) "
            "VALUES (?, ?, ?)",
            (token_hash, user_id, expires_at),
        )

    def is_auth_token_valid(self, token_hash):
        rows, _ = self._execute(
            "SELECT 1 FROM auth_tokens WHERE token_hash = ? AND expires_at > ?",
            (token_hash, int(time.time())),
        )
        return bool(rows)
