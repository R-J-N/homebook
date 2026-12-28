"""One query to check DATABASE_URL works. Run: python3 api/db_hello.py
Never prints the URL or any part of it, including on error.
"""
import os
import re
from pathlib import Path

import psycopg

# Load the repo-root .env into the environment (stdlib only; existing env vars win).
env_file = Path(__file__).resolve().parent.parent / ".env"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))

database_url = os.environ.get("DATABASE_URL")
if not database_url:
    raise SystemExit("DATABASE_URL is not set. Add it to .env.")


def scrub(message: str) -> str:
    """Remove the URL (and bare password, if psycopg quoted it separately) from a message."""
    message = message.replace(database_url, "<DATABASE_URL>")
    # Also strip a userinfo@host pattern in case the driver reformats the DSN.
    return re.sub(r"//[^/@\s]+@", "//<redacted>@", message)


try:
    with psycopg.connect(database_url, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute("select 1")
            result = cur.fetchone()
            print(f"Connected. select 1 -> {result[0]}")
except Exception as exc:
    raise SystemExit(f"Could not connect: {scrub(str(exc))}")
