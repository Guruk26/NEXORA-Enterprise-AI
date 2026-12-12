"""Initialize Nexora tables in Render PostgreSQL from infra/schema.sql.

Usage (from project root): python scripts/init_db.py
Safe to rerun: the supplied schema uses CREATE ... IF NOT EXISTS.
"""

from pathlib import Path
import sys

import psycopg  # PostgreSQL database driver
from dotenv import load_dotenv  # Loads environment variables from a .env file
import os

# Find the project root folder (two levels up from this script file)
ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")  # Load variables like DATABASE_URL from the root .env file
SCHEMA = ROOT / "infra" / "schema.sql"  # Path to the SQL file that defines the tables
# List of tables that must exist in the database after initialization
REQUIRED = ("documents", "feedback", "audit_events", "approvals", "chat_messages")


def main():
    # Read and trim whitespace from the database connection URL
    url = os.getenv("DATABASE_URL", "").strip()
    # Stop early if DATABASE_URL is missing or still contains placeholder text
    if not url or "YOUR_" in url or "USERNAME:" in url:
        print("ERROR: Set a real DATABASE_URL in the project .env file.")
        return 1
    # Stop early if the SQL schema file cannot be found on disk
    if not SCHEMA.is_file():
        print(f"ERROR: Schema not found: {SCHEMA}")
        return 1

    print("Connecting to Render PostgreSQL (credentials hidden)...")
    try:
        # Open a connection to PostgreSQL, timing out after 15 seconds if unreachable
        with psycopg.connect(url, connect_timeout=15) as conn:
            # Run the whole schema inside one transaction so partial changes are rolled back on error
            with conn.transaction():
                conn.execute(SCHEMA.read_text(encoding="utf-8"))

            # Use a cursor to query the database and verify everything was created
            with conn.cursor() as cur:
                cur.execute("SELECT current_database()")  # Get the connected database name
                dbname = cur.fetchone()[0]

                # Explicitly check that chat_messages exists before checking the full list
                cur.execute("SELECT to_regclass(%s)", ("public.chat_messages",))
                if cur.fetchone()[0] is None:
                    raise RuntimeError("chat_messages table was not created")

                # Check that every required table exists in the public schema
                for table in REQUIRED:
                    cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
                    if cur.fetchone()[0] is None:
                        raise RuntimeError(f"Missing table: {table}")

        print(
            f"SUCCESS: Database {dbname!r} initialized; verified {len(REQUIRED)} tables."
        )
        print("You can safely rerun this script. Existing rows are preserved.")
        return 0
    except Exception as exc:
        # Catch any connection, SQL, or verification error and report it cleanly
        print(f"ERROR: Database initialization failed: {type(exc).__name__}: {exc}")
        return 1


# Only run main() when this file is executed directly (not when imported)
if __name__ == "__main__":
    sys.exit(main())