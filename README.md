# Homeyou Lead Export

Use the local dashboard to download Homeyou leads, save them to Google Sheets, or schedule daily saves.

## Setup

From the project directory, install the dependencies and create a local configuration file if you do not have one.

```powershell
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

For Google Sheets saves, enable the Google Sheets API for your service account, share the target spreadsheet with the service account email as an Editor, and enter these settings in `.env`.

- `GOOGLE_SHEET_ID` is the ID in the spreadsheet URL.
- `GOOGLE_APPLICATION_CREDENTIALS` is the path to the service account JSON.

The dashboard can obtain a session using the short link. To reuse an existing cookie, set `HOMEYOU_SESSION_SHORT_LINK` and `HOMEYOU_SESSION_COOKIE` for the same account.

## Dashboard

```powershell
python -m homeyou_sheets.dashboard
```

Open [the local dashboard](http://127.0.0.1:8765), enter your short link, and select a date range. **Download CSV** downloads the Homeyou export. **Save to Google Sheets** saves directly to a tab named after the short link ID, creating the tab when needed and skipping Lead IDs already saved there.

Use **Add account** to name and save shortcuts in your browser. Select an
account to fill its short link and see its schedules, or use the activity
filters to review several accounts.

## Daily saves

On Windows, register the background worker once from PowerShell.

```powershell
.\register-scheduler.ps1
```

Enter your short link in the dashboard, choose a time between 3:00 and 5:00 a.m. Pacific, and select **Start daily saves**. The first run is today if the selected time is still ahead, or tomorrow if it has passed. Each run saves leads from the previous Pacific calendar day.

Windows Task Scheduler checks for due jobs each minute while your Windows user is signed in, even with the dashboard closed. If the computer is unavailable at the scheduled time, the next worker run picks up the overdue job.

Check **Scheduled saves** for worker status, the next run, and the last result. Select **Stop** to prevent future runs. A save already in progress can finish.
