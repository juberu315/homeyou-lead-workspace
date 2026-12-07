"""Append matching rows from a CSV to Google Sheets."""

import argparse
import csv
import os
import sys
from datetime import datetime
from pathlib import Path

import gspread
from dotenv import load_dotenv

from .lead_rows import FIELDS, id_in_range, matching_rows, parse_id, read_matches


def select_range(rows, start, end):
    for row in rows:
        lead_id = row[0]
        if id_in_range(lead_id, start, end):
            yield row


def save_batch(sheet, batch, existing_rows, output, writer, table_range):
    new_rows = [list(row) for row in batch if row not in existing_rows]
    if new_rows:
        sheet.append_rows(new_rows, value_input_option="RAW", table_range=table_range)
    writer.writerows(batch)
    output.flush()
    return len(new_rows)


def append_matches(sheet, rows, output, batch_size=500, final_url_only=False, fields=FIELDS,
                   *, write_header=True):
    fields = ("final_url",) if final_url_only else fields
    table_range = f"A:{gspread.utils.rowcol_to_a1(1, len(fields)).rstrip('1')}"
    existing = sheet.get(table_range)
    if not any(any(row) for row in existing):
        existing = []
    if existing and tuple(existing[0]) != fields:
        raise ValueError(f"Use an empty tab or a tab with these headers: {', '.join(fields)}.")
    existing_rows = {tuple(row) + ("",) * (len(fields) - len(row)) for row in existing[1:]}
    if not existing:
        sheet.update([list(fields)], range_name="A1", value_input_option="RAW")
    writer = csv.writer(output)
    if write_header:
        writer.writerow(fields)
        output.flush()
    seen = set()
    batch = []
    count = 0
    for row in rows:
        if final_url_only:
            row = (row[2],)
        if row not in seen:
            batch.append(row)
            seen.add(row)
            if len(batch) == batch_size:
                count += save_batch(sheet, batch, existing_rows, output, writer, table_range)
                batch = []
    if batch:
        count += save_batch(sheet, batch, existing_rows, output, writer, table_range)
    return count


def upload_rows(sheet, rows, output_dir=Path("exports"), batch_size=500, final_url_only=False,
                progress=sys.stdout):
    run_dir = output_dir / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run_dir.mkdir(parents=True)
    csv_path = run_dir / "results.csv"
    print(f"Saving CSV to {csv_path.resolve()}", file=progress, flush=True)
    with csv_path.open("x", encoding="utf-8", newline="") as output:
        return append_matches(sheet, rows, output, batch_size=batch_size,
                              final_url_only=final_url_only)


def open_spreadsheet(spreadsheet_id, credentials):
    client = gspread.service_account(
        filename=credentials,
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
    )
    return client.open_by_key(spreadsheet_id)


def open_sheet(spreadsheet_id, credentials, tab):
    return open_spreadsheet(spreadsheet_id, credentials).worksheet(tab)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", default="results.csv", help="CSV path (default: results.csv), or - for live input")
    parser.add_argument("--start", type=parse_id, help="First ID to upload, inclusive")
    parser.add_argument("--end", type=parse_id, help="Last ID to upload, inclusive")
    parser.add_argument("--spreadsheet-id", help="Override GOOGLE_SHEET_ID")
    parser.add_argument("--tab", help="Override GOOGLE_SHEET_TAB")
    parser.add_argument("--final-url-only", action="store_true",
                        help="Save only the final_url column to the sheet and CSV")
    parser.add_argument("--output-dir", type=Path, default=Path("exports"),
                        help="Parent folder for timestamped CSV exports (default: exports)")
    args = parser.parse_args()
    start = args.start or "00000"
    end = args.end or "zzzzz"
    if start > end:
        parser.error("--start must come before or equal --end")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    spreadsheet_id = args.spreadsheet_id or os.environ.get("GOOGLE_SHEET_ID")
    tab = args.tab or os.environ.get("GOOGLE_SHEET_TAB") or "Leads"
    credentials = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not spreadsheet_id:
        parser.error("Set GOOGLE_SHEET_ID in .env or pass --spreadsheet-id.")
    if not credentials:
        parser.error("Set GOOGLE_APPLICATION_CREDENTIALS in .env to the service account JSON path.")
    try:
        live = args.source == "-"
        rows = read_matches(sys.stdin) if live else list(matching_rows(Path(args.source)))
        if args.start is not None or args.end is not None:
            rows = select_range(rows, start, end)
        sheet = open_sheet(spreadsheet_id, credentials, tab)
        count = upload_rows(sheet, rows, args.output_dir, batch_size=1 if live else 500,
                            final_url_only=args.final_url_only)
    except (OSError, ValueError, gspread.exceptions.GSpreadException) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Added {count} rows to the {tab} tab.")


if __name__ == "__main__":
    main()
