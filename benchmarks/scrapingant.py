"""Measure the ScrapingAnt CLI with synthetic HTTP responses and a real CSV file."""

import argparse
import csv
import json
import os
import resource
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from threading import Lock
from time import monotonic, process_time, sleep
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from requests import Response

from homeyou_sheets import scrapingant


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=480)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if not 1 <= args.rows <= 36**5 or args.workers < 1:
        parser.error("Provide a valid row count and positive worker count.")
    starts = {}
    attempts = {}
    latencies = []
    lock = Lock()
    queued = peak_queue = 0

    def send(session, request, **kwargs):
        url = urlsplit(request.url)
        assert url.geturl().split("?", 1)[0] == scrapingant.ENDPOINT
        requested_url = parse_qs(url.query)["url"][0]
        source_id = urlsplit(requested_url).path.rsplit("/", 1)[-1]
        index = int(source_id, 36)
        with lock:
            attempts[source_id] = attempts.get(source_id, 0) + 1
        sleep(0.65 if index % 40 == 39 else 0.06 + (index % 9) * 0.01)
        response = Response()
        response.status_code = 200
        response.headers["Ant-credits-cost"] = "1"
        response._content = json.dumps({
            "url": f"https://example.invalid/final/{source_id}",
            "markdown": "Test page",
        }).encode()
        return response

    class MeasuredExecutor(ThreadPoolExecutor):
        def submit(self, fn, *params):
            nonlocal queued, peak_queue
            source_id = params[2][1]["id"]
            starts[source_id] = monotonic()
            with lock:
                queued += 1
                peak_queue = max(peak_queue, queued)

            def work():
                nonlocal queued
                with lock:
                    queued -= 1
                return fn(*params)

            return super().submit(work)

    class SavedCsv:
        def __init__(self, output):
            self.output = output
            self.last_write = ""

        def write(self, data):
            self.last_write = data
            return self.output.write(data)

        def flush(self):
            self.output.flush()
            if self.last_write and not self.last_write.startswith("id,"):
                source_id = self.last_write.split(",", 1)[0]
                latencies.append(monotonic() - starts.pop(source_id))
            self.last_write = ""

    digits = scrapingant.ID_CHARACTERS
    remaining = args.rows - 1
    end = ""
    for _ in range(5):
        remaining, digit = divmod(remaining, 36)
        end = digits[digit] + end
    cli = ["scrapingant", "--url-template", "https://example.invalid/r/{id}",
           "--start", "00000", "--end", end, "--no-upload"]
    env = {"SCRAPINGANT_API_KEY": "benchmark", "SCRAPINGANT_WORKERS": str(args.workers),
           "SCRAPINGANT_REQUESTS_PER_MINUTE_PER_WORKER": "160"}

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "results.csv"
        with (path.open("w", newline="", encoding="utf-8") as output,
              redirect_stdout(SavedCsv(output)), patch.object(sys, "argv", cli),
              patch.object(scrapingant, "load_dotenv"), patch.dict(os.environ, env, clear=True),
              patch.object(scrapingant, "ThreadPoolExecutor", MeasuredExecutor),
              patch("requests.Session.send", send)):
            wall_start, cpu_start = monotonic(), process_time()
            scrapingant.main()
            elapsed, cpu_seconds = monotonic() - wall_start, process_time() - cpu_start
        with path.open(newline="", encoding="utf-8") as output:
            saved = 0
            previous = -1
            for row in csv.DictReader(output):
                source_id = row["id"]
                index = int(source_id, 36)
                assert previous < index < args.rows
                assert row["requested_url"] == f"https://example.invalid/r/{source_id}"
                assert row["final_url"] == f"https://example.invalid/final/{source_id}"
                previous = index
                saved += 1
    assert saved == len(latencies)
    print(json.dumps({
        "workers": args.workers, "inputs": args.rows, "saved": saved,
        "seconds": round(elapsed, 2), "saved_per_second": round(saved / elapsed, 2),
        "p95_submit_to_csv_ms": round(sorted(latencies)[(95 * saved - 1) // 100] * 1000, 1)
        if saved else None,
        "error_rate": (args.rows - saved) / args.rows,
        "retry_rate": sum(count - 1 for count in attempts.values()) / args.rows,
        "peak_executor_queue": peak_queue,
        "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "cpu_percent_of_one_core": round(100 * cpu_seconds / elapsed, 1),
    }, indent=2))


if __name__ == "__main__":
    main()
