import hashlib
import json
import os
import secrets
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet


def initialize_database(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                email TEXT PRIMARY KEY,
                credentials BLOB NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS drive_accounts (
                user_id INTEGER NOT NULL,
                email TEXT NOT NULL,
                credentials BLOB NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, email),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS oauth_states (
                state_hash TEXT PRIMARY KEY,
                verifier BLOB NOT NULL,
                user_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        try:
            connection.execute("ALTER TABLE oauth_states ADD COLUMN user_id INTEGER")
        except sqlite3.OperationalError:
            pass


def _cipher() -> Fernet:
    key = os.getenv("TOKEN_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is not configured")
    return Fernet(key.encode("ascii"))


def _password_hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("ascii"),
        240_000,
    ).hex()


def create_user(database_path: Path, name: str, email: str, password: str) -> dict | None:
    normalized_email = email.strip().lower()
    if not normalized_email or "@" not in normalized_email:
        raise ValueError("Enter a valid email address")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    salt = secrets.token_hex(16)
    password_hash = _password_hash(password, salt)
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        try:
            cursor = connection.execute(
                "INSERT INTO users (name, email, password_salt, password_hash) VALUES (?, ?, ?, ?)",
                (name.strip() or normalized_email.split("@")[0], normalized_email, salt, password_hash),
            )
        except sqlite3.IntegrityError:
            return None
        row = connection.execute("SELECT id, name, email FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return dict(row)


def authenticate_user(database_path: Path, email: str, password: str) -> dict | None:
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT id, name, email, password_salt, password_hash FROM users WHERE email = ?",
            (email.strip().lower(),),
        ).fetchone()
    if row is None:
        return None
    if not secrets.compare_digest(row["password_hash"], _password_hash(password, row["password_salt"])):
        return None
    return {"id": row["id"], "name": row["name"], "email": row["email"]}


def get_user(database_path: Path, user_id: int) -> dict | None:
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT id, name, email FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    return dict(row) if row else None


def save_oauth_state(database_path: Path, state: str, verifier: str, user_id: int | None = None) -> None:
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    encrypted_verifier = _cipher().encrypt(verifier.encode("utf-8"))
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "DELETE FROM oauth_states WHERE created_at < datetime('now', '-10 minutes')"
        )
        connection.execute(
            "INSERT INTO oauth_states (state_hash, verifier, user_id) VALUES (?, ?, ?) "
            "ON CONFLICT(state_hash) DO UPDATE SET verifier = excluded.verifier, "
            "user_id = excluded.user_id, created_at = CURRENT_TIMESTAMP",
            (state_hash, encrypted_verifier, user_id),
        )


def consume_oauth_state(database_path: Path, state: str) -> str | None:
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    with sqlite3.connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT verifier FROM oauth_states "
            "WHERE state_hash = ? AND created_at >= datetime('now', '-10 minutes')",
            (state_hash,),
        ).fetchone()
        if row is None:
            return None
        connection.execute("DELETE FROM oauth_states WHERE state_hash = ?", (state_hash,))
    return _cipher().decrypt(row[0]).decode("utf-8")


def consume_oauth_state_details(database_path: Path, state: str) -> tuple[str, int | None] | None:
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    with sqlite3.connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT verifier, user_id FROM oauth_states "
            "WHERE state_hash = ? AND created_at >= datetime('now', '-10 minutes')",
            (state_hash,),
        ).fetchone()
        if row is None:
            return None
        connection.execute("DELETE FROM oauth_states WHERE state_hash = ?", (state_hash,))
    return _cipher().decrypt(row[0]).decode("utf-8"), row[1]


def save_account(database_path: Path, email: str, credentials: str, user_id: int | None = None) -> None:
    encrypted = _cipher().encrypt(credentials.encode("utf-8"))
    with sqlite3.connect(database_path) as connection:
        if user_id is None:
            connection.execute(
                "INSERT INTO accounts (email, credentials) VALUES (?, ?) "
                "ON CONFLICT(email) DO UPDATE SET credentials = excluded.credentials",
                (email, encrypted),
            )
        else:
            connection.execute(
                "INSERT INTO drive_accounts (user_id, email, credentials) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id, email) DO UPDATE SET credentials = excluded.credentials",
                (user_id, email, encrypted),
            )


def list_accounts(database_path: Path, user_id: int | None = None) -> list[dict[str, str]]:
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        if user_id is None:
            rows = connection.execute(
                "SELECT email, created_at FROM accounts ORDER BY created_at, email"
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT email, created_at FROM drive_accounts WHERE user_id = ? ORDER BY created_at, email",
                (user_id,),
            ).fetchall()
    return [dict(row) for row in rows]


def get_credentials(database_path: Path, email: str, user_id: int | None = None) -> dict:
    with sqlite3.connect(database_path) as connection:
        if user_id is None:
            row = connection.execute(
                "SELECT credentials FROM accounts WHERE email = ?", (email,)
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT credentials FROM drive_accounts WHERE user_id = ? AND email = ?",
                (user_id, email),
            ).fetchone()
    if row is None:
        raise KeyError(email)
    decrypted = _cipher().decrypt(row[0]).decode("utf-8")
    return json.loads(decrypted)


def delete_account(database_path: Path, email: str, user_id: int | None = None) -> None:
    with sqlite3.connect(database_path) as connection:
        if user_id is None:
            connection.execute("DELETE FROM accounts WHERE email = ?", (email,))
        else:
            connection.execute(
                "DELETE FROM drive_accounts WHERE user_id = ? AND email = ?",
                (user_id, email),
            )
