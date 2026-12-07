# Upload Homeyou lead URLs to Google Sheets

The uploader reads a CSV with `id`, `requested_url`, and `final_url` columns.
It uploads rows whose final URL is exactly
`https://pro.homeyou.com/leads/view/` followed by digits.

The uploader writes directly to an existing online spreadsheet. Enable the
Google Sheets API in your Google Cloud project and create a service account
with a JSON key. Share the spreadsheet with the JSON file's `client_email`
as an Editor, and create an empty tab called `Leads`.

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` in the project root and set `GOOGLE_SHEET_ID` to the part
between `/d/` and `/edit` in the Sheets URL. Set
`GOOGLE_APPLICATION_CREDENTIALS` to the absolute path to your service-account
JSON file, preferably stored outside the project. Set `GOOGLE_SHEET_TAB` if
your tab has a different name. Existing environment variables take precedence
over `.env`, and `--spreadsheet-id` and `--tab` override both.

```powershell
python -m homeyou_sheets.upload results.csv
```

To upload matching rows from an inclusive range of five-character IDs in
`results.csv`, run:

```powershell
python -m homeyou_sheets.upload --start 00000 --end 0000z
```

Pass a CSV path to use a different input file. IDs sort in the order
`0–9` followed by `a–z`.

To write to the online sheet as rows arrive, pipe a CSV stream to the
uploader. The source must emit the column headers first and flush rows as
they become available. Replace `your_source.py` with your CSV-producing program.

```powershell
python -u your_source.py | python -m homeyou_sheets.upload -
```

Live mode sends one write per new matching row. Use file mode for large imports.

### ScrapingAnt input

Set `SCRAPINGANT_API_KEY` in `.env`. Fetch a website through ScrapingAnt and
print its final URL, or add `--markdown` to print the fetched page content.

```powershell
python -m homeyou_sheets.scrapingant --url "https://example.org/"
python -m homeyou_sheets.scrapingant --url "https://example.org/" --markdown
```

#### Docker and Redis

With Docker Compose running and `SCRAPINGANT_API_KEY` set in `.env`, run
the same CLI in a container:

```powershell
docker compose build scrapingant
docker compose run --rm scrapingant --url "https://example.org/"
docker compose run --rm scrapingant exports/source_urls.csv --no-upload
```

Put input CSVs in the host's `exports` folder. Compose mounts that folder
for both input and generated reports. For Google Sheets uploads, set
`GOOGLE_SHEET_ID` in `.env` and mount your service account JSON read-only:

```powershell
docker compose run --rm -v "C:/path/to/service-account.json:/run/secrets/google.json:ro" -e GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/google.json scrapingant exports/source_urls.csv
```

Compose starts Redis automatically and keeps cached results in a named volume.
Redis caches successful URL resolutions and Markdown separately for 24 hours
by default. Cache hits reuse the saved output and skip the ScrapingAnt request.
Set `SCRAPINGANT_CACHE_TTL_SECONDS` in `.env` to change the lifetime for new
entries or set it to `0` to bypass caching. For a local Python run, set
`SCRAPINGANT_REDIS_URL` to enable caching against an existing Redis server.
A Redis connection or operation failure stops the command when caching is
enabled. Run `docker compose down` to stop the services and retain the cache.

#### Lead inputs

Homeyou short links, explicit ID and URL pairs, CSV input, and URL templates
automatically save matching lead URLs to the configured Google Sheets tab and a
timestamped CSV. Use `--no-upload` for standard output only.

```powershell
python -m homeyou_sheets.scrapingant --url "https://homeyou.com/r/104jf"
```

Supply a CSV with `id` and `requested_url` for a batch of URLs you are
authorized to check.

```powershell
python -m homeyou_sheets.scrapingant source_urls.csv
```

Use `--start` and `--end` on the ScrapingAnt command to select an inclusive
range from the supplied CSV before making requests:

```powershell
python -m homeyou_sheets.scrapingant source_urls.csv --start 00000 --end 0000z
```

If the URLs follow a pattern, use `{id}` in a URL template. Both range
boundaries are inclusive, and matching results include `id`,
`requested_url`, and `final_url`.

```powershell
python -m homeyou_sheets.scrapingant --url-template 'https://example.org/page/{id}' --start 00008 --end 0000b
```

Set `SCRAPINGANT_REQUESTS_PER_MINUTE_PER_WORKER=160` to space ScrapingAnt
request starts at least 375 ms apart on each batch worker. With eight workers,
the combined ceiling is 1,280 starts per minute for a single CLI run.
Actual throughput depends on response times and your account limits.
Redis cache hits skip request pacing because they reuse a saved result.
Set `SCRAPINGANT_WORKERS` to the maximum concurrent requests (default `1`).
If the per-worker setting is blank or absent, the shared
`SCRAPINGANT_REQUESTS_PER_SECOND` setting applies across all workers
(default `1`, fractions allowed). The runner uses datacenter proxies with
browser rendering disabled for one-credit requests and checks the reported charge.
Set `SCRAPINGANT_TIMEOUT` to the provider timeout in seconds (5–60, default
`60`). The endpoint, browser, proxy, and retry settings are listed in
`.env.example`. Startup validates that the endpoint is `/v2/markdown` for
the final URL field, browser rendering is off, the proxy is datacenter, and
the retry count is zero. Rate, worker count, and timeout can be adjusted.
Batch runs log and skip failed rows and continue with the remaining inputs.
This covers HTTP errors, request failures, invalid responses, and missing or
unexpected credit charges. Skipped rows are omitted from the CSV.
The runner keeps at most twice the worker count in submitted, unsaved work
and writes rows in input order. A ScrapingAnt error with a valid `Retry-After`
pauses new ScrapingAnt requests across that run. The failed row is skipped
under the one-attempt policy.

If ScrapingAnt returns the original URL, the resolver checks the redirect chain
with a direct HTTP request using no browser or ScrapingAnt API key. Upload runs
log changed destinations to standard error. The uploader applies the final-URL
filter before writing to Sheets and CSV. Add `--no-upload` to emit the raw CSV
to standard output for a pipeline.

#### Throughput benchmark

The benchmark runs the URL-template CLI with `--no-upload` in a network-disabled
container. One completion means a synthetic page response was fetched, parsed
and validated by the CLI, then written and flushed to a CSV file. The fixture
returns in 60–140 ms for most requests and 650 ms for every 40th request. Each
run measures p95 from executor submission through CSV flush. Queue depth
counts work waiting for a worker.

```powershell
docker build -t scrapingant-bench .
docker run --rm --network none --mount "type=bind,source=$($PWD.Path)/benchmarks,target=/benchmarks,readonly" --entrypoint python -e PYTHONPATH=/app scrapingant-bench /benchmarks/scrapingant.py --workers 28 --rows 4800
```

The tested settings were `SCRAPINGANT_WORKERS=28` and
`SCRAPINGANT_REQUESTS_PER_MINUTE_PER_WORKER=160`. This is a ceiling of about
74.7 starts per second for one batch process. Use that worker count for live
runs only if your ScrapingAnt account and target-site limits allow it.
For a CSV run, use `--no-upload` and redirect standard output to a file.
Google Sheets live upload writes matching leads individually and has a
separate quota. The file-based uploader batches rows and can be run after
the scrape.

Every upload also creates `exports/<timestamp>/results.csv`. Use
`--output-dir` to choose a different parent folder. The CSV is updated after
each successful batch, or after each row in live mode. It contains the unique
matching rows from the current input confirmed in the sheet, including rows
already present. If a run is interrupted, rerun the same input to generate a
complete CSV and append any missing rows.

To save only the destination URL in both outputs, create a separate empty
tab, then run:

```powershell
python -m homeyou_sheets.upload results.csv --final-url-only --tab FinalURLs
```

This mode deduplicates by final URL and also works with live CSV input.

The uploader writes the three columns as text, preserves leading zeros, and
skips identical rows already in the tab. Run uploads to the same tab one at a time.

### First lead from Last Week

```powershell
python -m homeyou_sheets.last_week --short-link "https://homeyou.com/r/102tq"
```

Chrome opens the short link and reopens its destination if it is a Homeyou
lead detail URL. The same window then opens the Last Week listing.
The first column, **Short Link ID**, shows the code as a clickable link in Google
Sheets and as plain text in the CSV.

To process every Homeyou short URL in the `requested_url` column, select the
source tab in the spreadsheet configured in `.env`:

```powershell
python -m homeyou_sheets.last_week --input-tab "Accounts-1"
```

The command follows each short link in a fresh Chrome session and checks
Last Week. It saves each result to **Last Week Leads** and one CSV as it finishes.
When Last Week has no leads, Chrome opens the main Leads page and saves its
newest lead and company name with **Last Week Leads** set to `0`. If both pages
are empty, the account details are still saved. Rerunning the command fills in
earlier blank zero-count results for the same short link.
Blank cells are skipped, and invalid or unresolved links are reported by sheet
row. Add `--input-row 2` to process just row 2.

You can also start with a CSV of already resolved URLs.

```powershell
python -m homeyou_sheets.last_week screenshots/20261129-084726/results.csv
```

The command opens each distinct matching final URL in Chrome, then opens the
Last Week listing in the same browser session. Sign in in that Chrome window
if Homeyou prompts you. The command saves one row with the first lead's number,
date, city, state, services, company name, and page count. **Page** is the total
shown by the paginator and can be blank when the paginator is truncated.
**Last Week Leads** is the number of lead rows on the first page of Last Week.
**Account Status** is color-coded in Sheets. **Activity Detail** shows the
Last Week count and the age of the latest lead as of the run date. Both appear
in the CSV. **Active** means Last Week has leads. For the other rows, **Recent
Lead** means the latest lead was up to seven days ago, **Quiet** means 8–30 days
ago, and **Dormant** means 31 or more days ago. Missing or invalid dates show
**Date Unavailable**.

The command creates the **Last Week Leads** tab in `GOOGLE_SHEET_ID` if
needed. Use `--tab` to choose another tab. It also saves a local CSV under
`exports/`. To upload an existing snapshot, pass `--html` with the path to the
saved Last Week page in place of the CSV path.

### CSV option

Run this against the same input CSV.

```powershell
python -m homeyou_sheets.export results.csv --output leads.csv
```

The export contains only `id`, `requested_url`, and `final_url`. It includes
rows whose final URL is exactly `https://pro.homeyou.com/leads/view/`
followed by digits. Choose a new output filename for each export.

In Google Sheets, use **File → Import** and upload `leads.csv`. Turn off
**Convert text to numbers, dates, and formulas** so IDs such as `00010`
keep their leading zeros.
# Homeyou lead export dashboard

Install the project's dependencies with `python -m pip install -r requirements.txt`.
Start the dashboard from the project directory.

```powershell
python -m homeyou_sheets.dashboard
```

Open [the local dashboard](http://127.0.0.1:8765), paste your account short
link and choose the date range. Select **Save to Google Sheets** to save the
export directly to the configured spreadsheet. The dashboard uses the short
link ID as the tab name, creates the tab if needed, and skips Lead IDs already
saved there. It uses `GOOGLE_SHEET_ID` and `GOOGLE_APPLICATION_CREDENTIALS`
from `.env`. Select **Download CSV** to get the file in your browser. The
dashboard starts with today and the previous two days selected.

To reuse a cookie saved in `.env`, set `HOMEYOU_SESSION_SHORT_LINK` to the link
that issued `HOMEYOU_SESSION_COOKIE`. The dashboard obtains missing or expired
cookies through the short link and keeps successful sessions in memory for
the current dashboard run.

To start daily saves, enter your short link, choose a time between
3:00 and 5:00 a.m. Pacific, then select **Start daily saves**. The first run
is today if that time is still ahead, or tomorrow if it has passed. Each run
saves leads from the previous Pacific calendar day. The dashboard shows
the next run and the last result. Select **Stop** to prevent future runs.
A save already in progress can finish.

On Windows, run `.\register-scheduler.ps1` once from PowerShell after
installing the project requirements. Windows Task Scheduler checks for due
jobs each minute while your Windows user is signed in, even with the
dashboard closed. If the computer is unavailable at the scheduled time,
the next worker run picks up the overdue job.

