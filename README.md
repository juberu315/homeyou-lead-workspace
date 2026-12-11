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

## Monitor and control several VPS workers

Choose a central host for the dashboard and the status receiver. The
dashboard shows each VPS check-in, its account save status, the next Pacific
run, and the last result. A worker goes offline after three minutes without
a report. The monitor receives status and display names. Lead records,
Homeyou credentials, and Google credentials stay on each VPS.

1. Generate a different token for each VPS with
   `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
   Set the central host's `HOMEYOU_MONITOR_WORKERS` to a JSON object such as
   `'{"west-vps":"<west-token>","east-vps":"<east-token>"}'`. Replace each
   placeholder with its generated token.
2. On the central host, run `python -m homeyou_sheets.monitor` and
   `python -m homeyou_sheets.dashboard --central` as separate processes. This
   dashboard shows the VPS monitor and worker controls. The receiver
   listens on loopback port 8766. Point an HTTPS reverse proxy at
   `http://127.0.0.1:8766/api/heartbeat` and expose only that path, or tunnel
   port 8766 over SSH. Keep the dashboard on loopback and access it via SSH
   port forwarding if the central host is remote.
3. On each VPS, set `HOMEYOU_MONITOR_URL` to the full HTTPS heartbeat URL,
   `HOMEYOU_MONITOR_WORKER` to the VPS ID, and `HOMEYOU_MONITOR_TOKEN` to its
   matching token. Set `HOMEYOU_MONITOR_CONTROL=true` on workers that should
   accept central commands. For an SSH tunnel, the worker may use
   `http://127.0.0.1:8766/api/heartbeat`. Optionally set
   `HOMEYOU_MONITOR_ACCOUNTS='{"<short-link-id>":"West account"}'` to choose
   the account's display name and make it available for commands before
   its first schedule. The worker also discovers accounts from its local
   schedules and `HOMEYOU_SESSION_SHORT_LINK`.
4. Run each VPS worker every minute. On a Windows worker, run
   `.\register-scheduler.ps1` from the project directory once. The task runs
   `--run-schedules` without starting a dashboard. For a Linux VPS with cron
   and `flock`, adapt this entry to the
   project and virtual environment paths.

   ```cron
   * * * * * cd /opt/homeyou && flock -n .homeyou-worker.lock .venv/bin/python -m homeyou_sheets.dashboard --run-schedules
   ```

With control enabled, use the icons in the central **VPS monitor** to save
a chosen date range now, start previous-day daily saves at a chosen Pacific
time, or stop all daily saves for that account on the selected VPS. The
worker collects commands on its next check-in. The dashboard shows their
status and result. Workers without control enabled show **View only**.

To display and filter by station in central Overview, set
`HOMEYOU_MONITOR_STATIONS='{"west-vps":"US West","east-vps":"US East"}'` in
the central `.env` and restart the dashboard. Use the same worker IDs as in
`HOMEYOU_MONITOR_WORKERS`.

An undelivered command expires after 15 minutes. A delivered command
without a result after 15 minutes is shown as **Unconfirmed**. Check the
account's state and Google Sheet before submitting it again. The receiver
never automatically dispatches a delivered command a second time.

## WhatsApp alerts

The central receiver can send WhatsApp alerts when a worker misses check-ins
for three minutes, comes back online, or reports a failed scheduled save.
It also reports when scheduled saves recover and when a central command fails,
expires, or remains unconfirmed. Alerts are queued locally and retried if
the provider cannot accept them. Each incident is reported once during normal
operation.

### Post to a WhatsApp group with UltraMsg

Link the WhatsApp account that belongs to the target group to your UltraMsg
instance. Find the group by name in UltraMsg's group list and copy its ID
ending in `@g.us`. [UltraMsg group setup guide](https://blog.ultramsg.com/send-message-to-whatsapp-group-by-whatsapp-api/)

Set these values on the **central VPS** and restart
`python -m homeyou_sheets.monitor`.

```dotenv
HOMEYOU_WHATSAPP_ALERTS=true
HOMEYOU_WHATSAPP_PROVIDER=ultramsg
HOMEYOU_ULTRAMSG_INSTANCE_ID=instance12345
HOMEYOU_ULTRAMSG_TOKEN=YOUR_ULTRAMSG_TOKEN
HOMEYOU_WHATSAPP_GROUP_ID=YOUR_GROUP_ID_ENDING_IN_@g.us
```

To show VPS IPs on the **Account** line of alerts, add the following to the
central `.env`. Use the same worker IDs as in `HOMEYOU_MONITOR_WORKERS`
and replace the example addresses with your VPS IPs.

```dotenv
HOMEYOU_WHATSAPP_VPS_IPS='{"west-vps":"203.0.113.10","east-vps":"203.0.113.11"}'
```

### Post to a WhatsApp group with Meta

Use an Official Business Account with Meta's Groups API. Create the alert
group through the API and invite the recipients. Copy its API group ID.
Groups created in the WhatsApp app and invite URLs cannot be used here.
[Meta Groups API setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/groups/get-started)

Set these values in `.env` on the **central VPS**, then restart
`python -m homeyou_sheets.monitor`.

```dotenv
HOMEYOU_WHATSAPP_ALERTS=true
HOMEYOU_WHATSAPP_PROVIDER=meta-group
HOMEYOU_META_PHONE_NUMBER_ID=YOUR_META_BUSINESS_PHONE_NUMBER_ID
HOMEYOU_META_ACCESS_TOKEN=YOUR_META_ACCESS_TOKEN
HOMEYOU_WHATSAPP_GROUP_ID=YOUR_API_GROUP_ID
```

Alerts run while the central receiver is up, including when the dashboard
is closed. An outage of the central VPS or the receiver itself needs
independent uptime monitoring.

If a worker appears **Offline** and no message arrives, run
`python -m homeyou_sheets.monitor --alert-status` on the central VPS. It
reports configuration errors, pending alerts, and whether the provider
accepted the last attempt. Provider acceptance does not confirm delivery
to the group. Check the message status in UltraMsg if it accepted the
alert. A worker marked **Waiting** has never checked in.
