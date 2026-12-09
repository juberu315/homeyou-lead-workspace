"""Send WhatsApp alerts for incidents observed by the central receiver."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from ipaddress import ip_address
import json
import logging
import os
import re
from threading import Event, Thread

import requests

from .scheduler import connect, now_timestamp


def group_message(variables):
    worker, subject, detail = (variables[key] for key in ("1", "2", "3"))
    address = variables.get("4")
    lines = ["Homeyou VPS update", f"Worker: {worker}"]
    if address:
        lines.append(f"Account: {address}")
    if subject != "VPS":
        lines.append(f"Homeyou account: {subject}")
    lines.extend(["", detail])
    return "\n".join(lines)


def alert_addresses():
    try:
        values = json.loads(os.getenv("HOMEYOU_WHATSAPP_VPS_IPS") or "{}")
        if not isinstance(values, dict) or any(not isinstance(value, str) for value in values.values()):
            raise ValueError
        return {worker: str(ip_address(value)) for worker, value in values.items()}
    except ValueError:
        raise ValueError("HOMEYOU_WHATSAPP_VPS_IPS must map worker IDs to IPv4 or IPv6 addresses.") from None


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
            return "This worker is offline. It hasn't checked in for at least 3 minutes."
        if previous == "Offline":
            return "This worker is back online and checking in again."
    elif kind == "save":
        if state == "Failed":
            return "The scheduled Google Sheets save failed. Check this account in the dashboard."
        if previous == "Failed":
            return "The scheduled Google Sheets save is working again."
    else:
        command = state.split(":", 1)[1]
        if command in {"Failed", "Expired", "Unconfirmed"}:
            return f"Dashboard command status: {command.lower()}. Check this account in the VPS monitor."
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
            db.execute("""
                CREATE TABLE IF NOT EXISTS alert_delivery (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    attempted INTEGER NOT NULL,
                    accepted INTEGER NOT NULL
                )
            """)

    def status(self):
        with closing(connect(self.path)) as db:
            pending = db.execute("SELECT COUNT(*) FROM alert_outbox").fetchone()[0]
            last = db.execute("SELECT attempted, accepted FROM alert_delivery WHERE id = 1").fetchone()
        return pending, last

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

    def deliver(self, sender, addresses=None):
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
                message = json.loads(variables)
                address = (addresses or {}).get(message["1"])
                if address:
                    message["4"] = address
                accepted = sender.send(message)
            except requests.RequestException:
                logging.warning("Could not reach the WhatsApp provider to send an alert. It will be retried.")
                accepted = False
            with closing(connect(self.path)) as db, db:
                db.execute("INSERT OR REPLACE INTO alert_delivery VALUES (1, ?, ?)", (now_timestamp(), accepted))
                if accepted:
                    db.execute("DELETE FROM alert_outbox WHERE id = ?", (item_id,))
                else:
                    db.execute("UPDATE alert_outbox SET retry_after = ? WHERE retry_after = 0 OR retry_after <= ?",
                               (now_timestamp() + 120, now_timestamp()))
                    return


def configured_sender():
    if os.getenv("HOMEYOU_WHATSAPP_ALERTS", "").lower() != "true":
        return None, None
    provider = os.getenv("HOMEYOU_WHATSAPP_PROVIDER") or "ultramsg"
    if provider == "ultramsg":
        return provider, UltraMsgGroup()
    if provider == "meta-group":
        return provider, WhatsAppGroup()
    raise ValueError("Set HOMEYOU_WHATSAPP_PROVIDER to ultramsg or meta-group.")


def print_alert_status(store, registry):
    try:
        provider, sender = configured_sender()
        print(f"WhatsApp alerts enabled. Provider: {provider}." if sender else "WhatsApp alerts disabled. Set HOMEYOU_WHATSAPP_ALERTS=true.")
    except ValueError as error:
        print(f"WhatsApp configuration error. {error}")
    try:
        addresses = alert_addresses()
    except ValueError as error:
        addresses = {}
        print(f"WhatsApp IP configuration error. {error}")
    for worker in store.workers(registry):
        name = worker["worker"]
        address = f" ({addresses[name]})" if name in addresses else ""
        print(f"{name}{address}: {worker['state']}")
    pending, last = AlertQueue(store.path).status()
    print(f"Pending alerts: {pending}")
    if last:
        attempted, accepted = last
        when = datetime.fromtimestamp(attempted, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(f"Last alert attempt: {'accepted by provider' if accepted else 'not accepted'} at {when}.")
    else:
        print("No alert delivery attempts recorded.")


@contextmanager
def whatsapp_alerts(store, registry):
    try:
        provider, sender = configured_sender()
    except ValueError as error:
        logging.warning("WhatsApp alerts are disabled. %s", error)
        yield
        return
    if sender is None:
        yield
        return

    try:
        addresses = alert_addresses()
    except ValueError as error:
        addresses = {}
        logging.warning("%s Alerts will continue without VPS IPs.", error)
    queue = AlertQueue(store.path)
    print(f"WhatsApp alerts enabled ({provider}).", flush=True)
    closed = Event()

    def watch():
        while not closed.is_set():
            try:
                queue.observe(store.workers(registry))
                queue.deliver(sender, addresses)
            except Exception:
                logging.exception("Could not process WhatsApp alerts.")
            closed.wait(20)

    thread = Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        closed.set()
