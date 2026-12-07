"""Fetch one website or resolve a CSV of source URLs using ScrapingAnt."""

import argparse
import csv
import math
import os
import re
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from itertools import islice
from pathlib import Path
from string import digits, ascii_lowercase
from threading import Lock, local
from time import monotonic, sleep, time
from urllib.parse import urlsplit

import requests
from dotenv import load_dotenv
from redis import Redis
from redis.exceptions import RedisError

from .lead_rows import FIELDS, LEAD_URL, id_in_range, parse_id

ENDPOINT = "https://api.scrapingant.com/v2/markdown"
ID_CHARACTERS = digits + ascii_lowercase


class ScrapingAntHTTPError(ValueError):
    def __init__(self, status_code, retry_after=None):
        self.status_code = status_code
        self.retry_after = retry_after
        message = f"ScrapingAnt returned HTTP {status_code}"
        if status_code == 409:
            message += "; reduce SCRAPINGANT_WORKERS if the concurrency limit was reached"
        super().__init__(message)


def template_rows(template, start, end):
    for number in range(int(start, 36), int(end, 36) + 1):
        characters = []
        for _ in start:
            number, index = divmod(number, 36)
            characters.append(ID_CHARACTERS[index])
        source_id = "".join(reversed(characters))
        yield {"id": source_id, "requested_url": template.replace("{id}", source_id)}


def validate_source(url):
    parsed = urlsplit(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("requested_url must be an HTTP(S) URL without credentials")
    host = parsed.hostname.rstrip(".")
    if re.search(r"(?:^|\.)google\.", host):
        raise ValueError("Google domains are outside ScrapingAnt's one-credit pricing")


def fetch_page(session, api_key, url, timeout=60, endpoint=ENDPOINT,
               browser="false", proxy_type="datacenter"):
    response = session.get(
        endpoint,
        params={"url": url, "browser": browser, "proxy_type": proxy_type, "timeout": timeout},
        headers={"x-api-key": api_key},
        timeout=timeout + 30,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise ScrapingAntHTTPError(response.status_code, response.headers.get("Retry-After"))
    cost = response.headers.get("Ant-credits-cost")
    if cost != "1":
        raise ValueError("ScrapingAnt did not report a one-credit charge")
    payload = response.json()
    final_url = payload.get("url") if isinstance(payload, dict) else None
    if not isinstance(final_url, str):
        raise ValueError("ScrapingAnt response is missing the final URL")
    parsed = urlsplit(final_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("ScrapingAnt returned an invalid final URL")
    return payload


def resolve_url(session, api_key, url, timeout=60, endpoint=ENDPOINT,
                browser="false", proxy_type="datacenter"):
    final_url = fetch_page(session, api_key, url, timeout, endpoint, browser, proxy_type)["url"]
    if final_url != url:
        return final_url
    # The Markdown endpoint can echo the input URL. Check the HTTP chain directly.
    with session.get(url, timeout=timeout, allow_redirects=True, stream=True) as response:
        return response.url


class RequestPacer:
    """Space request starts for callers sharing this pacer."""

    def __init__(self, requests_per_second, *, per_worker=False):
        self.interval = 1 / requests_per_second
        self.schedule = local() if per_worker else self
        self.resume_at = 0.0
        self.lock = Lock()

    def wait(self):
        while True:
            with self.lock:
                now = monotonic()
                delay = max(self.resume_at, getattr(self.schedule, "next_start", 0.0)) - now
                if delay <= 0:
                    self.schedule.next_start = now + self.interval
                    return
            sleep(min(delay, 60))

    def defer(self, retry_after):
        if not retry_after:
            return
        try:
            if retry_after.isascii() and retry_after.isdecimal():
                delay = int(retry_after)
            else:
                date = parsedate_to_datetime(retry_after)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                delay = date.timestamp() - time()
            deadline = monotonic() + delay
        except (ValueError, OverflowError, OSError):
            return
        if delay <= 0 or not math.isfinite(deadline):
            return
        with self.lock:
            self.resume_at = max(self.resume_at, deadline)


def fetch_output(api_key, url, request_options, cache, ttl, *, markdown=False, pacer=None):
    validate_source(url)
    if cache is not None:
        mode = "markdown" if markdown else "url"
        digest = sha256(url.encode("utf-8")).hexdigest()
        key = f"scrapingant:v1:{mode}:{digest}"
        cached = cache.get(key)
        if cached is not None:
            return cached
    if pacer is not None:
        pacer.wait()
    if markdown:
        output = fetch_page(requests, api_key, url, **request_options).get("markdown")
        if not isinstance(output, str):
            raise ValueError("ScrapingAnt response is missing the page Markdown")
    else:
        output = resolve_url(requests, api_key, url, **request_options)
    if cache is not None:
        cache.set(key, output, ex=ttl)
    return output


def resolve_row(api_key, pacer, item, request_options, cache, ttl):
    _, row = item
    try:
        url = row["requested_url"]
        final_url = fetch_output(api_key, url, request_options, cache, ttl, pacer=pacer)
        return row["id"], url, final_url
    except ScrapingAntHTTPError as exc:
        pacer.defer(exc.retry_after)
        raise
    except requests.RequestException:
        raise ValueError("URL resolution request failed") from None


def resolved_rows(executor, indexed_rows, workers, api_key, pacer, request_options, cache, ttl):
    def submit(item):
        return item[0], executor.submit(resolve_row, api_key, pacer, item, request_options, cache, ttl)

    pending = deque(map(submit, islice(indexed_rows, 2 * workers)))
    while pending:
        line_number, result = pending.popleft()
        try:
            row = result.result()
        except ValueError as exc:
            print(f"Row {line_number} skipped: {exc}", file=sys.stderr, flush=True)
        else:
            yield row
        next_item = next(indexed_rows, None)
        if next_item is not None:
            pending.append(submit(next_item))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, help="CSV with id and requested_url columns")
    parser.add_argument("--id", type=parse_id, help="ID for a single source URL")
    parser.add_argument("--url", help="Single source URL to resolve")
    parser.add_argument("--url-template", help="URL containing {id} for each ID in the range")
    parser.add_argument("--markdown", action="store_true", help="Print page content for a standalone --url")
    parser.add_argument("--upload", action=argparse.BooleanOptionalAction,
                        help="Save matching lead URLs to Google Sheets by default for lead inputs")
    parser.add_argument("--start", type=parse_id, help="First source ID, inclusive")
    parser.add_argument("--end", type=parse_id, help="Last source ID, inclusive")
    args = parser.parse_args()
    if args.url_template is not None:
        if args.source is not None or args.url is not None or args.id is not None:
            parser.error("Use --url-template with --start and --end only.")
        if args.start is None or args.end is None or "{id}" not in args.url_template:
            parser.error("Provide --start, --end, and a --url-template containing {id}.")
    elif args.source is None:
        if args.url is None:
            parser.error("Provide a source CSV or --url.")
        if args.start is not None or args.end is not None:
            parser.error("Use --start and --end with a source CSV or --url-template.")
    elif args.id is not None or args.url is not None:
        parser.error("Use --id and --url only without a source CSV.")
    if args.url and args.id is None and not args.markdown and args.upload is not False:
        short_link = re.fullmatch(r"https://(?:www\.)?homeyou\.com/r/([0-9a-z]{5})", args.url)
        if short_link:
            args.id = short_link[1]
    standalone = args.url is not None and args.id is None
    if args.markdown and not standalone:
        parser.error("--markdown requires --url without a source CSV or --id.")
    if args.upload and standalone:
        parser.error("--upload requires --id with --url, a source CSV, or a URL template.")
    upload = not standalone and args.upload is not False
    start = args.start or "00000"
    end = args.end or "zzzzz"
    if start > end:
        parser.error("--start must come before or equal --end")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    api_key = os.environ.get("SCRAPINGANT_API_KEY")
    if not api_key:
        parser.error("Set SCRAPINGANT_API_KEY in .env.")
    try:
        timeout = int(os.getenv("SCRAPINGANT_TIMEOUT", "60"))
        if not 5 <= timeout <= 60:
            raise ValueError
    except ValueError:
        parser.error("Set SCRAPINGANT_TIMEOUT to an integer from 5 to 60 seconds.")
    endpoint = os.getenv("SCRAPINGANT_ENDPOINT", ENDPOINT)
    browser = os.getenv("SCRAPINGANT_BROWSER", "false").lower()
    proxy_type = os.getenv("SCRAPINGANT_PROXY_TYPE", "datacenter").lower()
    retry_times = os.getenv("SCRAPINGANT_RETRY_TIMES", "0")
    if endpoint != ENDPOINT:
        parser.error(f"Set SCRAPINGANT_ENDPOINT to {ENDPOINT} for final URL output.")
    if browser != "false" or proxy_type != "datacenter":
        parser.error("One-credit mode requires SCRAPINGANT_BROWSER=false and "
                     "SCRAPINGANT_PROXY_TYPE=datacenter.")
    if retry_times != "0":
        parser.error("Set SCRAPINGANT_RETRY_TIMES=0 to keep one attempt per input row.")
    request_options = dict(timeout=timeout, endpoint=endpoint, browser=browser,
                           proxy_type=proxy_type)
    cache = None
    ttl = 0
    redis_url = os.getenv("SCRAPINGANT_REDIS_URL")
    if redis_url:
        try:
            ttl = int(os.getenv("SCRAPINGANT_CACHE_TTL_SECONDS", "86400"))
            if ttl < 0:
                raise ValueError
        except ValueError:
            parser.error("Set SCRAPINGANT_CACHE_TTL_SECONDS to a nonnegative integer.")
        if ttl:
            try:
                cache = Redis.from_url(redis_url, decode_responses=True,
                                       socket_connect_timeout=3, socket_timeout=3)
                cache.ping()
            except ValueError:
                parser.error("Set SCRAPINGANT_REDIS_URL to a valid Redis connection URL.")
            except RedisError:
                parser.exit(1, "Could not connect to the ScrapingAnt Redis cache.\n")
    if standalone:
        try:
            print(fetch_output(api_key, args.url, request_options, cache, ttl,
                               markdown=args.markdown))
        except RedisError:
            parser.exit(1, "ScrapingAnt Redis cache operation failed.\n")
        except requests.RequestException:
            parser.exit(1, "URL resolution request failed\n")
        except ValueError as exc:
            parser.exit(1, f"{exc}\n")
        return
    try:
        workers = int(os.getenv("SCRAPINGANT_WORKERS", "1"))
        if workers < 1:
            raise ValueError
    except ValueError:
        parser.error("Set SCRAPINGANT_WORKERS to a positive integer.")
    worker_rate = os.getenv("SCRAPINGANT_REQUESTS_PER_MINUTE_PER_WORKER")
    rate_setting = ("SCRAPINGANT_REQUESTS_PER_MINUTE_PER_WORKER" if worker_rate
                    else "SCRAPINGANT_REQUESTS_PER_SECOND")
    try:
        rate = float(worker_rate) / 60 if worker_rate else float(os.getenv(rate_setting, "1"))
        if not math.isfinite(rate) or rate <= 0 or not math.isfinite(1 / rate):
            raise ValueError
    except ValueError:
        parser.error(f"Set {rate_setting} to a positive finite rate.")
    pacer = RequestPacer(rate, per_worker=bool(worker_rate))
    try:
        source_context = (
            args.source.open(encoding="utf-8-sig", newline="") if args.source else nullcontext()
        )
        with source_context as source, ThreadPoolExecutor(max_workers=workers) as executor:
            if args.url_template is not None:
                indexed_rows = enumerate(template_rows(args.url_template, start, end), 1)
            elif source is None:
                indexed_rows = iter(((1, {"id": args.id, "requested_url": args.url}),))
            else:
                reader = csv.DictReader(source)
                if not set(FIELDS[:2]).issubset(reader.fieldnames or ()):
                    raise ValueError("The input CSV must have id and requested_url columns")
                indexed_rows = ((reader.line_num, row) for row in reader)
            if source is not None and (args.start is not None or args.end is not None):
                indexed_rows = (
                    (line_number, row) for line_number, row in indexed_rows
                    if id_in_range(row["id"], start, end)
                )
            rows = resolved_rows(executor, indexed_rows, workers, api_key, pacer,
                                 request_options, cache, ttl)
            if upload:
                from gspread.exceptions import GSpreadException
                from .upload import open_sheet, upload_rows

                spreadsheet_id = os.getenv("GOOGLE_SHEET_ID")
                credentials = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
                tab = os.getenv("GOOGLE_SHEET_TAB") or "Leads"
                if not spreadsheet_id or not credentials:
                    parser.error("Set GOOGLE_SHEET_ID and GOOGLE_APPLICATION_CREDENTIALS in .env.")
                try:
                    sheet = open_sheet(spreadsheet_id, credentials, tab)
                    def matching_leads():
                        for row in rows:
                            if row[1] != row[2]:
                                print(f"{row[0]}: {row[1]} -> {row[2]}", file=sys.stderr, flush=True)
                            if LEAD_URL.fullmatch(row[2]):
                                yield row

                    matches = matching_leads()
                    count = upload_rows(sheet, matches, batch_size=1)
                except GSpreadException as exc:
                    parser.exit(1, f"Google Sheets upload failed: {exc}\n")
                print(f"Added {count} rows to the {tab} tab.")
            else:
                writer = csv.writer(sys.stdout)
                writer.writerow(FIELDS)
                sys.stdout.flush()
                for row in rows:
                    writer.writerow(row)
                    sys.stdout.flush()
    except RedisError:
        parser.exit(1, "ScrapingAnt Redis cache operation failed.\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
