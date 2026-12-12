import json
from contextlib import contextmanager  # Lets a generator function act as a `with` block
import psycopg  # PostgreSQL database driver
from psycopg.rows import dict_row  # Returns query rows as dictionaries instead of plain tuples
from app.config import settings  # Cached application settings loader

@contextmanager
def connection():
    # Get the PostgreSQL connection string from settings (use Render's external URL when running locally)
    url = settings().database_url
    # Fail fast with a clear message if no database URL was configured
    if not url:
        raise RuntimeError("DATABASE_URL is missing from .env")
    # Open a database connection (timeout after 10s), return rows as dicts, and close cleanly on exit
    with psycopg.connect(url, row_factory=dict_row, connect_timeout=10) as conn:
        yield conn


def audit(conn, actor, tenant, action, detail):
    # Save an activity/audit log entry into `audit_events`, converting `detail` into a JSON string
    conn.execute(
        "INSERT INTO audit_events (actor,tenant_id,action,detail) VALUES (%s,%s,%s,%s)",
        (actor, tenant, action, json.dumps(detail)),
    )