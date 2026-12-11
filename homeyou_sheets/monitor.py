"""Receive authenticated worker status without exposing the dashboard."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import re
import sqlite3
from threading import Event, Lock, Thread
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
import requests

from .alerts import print_alert_status, whatsapp_alerts
from .scheduler import STATE_DIR, connect, now_timestamp
from .remote_actions import (
    ACCOUNT_KEY, COMMAND_ID, COMMAND_TIMEOUT, WorkerCommands, action_params, command_result, execute_command,
)


MONITOR_DB = STATE_DIR / "workers.sqlite3"
WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}")
MAX_ACCOUNTS = 200
MAX_REPORT_BYTES = 65536
ACCOUNT_STATES = {"Idle", "Scheduled", "Running", "Saved", "Failed", "Stopped"}


def worker_registry():
    tokens = json.loads(os.getenv("HOMEYOU_MONITOR_WORKERS") or "{}")
    if not isinstance(tokens, dict) or any(
        not WORKER_ID.fullmatch(worker) or not valid_token(token) for worker, token in tokens.items()
    ) or len(set(tokens.values())) != len(tokens):
        raise ValueError("HOMEYOU_MONITOR_WORKERS must map worker IDs to unique, URL-safe tokens of at least 32 characters.")
    return tokens


def valid_token(token):
    return isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token) is not None


class MonitorStore:
    def __init__(self, path=MONITOR_DB):
        self.path = path
        with closing(connect(path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS reports (
                    worker TEXT PRIMARY KEY,
                    received INTEGER NOT NULL,
                    accounts TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS commands (
                    id TEXT PRIMARY KEY,
                    worker TEXT NOT NULL,
                    account TEXT NOT NULL,
                    created INTEGER NOT NULL,
                    sent INTEGER,
                    params TEXT NOT NULL,
                    result TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS commands_worker_account ON commands(worker, account)")

    def record(self, worker, accounts):
        with closing(connect(self.path)) as db, db:
            db.execute("""
                INSERT INTO reports(worker, received, accounts) VALUES (?, ?, ?)
                ON CONFLICT(worker) DO UPDATE SET received = excluded.received, accounts = excluded.accounts
            """, (worker, now_timestamp(), json.dumps(accounts)))

    def workers(self, registry):
        with closing(connect(self.path)) as db:
            reports = {worker: (received, json.loads(accounts)) for worker, received, accounts in db.execute(
                "SELECT worker, received, accounts FROM reports"
            )}
            latest = {(worker, account): (command_id, created, sent, json.loads(params), json.loads(result) if result else None)
                      for worker, account, command_id, created, sent, params, result in db.execute("""
                          SELECT worker, account, id, created, sent, params, result FROM commands
                          WHERE rowid IN (SELECT MAX(rowid) FROM commands GROUP BY worker, account)
                      """)}
        now = now_timestamp()
        workers = []
        for worker in sorted(registry):
            received, accounts = reports.get(worker, (None, []))
            state = "Waiting" if received is None else "Online" if now - received < 180 else "Offline"
            for account in accounts:
                command = latest.get((worker, account.get("key")))
                if command:
                    command_id, created, sent, params, result = command
                    account["command"] = {
                        "id": command_id, "action": params["action"],
                        "state": command_state(now, created, sent, result), "result": result,
                    }
            workers.append({"worker": worker, "last_check": received, "state": state, "accounts": accounts})
        return workers

    def enqueue(self, registry, payload):
        worker, account = payload.get("worker"), payload.get("account")
        if not isinstance(worker, str) or worker not in registry:
            raise ValueError("Choose a registered VPS.")
        if not isinstance(account, str) or not ACCOUNT_KEY.fullmatch(account):
            raise ValueError("Choose a VPS account.")
        params = action_params(payload)
        now = now_timestamp()
        with closing(connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            report = db.execute("SELECT received, accounts FROM reports WHERE worker = ?", (worker,)).fetchone()
            if not report or now - report[0] >= 180 or not any(
                item.get("key") == account for item in json.loads(report[1])
            ):
                raise ValueError("This VPS account is offline or remote controls are disabled.")
            previous = db.execute("""
                SELECT created, sent, result FROM commands WHERE worker = ? AND account = ? ORDER BY rowid DESC LIMIT 1
            """, (worker, account)).fetchone()
            if previous and command_state(now, *previous) in {"Queued", "Sent"}:
                raise ValueError("This account already has an outstanding command.")
            db.execute(
                "INSERT INTO commands(id, worker, account, created, params) VALUES (?, ?, ?, ?, ?)",
                (uuid4().hex, worker, account, now, json.dumps(params)),
            )

    def activity(self, registry):
        now = now_timestamp()
        pacific = ZoneInfo("America/Los_Angeles")
        today = datetime.fromtimestamp(now, pacific).date()
        start = datetime.combine(today - timedelta(days=29), datetime.min.time(), pacific)
        history = []
        totals = {"commands": 0, "completed": 0, "issues": 0, "leads_added": 0}
        daily = {}
        days = {(today - timedelta(days=offset)).isoformat(): 0 for offset in range(6, -1, -1)}
        with closing(connect(self.path)) as db:
            names = {(worker, account["key"]): account["name"]
                     for worker, payload in db.execute("SELECT worker, accounts FROM reports")
                     for account in json.loads(payload) if "key" in account}
            rows = db.execute("""
                SELECT worker, account, created, sent, params, result FROM commands
                WHERE created >= ? ORDER BY created DESC, rowid DESC
            """, (int(start.timestamp()),))
            for worker, account, created, sent, params, result in rows:
                if worker not in registry:
                    continue
                result = json.loads(result) if result else None
                state = command_state(now, created, sent, result)
                day = datetime.fromtimestamp(created, pacific).date().isoformat()
                bucket = daily.setdefault((day, worker), dict.fromkeys(totals, 0))
                counts = {"commands": 1, "completed": int(state == "Completed"),
                          "issues": int(state in {"Failed", "Expired", "Unconfirmed"}),
                          "leads_added": result["added"] if result and result["outcome"] == "saved" else 0}
                for key, count in counts.items():
                    totals[key] += count
                    bucket[key] += count
                if day in days:
                    days[day] += 1
                if len(history) < 100:
                    params = json.loads(params)
                    history.append({
                        "worker": worker, "account": names.get((worker, account), "Account " + account[:8]),
                        "created": created, "state": state, "action": params["action"], "params": params,
                        "result": result,
                    })
        return {
            "history": history, "totals": totals, "days": days, "today": today.isoformat(),
            "daily": [{"day": day, "worker": worker, **counts} for (day, worker), counts in daily.items()],
        }

    def exchange(self, worker, accounts, result, poll):
        now = now_timestamp()
        with closing(connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if result:
                db.execute("""
                    UPDATE commands SET result = ? WHERE id = ? AND worker = ? AND sent IS NOT NULL AND result IS NULL
                """, (json.dumps(result), result["id"], worker))
            if not poll:
                return None
            available = {account["key"] for account in accounts if "key" in account}
            candidates = db.execute("""
                SELECT id, account, params FROM commands
                WHERE worker = ? AND sent IS NULL AND created > ? ORDER BY rowid
            """, (worker, now - COMMAND_TIMEOUT))
            for command_id, account, params in candidates:
                if account in available:
                    db.execute("UPDATE commands SET sent = ? WHERE id = ?", (now, command_id))
                    return {"id": command_id, "account": account, **json.loads(params)}
        return None


def command_state(now, created, sent, result):
    if result:
        if isinstance(result, str):
            result = json.loads(result)
        return "Completed" if result["outcome"] in {"saved", "started", "stopped"} else "Failed"
    if sent is not None:
        return "Sent" if now - sent < COMMAND_TIMEOUT else "Unconfirmed"
    return "Queued" if now - created < COMMAND_TIMEOUT else "Expired"


def validate_accounts(payload):
    if not isinstance(payload, list) or len(payload) > MAX_ACCOUNTS:
        raise ValueError("Invalid account list.")
    accounts = []
    for account in payload:
        if not isinstance(account, dict):
            raise ValueError("Invalid account status.")
        name, state, next_run, result = (account.get(key) for key in ("name", "state", "next_run", "last_result"))
        if (
            not isinstance(name, str) or not 1 <= len(name) <= 64 or not name.isprintable()
            or not isinstance(state, str) or state not in ACCOUNT_STATES
            or (next_run is not None and (type(next_run) is not int or not 0 < next_run < 253402300800))
            or (result is not None and result not in ("Saved", "Failed"))
        ):
            raise ValueError("Invalid account status.")
        accounts.append({"name": name, "state": state, "next_run": next_run, "last_result": result})
        key = account.get("key")
        if key is not None:
            if not isinstance(key, str) or not ACCOUNT_KEY.fullmatch(key):
                raise ValueError("Invalid account identifier.")
            accounts[-1]["key"] = key
    return accounts


class StatusReceiver(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def do_POST(self):
        if self.path != "/api/heartbeat":
            self.send_error(404)
            return
        worker = self.headers.get("X-Homeyou-Worker", "")
        token = self.server.registry.get(worker)
        authorization = self.headers.get("Authorization", "").encode()
        if token is None or not hmac.compare_digest(authorization, b"Bearer " + token.encode()):
            self.send_error(401)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= MAX_REPORT_BYTES:
                raise ValueError("Invalid status report size or content type.")
            payload = json.loads(self.rfile.read(length))
            accounts = validate_accounts(payload.get("accounts") if isinstance(payload, dict) else payload)
            result = command_result(payload["result"]) if isinstance(payload, dict) and "result" in payload else None
            poll = isinstance(payload, dict) and payload.get("poll") is True
        except (ValueError, UnicodeDecodeError, TimeoutError):
            self.send_error(400)
            return
        self.server.store.record(worker, accounts)
        command = self.server.store.exchange(worker, accounts, result, poll) if poll or result else None
        self.send_response(200 if poll else 204)
        self.send_header("Cache-Control", "no-store")
        if poll:
            body = json.dumps({"command": command}).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if poll:
            self.wfile.write(body)


class Reporter:
    def __init__(self, monitor, url, worker, token, names, control=False):
        self.monitor = monitor
        self.url = url
        self.worker = worker
        self.token = token
        self.names = names
        self.control = control
        self.lock = Lock()

    def accounts(self):
        jobs = {}
        for job in self.monitor()["jobs"]:
            jobs.setdefault(job["code"], []).append(job)

        report = []
        codes = {}
        for code in sorted(jobs.keys() | self.names.keys())[:MAX_ACCOUNTS]:
            history = jobs.get(code, [])
            next_job = min(
                (job for job in history if job["status"] == "Scheduled"),
                key=lambda job: job["due"], default=None,
            )
            latest = max(history, key=lambda job: (job["claimed"] or 0, job["id"]), default=None)
            if any(job["status"] == "Running" for job in history):
                state = "Running"
            elif next_job:
                state = "Scheduled"
            else:
                state = latest["status"] if latest else "Idle"

            last_result = None
            if latest:
                match = re.match(r"Last run \d{4}-\d{2}-\d{2} . (Saved|Failed):", latest["detail"])
                last_result = match.group(1) if match else latest["status"] if latest["status"] in ("Saved", "Failed") else None
            alias = self.names.get(code)
            digest = hmac.new(self.token.encode(), code.encode(), hashlib.sha256).hexdigest()
            if alias is None:
                alias = f"Account {digest[:8]}"
            account = {"name": alias, "state": state, "next_run": next_job["due"] if next_job else None,
                       "last_result": last_result}
            if self.control:
                account["key"] = digest
                codes[digest] = code
            report.append(account)
        return report, codes

    def send(self, *, poll=False, result=None):
        with self.lock:
            try:
                accounts, codes = self.accounts()
                payload = {"accounts": accounts, "poll": poll} if self.control else accounts
                if result:
                    payload["result"] = json.loads(result)
                response = requests.post(
                    self.url,
                    headers={"X-Homeyou-Worker": self.worker, "Authorization": "Bearer " + self.token},
                    json=payload, timeout=(2, 4), allow_redirects=False,
                )
                if response.status_code != (200 if poll else 204):
                    if response.status_code == 401:
                        logging.warning("Monitor receiver rejected the worker credentials. Match HOMEYOU_MONITOR_WORKER and HOMEYOU_MONITOR_TOKEN to the central registry.")
                    else:
                        logging.warning("Monitor receiver returned HTTP %s.", response.status_code)
                    return False, None, {}
                return True, response.json().get("command") if poll else None, codes
            except (requests.RequestException, sqlite3.Error, ValueError):
                logging.warning("Could not send worker status to the monitor receiver.")
                return False, None, {}

    def run_command(self, scheduler, save):
        if not self.control:
            return
        outbox = WorkerCommands(scheduler.path)
        pending = outbox.pending(self.worker)
        accepted, command, codes = self.send(poll=True, result=pending)
        if not accepted:
            return
        if pending:
            outbox.clear(self.worker, pending)
        if not (
            isinstance(command, dict) and isinstance(command.get("id"), str)
            and COMMAND_ID.fullmatch(command["id"]) and isinstance(command.get("account"), str)
        ):
            return
        result = json.dumps(execute_command(command, codes, scheduler, save))
        outbox.store(self.worker, result)
        accepted, _, _ = self.send(result=result)
        if accepted:
            outbox.clear(self.worker, result)


@contextmanager
def worker_reporting(monitor):
    url = os.getenv("HOMEYOU_MONITOR_URL")
    if not url:
        yield None
        return
    try:
        worker = os.getenv("HOMEYOU_MONITOR_WORKER", "")
        token = os.getenv("HOMEYOU_MONITOR_TOKEN", "")
        url_error = "HOMEYOU_MONITOR_URL must be an HTTPS URL ending in /api/heartbeat, or http://127.0.0.1:8766/api/heartbeat for an SSH tunnel."
        try:
            target = urlsplit(url)
            port = target.port
        except ValueError:
            raise ValueError(url_error) from None
        if (
            not target.hostname or target.username or target.password or target.query or target.fragment or port == 0
            or target.path != "/api/heartbeat"
            or (target.scheme != "https" and not (
                target.scheme == "http" and target.hostname in {"localhost", "127.0.0.1", "::1"}
            ))
        ):
            raise ValueError(url_error)
        if not WORKER_ID.fullmatch(worker):
            raise ValueError("HOMEYOU_MONITOR_WORKER needs a worker ID such as worker-1.")
        if not valid_token(token):
            raise ValueError("HOMEYOU_MONITOR_TOKEN must be 32–128 characters using letters, numbers, underscores, or hyphens.")
        try:
            names = json.loads(os.getenv("HOMEYOU_MONITOR_ACCOUNTS") or "{}")
        except ValueError:
            raise ValueError("HOMEYOU_MONITOR_ACCOUNTS must be valid JSON, such as a short link ID mapped to an account name.") from None
        if not isinstance(names, dict) or any(
            not re.fullmatch(r"[a-zA-Z0-9]+", code) or not isinstance(name, str)
            or not 1 <= len(name) <= 64 or not name.isprintable() or code.casefold() in name.casefold()
            for code, name in names.items()
        ):
            raise ValueError("HOMEYOU_MONITOR_ACCOUNTS must map short link IDs to names of up to 64 characters. Use only the ID as the key and keep it out of the display name.")
        configured_link = os.getenv("HOMEYOU_SESSION_SHORT_LINK", "")
        configured_account = re.fullmatch(
            r"https://(?:homeyou\.com|www\.homeyou\.com|pro\.homeyou\.com)/r/([a-zA-Z0-9]+)/?",
            configured_link,
        )
        if configured_account:
            names.setdefault(configured_account[1], None)
    except ValueError as error:
        logging.warning("%s Local scheduled saves will continue.", error)
        yield None
        return

    control = os.getenv("HOMEYOU_MONITOR_CONTROL", "").lower() == "true"
    reporter = Reporter(monitor, url, worker, token, names, control)
    closed = Event()

    def heartbeat():
        while not closed.wait(60):
            reporter.send()

    pulse = Thread(target=heartbeat, daemon=True)
    pulse.start()
    try:
        yield reporter
    finally:
        closed.set()
        pulse.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--alert-status", action="store_true", help="Show alert setup and recent delivery status without sending a message.")
    args = parser.parse_args()
    load_dotenv()
    try:
        registry = worker_registry()
        if not registry:
            raise ValueError("Configure HOMEYOU_MONITOR_WORKERS before starting the receiver.")
    except ValueError as error:
        parser.error(str(error))
    if args.alert_status:
        print_alert_status(MonitorStore(), registry)
        return
    with ThreadingHTTPServer(("127.0.0.1", args.port), StatusReceiver) as server:
        server.registry = registry
        server.store = MonitorStore()
        print(f"Status receiver running at http://127.0.0.1:{server.server_port}/api/heartbeat", flush=True)
        try:
            with whatsapp_alerts(server.store, registry):
                server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
