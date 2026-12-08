"""Validate and execute the three commands supported by a VPS worker."""

from contextlib import closing
from datetime import date, time
import re

from .scheduler import connect


ACCOUNT_KEY = re.compile(r"[a-f0-9]{64}")
COMMAND_ID = re.compile(r"[a-f0-9]{32}")
COMMAND_TIMEOUT = 15 * 60
RESULT_MESSAGES = {
    "saved": "Leads saved to Google Sheets",
    "started": "Daily saves started",
    "stopped": "Daily saves stopped",
    "already_scheduled": "Daily saves are already active for this account",
    "unknown_account": "The account is no longer available on this VPS",
    "failed": "The worker could not complete the request",
}


def action_params(payload):
    action = payload.get("action")
    if action == "save":
        try:
            start = date.fromisoformat(payload.get("start"))
            end = date.fromisoformat(payload.get("end"))
        except (ValueError, TypeError):
            raise ValueError("Choose valid start and end dates.") from None
        if start > end:
            raise ValueError("The start date must be on or before the end date.")
        return {"action": action, "start": start.isoformat(), "end": end.isoformat()}
    if action == "start":
        clock = payload.get("time")
        if not isinstance(clock, str) or not re.fullmatch(r"0[345]:[0-5][0-9]", clock) or time.fromisoformat(clock) > time(5):
            raise ValueError("Choose a daily run time between 3:00 and 5:00 a.m. Pacific.")
        return {"action": action, "time": clock}
    if action == "stop":
        return {"action": action}
    raise ValueError("Choose Save now, Start daily saves, or Stop daily saves.")


def command_result(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), str) or not COMMAND_ID.fullmatch(payload["id"]):
        raise ValueError("Invalid command result.")
    outcome = payload.get("outcome")
    if not isinstance(outcome, str) or outcome not in RESULT_MESSAGES:
        raise ValueError("Invalid command result.")
    result = {"id": payload["id"], "outcome": outcome}
    if outcome == "saved":
        for field in ("added", "existing"):
            count = payload.get(field)
            if type(count) is not int or not 0 <= count < 2**31:
                raise ValueError("Invalid lead count.")
            result[field] = count
    elif outcome == "started":
        try:
            result["run_date"] = date.fromisoformat(payload.get("run_date")).isoformat()
        except (ValueError, TypeError):
            raise ValueError("Invalid first run date.") from None
    return result


class WorkerCommands:
    def __init__(self, path):
        self.path = path
        with closing(connect(path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS command_outbox (
                    worker TEXT PRIMARY KEY,
                    result TEXT NOT NULL
                )
            """)

    def pending(self, worker):
        with closing(connect(self.path)) as db:
            row = db.execute("SELECT result FROM command_outbox WHERE worker = ?", (worker,)).fetchone()
        return row[0] if row else None

    def clear(self, worker, result):
        with closing(connect(self.path)) as db, db:
            db.execute("DELETE FROM command_outbox WHERE worker = ? AND result = ?", (worker, result))

    def store(self, worker, result):
        with closing(connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO command_outbox VALUES (?, ?)", (worker, result))


def execute_command(command, codes, scheduler, save):
    result = {"id": command["id"], "outcome": "unknown_account"}
    code = codes.get(command["account"])
    if not code:
        return result
    try:
        params = action_params(command)
        if params["action"] == "save":
            saved = save(code, date.fromisoformat(params["start"]), date.fromisoformat(params["end"]))
            result.update(outcome="saved", added=saved["added"], existing=saved["existing"])
        elif params["action"] == "start":
            first = scheduler.start_daily(code, params["time"])
            if first:
                result.update(outcome="started", run_date=first.isoformat())
            else:
                result.update(outcome="already_scheduled")
        else:
            scheduler.stop_daily(code)
            result.update(outcome="stopped")
    except Exception:
        result = {"id": command["id"], "outcome": "failed"}
    return result
