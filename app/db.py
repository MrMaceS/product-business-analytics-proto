import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "app.db"
SCHEMA_PATH = Path(__file__).parent.parent / "sql" / "schema.sql"


def get_connection():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def connection():
    """Соединение, которое гарантированно закрывается."""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    with connection() as conn:
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            conn.executescript(f.read())
        conn.commit()


def reset_db():
    if DB_PATH.exists():
        DB_PATH.unlink()
    init_db()
