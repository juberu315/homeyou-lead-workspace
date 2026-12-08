"""Persist one-time Pacific-time lead export jobs and run due jobs."""

from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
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
            db.execute("BEGIN IMMEDIATE")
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
            db.execute("""
                CREATE TABLE IF NOT EXISTS worker_status (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    checked_at INTEGER NOT NULL
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            if "daily_time" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN daily_time TEXT")

    def add(self, code, start, end, run_date, daily_time=None, *, exclusive=False):
        if daily_time is None:
            clock = time(4)
        else:
            if not isinstance(daily_time, str) or len(daily_time) != 5:
                raise ValueError("Choose a daily run time between 3:00 and 5:00 a.m. Pacific.")
            try:
                clock = time.fromisoformat(daily_time)
            except ValueError:
                raise ValueError("Choose a valid daily run time.") from None
            if not time(3) <= clock <= time(5):
                raise ValueError("Choose a daily run time between 3:00 and 5:00 a.m. Pacific.")

        now = now_timestamp()
        if run_date is None and daily_time is not None:
            day = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles")).date()
            if pacific_timestamp(day, clock) <= now:
                day += timedelta(days=1)
        else:
            try:
                day = date.fromisoformat(run_date)
            except (ValueError, TypeError):
                raise ValueError("Choose a valid schedule date.") from None
        due = pacific_timestamp(day, clock)
        if due <= now:
            raise ValueError("Choose a date and time for a future Pacific run.")
        if daily_time is not None:
            start = end = day - timedelta(days=1)
        with closing(connect(self.path)) as db, db:
            if exclusive:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("""
                    SELECT 1 FROM jobs WHERE code = ? AND daily_time IS NOT NULL AND status IN ('Scheduled', 'Running')
                """, (code,)).fetchone():
                    return None
            cursor = db.execute(
                """INSERT INTO jobs(code, start, end, run_date, due, daily_time)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(code, start, end, run_date) DO UPDATE SET
                    due = excluded.due, daily_time = excluded.daily_time,
                    status = 'Scheduled', detail = '', claimed = NULL
                WHERE jobs.status = 'Stopped'""",
                (code, start.isoformat(), end.isoformat(), day.isoformat(), due, daily_time),
            )
            if cursor.rowcount == 0:
                raise ValueError("A schedule already exists for this account, lead range, and run date.")
        return day

    def start_daily(self, code, daily_time):
        return self.add(code, None, None, None, daily_time, exclusive=True)

    def stop_daily(self, code):
        with closing(connect(self.path)) as db, db:
            db.execute("""
                UPDATE jobs SET status = 'Stopped'
                WHERE code = ? AND daily_time IS NOT NULL AND status IN ('Scheduled', 'Running')
            """, (code,))

    def stop(self, job_id):
        if type(job_id) is not int or not 0 < job_id < 2**63:
            raise ValueError("Choose a valid daily schedule.")
        with closing(connect(self.path)) as db, db:
            cursor = db.execute(
                """UPDATE jobs SET status = 'Stopped'
                WHERE id = ? AND daily_time IS NOT NULL AND status IN ('Scheduled', 'Running')""",
                (job_id,),
            )
            if cursor.rowcount == 0:
                raise ValueError("This daily schedule is no longer active.")

    def monitor(self):
        with closing(connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            jobs = [dict(row) for row in db.execute(
                "SELECT id, code, start, end, run_date, status, detail, claimed, daily_time, due FROM jobs ORDER BY due DESC, id DESC"
            )]
            heartbeat = db.execute("SELECT checked_at FROM worker_status WHERE id = 1").fetchone()
        for job in jobs:
            start, end, day = run_dates(job["start"], job["end"], job["due"], job["daily_time"])
            job.update(start=start.isoformat(), end=end.isoformat(), run_date=day.isoformat())
        return {"jobs": jobs, "last_check": heartbeat[0] if heartbeat else None}

    def run_due(self, save, report=None):
        with closing(connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO worker_status VALUES (1, ?)", (now_timestamp(),))
        if report:
            report()
        while True:
            now = now_timestamp()
            with closing(connect(self.path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                job = db.execute("""
                    SELECT id, code, start, end, daily_time, due FROM jobs
                    WHERE due <= ? AND (status = 'Scheduled' OR (status = 'Running' AND claimed <= ?))
                    ORDER BY due, id LIMIT 1
                """, (now, now - 3600)).fetchone()
                if job is None:
                    return
                job_id, code, start, end, daily_time, due = job
                db.execute("UPDATE jobs SET status = 'Running', claimed = ? WHERE id = ?", (now, job_id))

            if report:
                report()
            start, end, run_date = run_dates(start, end, due, daily_time)
            try:
                result = save(code, start, end)
                status = "Saved"
                detail = f"{result['added']} added, {result['existing']} already saved"
            except Exception:
                status = "Failed"
                detail = "Check Homeyou and Google Sheets access, then run a manual save."

            with closing(connect(self.path)) as db, db:
                if daily_time:
                    tomorrow = run_date + timedelta(days=1)
                    db.execute("""
                        UPDATE jobs SET status = 'Scheduled', detail = ?, due = ?
                        WHERE id = ? AND claimed = ? AND status = 'Running'
                    """, (f"Last run {run_date} · {status}: {detail}", pacific_timestamp(tomorrow, time.fromisoformat(daily_time)),
                          job_id, now))
                else:
                    db.execute(
                        "UPDATE jobs SET status = ?, detail = ? WHERE id = ? AND claimed = ?",
                        (status, detail, job_id, now),
                    )
            if report:
                report()


def pacific_timestamp(day, clock):
    return int(datetime.combine(day, clock, ZoneInfo("America/Los_Angeles")).timestamp())


def run_dates(start, end, due, daily_time):
    day = datetime.fromtimestamp(due, ZoneInfo("America/Los_Angeles")).date()
    if daily_time is not None:
        previous_day = day - timedelta(days=1)
        return previous_day, previous_day, day
    return date.fromisoformat(start), date.fromisoformat(end), day


def now_timestamp():
    return int(datetime.now(timezone.utc).timestamp())
