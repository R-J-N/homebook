"""Run every SQL file in api/migrations/, in order. Run: python3 -m api.migrate"""
from pathlib import Path

from api.db import get_conn

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def run():
    with get_conn() as conn:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            print(f"Running {path.name}...")
            conn.execute(path.read_text())
        conn.commit()
    print("Done.")


if __name__ == "__main__":
    run()
