"""Serve a local dashboard for exporting Homeyou leads."""

import argparse
from datetime import date
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryFile
from threading import Lock
from urllib.parse import urljoin, urlsplit

from dotenv import load_dotenv
from google.auth.exceptions import GoogleAuthError
from gspread.exceptions import GSpreadException
import requests

from .account_leads import LeadSheetError, save_account_leads
from .alerts import alert_addresses
from .monitor import MonitorStore, worker_registry, worker_reporting
from .scheduler import Scheduler, sheet_write


PRO_HOST = "pro.homeyou.com"
EXPORT_URL = f"https://{PRO_HOST}/leads/export"
REDIRECT_HOSTS = {"homeyou.com", "www.homeyou.com", PRO_HOST}
SHORT_LINK = re.compile(r"https://(?:homeyou\.com|www\.homeyou\.com|pro\.homeyou\.com)/r/([a-zA-Z0-9]+)/?")
SESSION_COOKIE = re.compile(r"PHPSESSID=[a-zA-Z0-9,-]+")
DASHBOARD_FILES = {
    "/": ("dashboard.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
}


class ExportError(Exception):
    pass


def short_code(value):
    match = SHORT_LINK.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match:
        raise ValueError("Enter a valid HTTPS Homeyou short link.")
    return match.group(1)


def parse_export(data):
    code = short_code(data.get("short_link"))
    try:
        start = date.fromisoformat(data.get("start"))
        end = date.fromisoformat(data.get("end"))
    except (TypeError, ValueError):
        raise ValueError("Enter valid start and end dates.") from None
    if start > end:
        raise ValueError("The start date must be on or before the end date.")
    return code, start, end


def export_params(start, end):
    return {"query_string": "", "start": start.strftime("%m/%d/%Y"), "end": end.strftime("%m/%d/%Y")}


def save_export(client, code, start, end):
    with requests.Session() as session:
        with client.download(session, code, export_params(start, end)) as response:
            if download_extension(response) != ".csv":
                raise ExportError("Homeyou must return a CSV to save leads to Google Sheets.")
            content = response.content
    with sheet_write():
        return save_account_leads(code, content)


def new_cookie(session, code):
    url = f"https://homeyou.com/r/{code}"
    for _ in range(10):
        target = urlsplit(url)
        if target.scheme != "https" or target.netloc not in REDIRECT_HOSTS:
            break
        with session.get(url, timeout=30, allow_redirects=False, stream=True) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                continue
            response.raise_for_status()
            if target.hostname == PRO_HOST:
                cookie = requests.cookies.get_cookie_header(
                    session.cookies, requests.Request("GET", EXPORT_URL).prepare()
                )
                if cookie:
                    for part in cookie.split(";"):
                        if SESSION_COOKIE.fullmatch(part.strip()):
                            return part.strip()
            break
    raise ExportError("Homeyou did not provide a session cookie for this short link.")


class ExportClient:
    def __init__(self):
        self.cookies = {}
        self.lock = Lock()
        configured_link = os.getenv("HOMEYOU_SESSION_SHORT_LINK")
        configured_cookie = os.getenv("HOMEYOU_SESSION_COOKIE", "")
        if configured_link and SESSION_COOKIE.fullmatch(configured_cookie):
            self.cookies[short_code(configured_link)] = configured_cookie

    def download(self, session, code, params):
        with self.lock:
            cookie = self.cookies.get(code)
        if cookie:
            response = self.request_export(session, cookie, params)
            if not self.needs_session(response):
                return response
            response.close()
            with self.lock:
                if self.cookies.get(code) == cookie:
                    self.cookies.pop(code)

        cookie = new_cookie(session, code)
        response = self.request_export(session, cookie, params)
        if self.needs_session(response):
            response.close()
            raise ExportError("Homeyou requires sign-in to export leads for this short link.")
        if response.ok and response.headers.get("Content-Disposition"):
            with self.lock:
                self.cookies[code] = cookie
        return response

    @staticmethod
    def request_export(session, cookie, params):
        return session.get(
            EXPORT_URL, params=params, headers={"Cookie": cookie},
            timeout=(10, 90), allow_redirects=False, stream=True,
        )

    @staticmethod
    def needs_session(response):
        location = urlsplit(response.headers.get("Location", ""))
        return response.status_code in {401, 403} or (
            response.is_redirect and location.path.rstrip("/") in {"/login", "/signin"}
        )


def download_extension(response):
    disposition = Message()
    disposition["Content-Disposition"] = response.headers.get("Content-Disposition", "")
    extension = Path(disposition.get_filename("") or "").suffix.lower()
    if response.status_code != 200 or disposition.get_content_disposition() != "attachment":
        raise ExportError("Homeyou did not return a downloadable lead export.")
    return extension if re.fullmatch(r"\.[a-z0-9]{1,8}", extension) else ".xlsx"


class DashboardHandler(BaseHTTPRequestHandler):
    def send_content(self, code, content_type, content):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def send_json_error(self, code, message):
        self.send_content(code, "application/json", json.dumps({"error": message}).encode())

    def is_local_request(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (
            origin is None or origin in {f"http://{host}" for host in hosts}
        )

    def do_GET(self):
        if not self.is_local_request():
            self.send_error(404)
            return
        if self.path == "/api/schedules":
            if self.server.central_only:
                self.send_error(404)
                return
            self.send_content(200, "application/json", json.dumps(self.server.scheduler.monitor()).encode())
            return
        if self.path == "/api/workers":
            workers = self.server.monitor_store.workers(self.server.worker_registry) if self.server.monitor_store else []
            try:
                addresses = alert_addresses()
            except ValueError:
                addresses = {}
            try:
                configured_stations = json.loads(os.getenv("HOMEYOU_MONITOR_STATIONS") or "{}")
            except ValueError:
                configured_stations = {}
            stations = configured_stations if isinstance(configured_stations, dict) else {}
            for worker in workers:
                worker["address"] = addresses.get(worker["worker"])
                station = stations.get(worker["worker"])
                worker["station"] = station.strip() if isinstance(station, str) and station.isprintable() else None
            self.send_content(200, "application/json", json.dumps({"workers": workers}).encode())
            return
        if self.path == "/api/worker-activity":
            activity = self.server.monitor_store.activity(self.server.worker_registry) if self.server.monitor_store else None
            self.send_content(200, "application/json", json.dumps(activity).encode())
            return
        asset = DASHBOARD_FILES.get(self.path)
        if asset is None:
            self.send_error(404)
            return
        filename, content_type = asset
        content = Path(__file__).with_name(filename).read_bytes()
        if self.path == "/" and self.server.central_only:
            content = content.replace(b"<body>", b'<body data-mode="central">', 1)
        self.send_content(200, content_type, content)

    def do_POST(self):
        if self.path not in {"/api/export", "/api/save", "/api/schedule", "/api/stop", "/api/worker-command"} or not self.is_local_request():
            self.send_json_error(404, "Invalid dashboard request.")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 4096:
                raise ValueError("Send a Homeyou short link and a date range.")
            data = json.loads(self.rfile.read(length))
            if self.server.central_only and self.path != "/api/worker-command":
                self.send_json_error(404, "Choose a worker in the VPS monitor.")
                return
            if not isinstance(data, dict):
                raise ValueError("Send a Homeyou short link and a date range.")
            if self.path == "/api/worker-command":
                if not self.server.monitor_store:
                    raise ValueError("Configure the VPS monitor first.")
                self.server.monitor_store.enqueue(self.server.worker_registry, data)
                self.send_content(202, "application/json", b'{"queued": true}')
                return
            if self.path == "/api/stop":
                self.server.scheduler.stop(data.get("id"))
                self.send_content(200, "application/json", b'{"stopped": true}')
                return
            if self.path == "/api/schedule":
                code = short_code(data.get("short_link"))
                run_date = self.server.scheduler.add(code, None, None, None, data.get("daily_time") or "")
                self.send_content(201, "application/json", json.dumps({"run_date": run_date.isoformat()}).encode())
                return
            code, start, end = parse_export(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self.send_json_error(400, "The dashboard sent an invalid request.")
            return
        except ValueError as error:
            self.send_json_error(400, str(error))
            return

        try:
            if self.path == "/api/save":
                result = save_export(self.server.export_client, code, start, end)
                self.send_content(200, "application/json", json.dumps(result).encode())
            else:
                with requests.Session() as session, self.server.export_client.download(
                    session, code, export_params(start, end)
                ) as response:
                    extension = download_extension(response)
                    self.send_download(response, f"homeyou-leads-{start}-{end}{extension}")
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ExportError, LeadSheetError) as error:
            self.send_json_error(502, str(error))
        except requests.RequestException:
            self.send_json_error(502, "Could not reach the export service. Try again.")
        except (GSpreadException, GoogleAuthError, OSError):
            self.send_json_error(502, "Could not complete the export. For Google Sheets, check the service account and spreadsheet access.")

    def send_download(self, response, filename):
        with TemporaryFile() as output:
            for chunk in response.iter_content(chunk_size=65536):
                output.write(chunk)
            size = output.tell()
            output.seek(0)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            shutil.copyfileobj(output, self.wfile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run-schedules", action="store_true", help="Run due jobs and exit.")
    mode.add_argument("--central", action="store_true", help="Serve only the central VPS controls.")
    args = parser.parse_args()
    load_dotenv()
    if args.run_schedules:
        scheduler = Scheduler()
        client = ExportClient()
        def save(code, start, end):
            return save_export(client, code, start, end)

        with worker_reporting(scheduler.monitor) as reporter:
            if reporter:
                reporter.run_command(scheduler, save)
            scheduler.run_due(save, reporter.send if reporter else None)
        return
    try:
        registry = worker_registry()
        if args.central and not registry:
            raise ValueError("Set HOMEYOU_MONITOR_WORKERS in .env to register your VPS workers.")
    except ValueError as error:
        parser.error(str(error))
    with ThreadingHTTPServer(("127.0.0.1", args.port), DashboardHandler) as server:
        server.central_only = args.central
        if not args.central:
            server.export_client = ExportClient()
            server.scheduler = Scheduler()
        server.worker_registry = registry
        server.monitor_store = MonitorStore() if registry else None
        print(f"Homeyou dashboard running at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
