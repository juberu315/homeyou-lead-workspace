"""Persist one-time Pacific-time lead export jobs and run due jobs."""

from contextlib import closing, contextmanager
from datetime import date, datetime, time, timezone
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo


STATE_DIR = Path(__file__).resolve().parents[1] / ".homeyou"
JOB_DB = STATE_DIR / "schedules.sqlite3"


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(path, timeout=60)


@contextmanager
def sheet_write():
    with closing(connect(STATE_DIR / "sheet-lock.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield


class Scheduler:
    def __init__(self, path=JOB_DB):
        self.path = path
        with closing(connect(self.path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL,
                    start TEXT NOT NULL,
                    end TEXT NOT NULL,
                    run_date TEXT NOT NULL,
                    due INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Scheduled',
                    detail TEXT NOT NULL DEFAULT '',
                    claimed INTEGER,
                    UNIQUE(code, start, end, run_date)
                )
            """)

    def add(self, code, start, end, run_date):
        try:
            day = date.fromisoformat(run_date)
        except (ValueError, TypeError):
            raise ValueError("Choose a valid schedule date.") from None
        due = int(datetime.combine(day, time(4), ZoneInfo("America/Los_Angeles")).timestamp())
        if due <= now_timestamp():
            raise ValueError("Choose a date whose 4:00 a.m. Pacific run is still in the future.")
        with closing(connect(self.path)) as db, db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO jobs(code, start, end, run_date, due) VALUES (?, ?, ?, ?, ?)",
                (code, start.isoformat(), end.isoformat(), day.isoformat(), due),
            )
            if cursor.rowcount == 0:
                raise ValueError("A schedule already exists for this account, lead range, and run date.")

    def list(self):
        with closing(connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT code, start, end, run_date, status, detail FROM jobs ORDER BY due DESC, id DESC"
            )]

    def run_due(self, save):
        while True:
            now = now_timestamp()
            with closing(connect(self.path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                job = db.execute("""
                    SELECT id, code, start, end FROM jobs
                    WHERE due <= ? AND (status = 'Scheduled' OR (status = 'Running' AND claimed <= ?))
                    ORDER BY due, id LIMIT 1
                """, (now, now - 3600)).fetchone()
                if job is None:
                    return
                job_id, code, start, end = job
                db.execute("UPDATE jobs SET status = 'Running', claimed = ? WHERE id = ?", (now, job_id))

            try:
                result = save(code, date.fromisoformat(start), date.fromisoformat(end))
                status = "Saved"
                detail = f"{result['added']} added, {result['existing']} already saved"
            except Exception:
                status = "Failed"
                detail = "Check Homeyou and Google Sheets access, then run a manual save."

            with closing(connect(self.path)) as db, db:
                db.execute(
                    "UPDATE jobs SET status = ?, detail = ? WHERE id = ? AND claimed = ?",
                    (status, detail, job_id, now),
                )


def now_timestamp():
    return int(datetime.now(timezone.utc).timestamp())
