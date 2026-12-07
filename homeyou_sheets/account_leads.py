"""Save Homeyou CSV exports directly to their account tabs."""

import csv
import io
import os

import gspread
from gspread.exceptions import WorksheetNotFound
from gspread.utils import rowcol_to_a1


EXCLUDED_COLUMNS = {"Timeframe", "Own Home", "Type", "Price", "Paid"}


class LeadSheetError(Exception):
    pass


def format_account_sheet(sheet):
    header = {"sheetId": sheet.id, "startRowIndex": 0, "endRowIndex": 1}
    light_blue = {"red": 159 / 255, "green": 197 / 255, "blue": 232 / 255}
    sheet.spreadsheet.batch_update({"requests": [
        {"updateSheetProperties": {
            "properties": {"sheetId": sheet.id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount",
        }},
        {"repeatCell": {
            "range": header,
            "cell": {"userEnteredFormat": {
                "textFormat": {"fontSize": 10},
                "backgroundColorStyle": {"rgbColor": light_blue},
            }},
            "fields": "userEnteredFormat(textFormat.fontSize,backgroundColorStyle)",
        }},
        {"repeatCell": {
            "range": {"sheetId": sheet.id, "startRowIndex": 1},
            "cell": {"userEnteredFormat": {"textFormat": {"fontSize": 8}}},
            "fields": "userEnteredFormat.textFormat.fontSize",
        }},
        {"updateDimensionProperties": {
            "range": {"sheetId": sheet.id, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
            "properties": {"pixelSize": 32},
            "fields": "pixelSize",
        }},
    ]})


def save_account_leads(tab, export):
    spreadsheet_id = os.getenv("GOOGLE_SHEET_ID")
    credentials = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if not spreadsheet_id or not credentials:
        raise LeadSheetError("Set GOOGLE_SHEET_ID and GOOGLE_APPLICATION_CREDENTIALS in .env.")

    try:
        reader = csv.reader(io.StringIO(export.decode("utf-8-sig"), newline=""), strict=True)
        export_headers = next(reader, [])
        if export_headers.count("Lead ID") != 1:
            raise LeadSheetError("The Homeyou CSV is missing a valid Lead ID column.")
        export_lead_column = export_headers.index("Lead ID")
        kept_columns = [index for index, name in enumerate(export_headers) if name not in EXCLUDED_COLUMNS]
        headers = [export_headers[index] for index in kept_columns]
        lead_column = headers.index("Lead ID")
        leads = {}
        for row in reader:
            if not any(row):
                continue
            if len(row) != len(export_headers) or not row[export_lead_column].strip():
                raise LeadSheetError("The Homeyou CSV contains an invalid lead record.")
            leads.setdefault(row[export_lead_column].strip(), [row[index] for index in kept_columns])
    except (UnicodeDecodeError, csv.Error):
        raise LeadSheetError("Homeyou returned an unreadable CSV export.") from None

    client = gspread.service_account(
        filename=credentials,
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
    )
    spreadsheet = client.open_by_key(spreadsheet_id)
    try:
        sheet = spreadsheet.worksheet(tab)
    except WorksheetNotFound:
        sheet = spreadsheet.add_worksheet(title=tab, rows=1000, cols=len(headers))

    existing_headers = sheet.row_values(1)
    if not existing_headers and not any(
        any(row) for row in sheet.get_all_values(value_render_option="FORMULA")
    ):
        if sheet.col_count < len(headers):
            sheet.resize(cols=len(headers))
        sheet.update([headers], range_name="A1", value_input_option="RAW")
    elif existing_headers != headers:
        raise LeadSheetError(f'The "{tab}" tab has different columns. Use an empty tab or matching Homeyou CSV headers.')

    existing_ids = {value.strip() for value in sheet.col_values(lead_column + 1)[1:]}
    new_rows = [row for lead_id, row in leads.items() if lead_id not in existing_ids]
    table_range = f"A:{rowcol_to_a1(1, len(headers)).rstrip('1')}"
    for offset in range(0, len(new_rows), 500):
        sheet.append_rows(new_rows[offset:offset + 500], value_input_option="RAW", table_range=table_range)
    format_account_sheet(sheet)

    return {
        "tab": tab,
        "added": len(new_rows),
        "existing": len(leads) - len(new_rows),
        "url": f"{spreadsheet.url}#gid={sheet.id}",
    }
