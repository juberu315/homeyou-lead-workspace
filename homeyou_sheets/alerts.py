"""Send WhatsApp alerts for incidents observed by the central receiver."""

from contextlib import closing, contextmanager
import json
import logging
import os
import re
from threading import Event, Thread

import requests

from .scheduler import connect, now_timestamp


def group_message(variables):
    worker, subject, detail = (variables[key] for key in ("1", "2", "3"))
    return f"Homeyou alert\nServer: {worker}\nAccount or service: {subject}\nStatus: {detail}"


class WhatsAppGroup:
    def __init__(self):
        self.phone_id = os.getenv("HOMEYOU_META_PHONE_NUMBER_ID", "")
        self.token = os.getenv("HOMEYOU_META_ACCESS_TOKEN", "")
        self.group = os.getenv("HOMEYOU_WHATSAPP_GROUP_ID", "")
        self.version = os.getenv("HOMEYOU_META_GRAPH_VERSION") or "v24.0"
        if not re.fullmatch(r"[0-9]+", self.phone_id) or not re.fullmatch(r"v[0-9]+\.[0-9]+", self.version):
            raise ValueError("Check HOMEYOU_META_PHONE_NUMBER_ID and HOMEYOU_META_GRAPH_VERSION.")
        if not self.token or any(character.isspace() for character in self.token):
            raise ValueError("Set HOMEYOU_META_ACCESS_TOKEN.")
        if not re.fullmatch(r"[A-Za-z0-9_+=/-]+", self.group):
            raise ValueError("Set HOMEYOU_WHATSAPP_GROUP_ID to the Groups API group ID.")

    def send(self, variables):
        response = requests.post(
            f"https://graph.facebook.com/{self.version}/{self.phone_id}/messages",
            headers={"Authorization": "Bearer " + self.token},
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "group",
                "to": self.group,
                "type": "text",
                "text": {"body": group_message(variables)},
            },
            timeout=(3, 8),
            allow_redirects=False,
        )
        if response.status_code != 200:
            logging.warning("WhatsApp group alert was not accepted by Meta (HTTP %s). It will be retried.", response.status_code)
            return False
        return True


class UltraMsgGroup:
    def __init__(self):
        self.instance = os.getenv("HOMEYOU_ULTRAMSG_INSTANCE_ID", "")
        self.token = os.getenv("HOMEYOU_ULTRAMSG_TOKEN", "")
        self.group = os.getenv("HOMEYOU_WHATSAPP_GROUP_ID", "")
        if not re.fullmatch(r"instance[0-9]+", self.instance):
            raise ValueError("Set HOMEYOU_ULTRAMSG_INSTANCE_ID to your UltraMsg instance ID (for example, instance12345).")
        if not self.token or any(character.isspace() for character in self.token):
            raise ValueError("Set HOMEYOU_ULTRAMSG_TOKEN.")
        if not re.fullmatch(r"[0-9]+(?:-[0-9]+)?@g\.us", self.group):
            raise ValueError("Set HOMEYOU_WHATSAPP_GROUP_ID to the UltraMsg group ID ending in @g.us.")

    def send(self, variables):
        response = requests.post(
            f"https://api.ultramsg.com/{self.instance}/messages/chat",
            data={"token": self.token, "to": self.group, "body": group_message(variables)},
            timeout=(3, 8),
            allow_redirects=False,
        )
        if 200 <= response.status_code < 300:
            try:
                result = response.json()
            except ValueError:
                result = None
            if isinstance(result, dict) and result.get("sent") in (True, "true") and not result.get("error"):
                return True
        logging.warning("UltraMsg did not confirm the WhatsApp group alert (HTTP %s). It will be retried.", response.status_code)
        return False


def observations(workers):
    for worker in workers:
        name = worker["worker"]
        if worker["state"] in {"Online", "Offline"}:
            yield (name, "", "heartbeat"), name, "VPS", worker["state"]
        for account in worker["accounts"]:
            label = account["name"]
            key = account.get("key") or label
            result = account["last_result"]
            if result in {"Saved", "Failed"}:
                yield (name, key, "save"), name, label, result
            command = account.get("command")
            if command:
                # The command ID distinguishes successive failures for the same action.
                yield (name, key, "command"), name, label, f"{command['id']}:{command['state']}"


def alert_detail(kind, state, previous):
    if kind == "heartbeat":
        if state == "Offline":
            return "Offline. No worker check-in for at least 3 minutes"
        if previous == "Offline":
            return "Back online. Worker check-ins resumed"
    elif kind == "save":
        if state == "Failed":
            return "Scheduled Google Sheets save failed"
        if previous == "Failed":
            return "Scheduled Google Sheets save recovered"
    else:
        command = state.split(":", 1)[1]
        if command in {"Failed", "Expired", "Unconfirmed"}:
            return f"Dashboard command {command.lower()}. Check the VPS monitor"
    return None


class AlertQueue:
    def __init__(self, path):
        self.path = path
        with closing(connect(path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS alert_state (
                    subject TEXT PRIMARY KEY,
                    state TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS alert_outbox (
                    id INTEGER PRIMARY KEY,
                    variables TEXT NOT NULL,
                    retry_after INTEGER NOT NULL DEFAULT 0
                )
            """)

    def observe(self, workers):
        with closing(connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = dict(db.execute("SELECT subject, state FROM alert_state"))
            for identity, worker, subject, state in observations(workers):
                key = json.dumps(identity)
                old = previous.get(key)
                if old == state:
                    continue
                detail = alert_detail(identity[2], state, old)
                if detail:
                    variables = {"1": worker, "2": subject, "3": detail}
                    db.execute("INSERT INTO alert_outbox(variables) VALUES (?)", (json.dumps(variables),))
                db.execute("INSERT OR REPLACE INTO alert_state VALUES (?, ?)", (key, state))

    def deliver(self, sender):
        for _ in range(10):
            with closing(connect(self.path)) as db:
                item = db.execute(
                    "SELECT id, variables FROM alert_outbox WHERE retry_after <= ? ORDER BY id LIMIT 1",
                    (now_timestamp(),),
                ).fetchone()
            if item is None:
                return
            item_id, variables = item
            try:
                accepted = sender.send(json.loads(variables))
            except requests.RequestException:
                logging.warning("Could not reach the WhatsApp provider to send an alert. It will be retried.")
                accepted = False
            with closing(connect(self.path)) as db, db:
                if accepted:
                    db.execute("DELETE FROM alert_outbox WHERE id = ?", (item_id,))
                else:
                    db.execute("UPDATE alert_outbox SET retry_after = ? WHERE retry_after = 0 OR retry_after <= ?",
                               (now_timestamp() + 120, now_timestamp()))
                    return


@contextmanager
def whatsapp_alerts(store, registry):
    if os.getenv("HOMEYOU_WHATSAPP_ALERTS", "").lower() != "true":
        yield
        return
    try:
        provider = os.getenv("HOMEYOU_WHATSAPP_PROVIDER") or "ultramsg"
        if provider == "ultramsg":
            sender = UltraMsgGroup()
        elif provider == "meta-group":
            sender = WhatsAppGroup()
        else:
            raise ValueError("Set HOMEYOU_WHATSAPP_PROVIDER to ultramsg or meta-group.")
    except ValueError as error:
        logging.warning("WhatsApp alerts are disabled. %s", error)
        yield
        return

    queue = AlertQueue(store.path)
    closed = Event()

    def watch():
        while not closed.is_set():
            try:
                queue.observe(store.workers(registry))
                queue.deliver(sender)
            except Exception:
                logging.exception("Could not process WhatsApp alerts.")
            closed.wait(20)

    thread = Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        closed.set()
