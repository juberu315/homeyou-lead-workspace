"""Open resolved Homeyou lead URLs and save the first last-week lead to Sheets."""

import argparse
import os
import re
from datetime import date, datetime
from itertools import chain
from pathlib import Path
from urllib.parse import urlsplit

import gspread
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from selenium import webdriver
from selenium.common.exceptions import NoSuchWindowException, TimeoutException, WebDriverException
from selenium.webdriver.support.ui import WebDriverWait

from .lead_rows import LEAD_URL, matching_rows
from .upload import append_matches

LAST_WEEK = "https://pro.homeyou.com/leads/last-week"
ALL_LEADS = "https://pro.homeyou.com/leads"
SHORT_LINK = re.compile(r"https://(?:www\.)?homeyou\.com/r/[0-9a-zA-Z]+")
FIELDS = (
    "lead_number", "date", "city", "state", "services", "current_page", "total_pages",
    "company_name", "company_id", "user_id",
)
SHORT_LINK_FIELD = "Short Link ID"
PREVIOUS_OUTPUT_FIELDS = (
    SHORT_LINK_FIELD, "Lead Number", "Date", "City", "State", "Service",
    "Company", "Page", "Last Week Leads",
)
STATUS_OUTPUT_FIELDS = (*PREVIOUS_OUTPUT_FIELDS, "Account Status")
OUTPUT_FIELDS = (*STATUS_OUTPUT_FIELDS, "Activity Detail")
STATUS_COLORS = {
    "Active": ("#DCFCE7", "#166534"),
    "Recent Lead": ("#E0F2FE", "#075985"),
    "Quiet": ("#FEF3C7", "#92400E"),
    "Dormant": ("#FCE7F3", "#9D174D"),
    "Date Unavailable": ("#F1F5F9", "#475569"),
}
LEGACY_FIELDS = (*FIELDS[:2], "location", *FIELDS[4:])
LEGACY_COUNT_FIELD = "total_leads"
OLD_COUNT_FIELD = "first_page_leads"
LEAD_ROWS = '#tab-all table tbody tr[data-href^="/leads/view/"]'


def split_location(location):
    city, separator, state = location.rpartition(",")
    return (city.strip(), state.strip()) if separator else (location.strip(), "")


def explicit_id(page, name):
    attribute = f"data-{name}-id"
    element = page.select_one(f"[{attribute}]")
    if element and element[attribute].strip():
        return element[attribute].strip()
    field = page.select_one(f'input[name="{name}_id"], meta[name="{name}_id"]')
    return (field.get("value") or field.get("content") or "").strip() if field else ""


def first_lead(html, *, include_empty=False):
    page = BeautifulSoup(html, "html.parser")
    company = page.select_one("#navbar-top .user-name")
    table = page.select_one("#tab-all table")
    if company is None or table is None:
        raise ValueError("Expected the signed-in Homeyou leads page.")
    account = (
        company.get_text(" ", strip=True),
        explicit_id(page, "company"),
        explicit_id(page, "user"),
    )
    rows = page.select(LEAD_ROWS)
    if not rows:
        return ("", "", "", "", "", "", "", *account, "0") if include_empty else None
    cells = rows[0].find_all("td", recursive=False)
    if len(cells) != 5:
        raise ValueError("The first lead does not have the expected five columns.")
    services = cells[4].select("ul.hidden-xs li") or cells[4].select("li")
    service_names = dict.fromkeys(item.get_text(" ", strip=True) for item in services)
    pagination = page.select_one("#tab-all ul.pagination")
    current_page = total_pages = "1"
    if pagination:
        items = pagination.find_all("li", recursive=False)
        labels = [item.get_text(" ", strip=True) for item in items]
        numbers = [int(label) for label in labels if label.isdecimal()]
        active = pagination.select_one("li.active")
        if active:
            current_page = active.get_text(" ", strip=True)
        total_pages = str(max(numbers)) if numbers else ""
        # A trailing ellipsis means the last page may not be listed.
        numbered_positions = [index for index, label in enumerate(labels) if label.isdecimal()]
        if numbered_positions and any("…" in label or "..." in label
                                      for label in labels[numbered_positions[-1] + 1:]):
            total_pages = ""
    return (
        cells[0].get_text(" ", strip=True),
        cells[1].get_text(" ", strip=True),
        *split_location(cells[3].get_text(" ", strip=True)),
        " | ".join(service_names) if services else cells[4].get_text(" ", strip=True),
        current_page,
        total_pages,
        *account,
        str(len(rows)),
    )


def is_login(url):
    target = urlsplit(url)
    return target.hostname == "pro.homeyou.com" and target.path.rstrip("/") == "/login"


def open_signed_in(browser, url):
    browser.get(url)
    if is_login(browser.current_url):
        print("Sign in to Homeyou in the Chrome window. Waiting up to 3 minutes.", flush=True)
        try:
            WebDriverWait(browser, 180).until(
                lambda driver: urlsplit(driver.current_url).hostname == "pro.homeyou.com"
                and not is_login(driver.current_url)
            )
        except TimeoutException:
            raise ValueError("Homeyou sign-in did not complete.") from None
        browser.get(url)
    if is_login(browser.current_url):
        raise ValueError("Homeyou still requires sign-in.")


def open_leads(browser, url):
    open_signed_in(browser, url)
    expected = urlsplit(url)
    target = urlsplit(browser.current_url)
    if target.hostname != expected.hostname or target.path.rstrip("/") != expected.path:
        raise ValueError(f"Homeyou redirected away from {url}.")
    return browser.page_source


def fetch_listing(urls, short_link=None, *, require_resolved_link=False):
    with webdriver.Chrome() as browser:
        browser.set_page_load_timeout(45)
        if short_link:
            browser.get(short_link)
            final_url = browser.current_url
            if LEAD_URL.fullmatch(final_url):
                urls = (final_url,)
            elif require_resolved_link:
                raise ValueError("The short link did not resolve to a lead detail URL.")
            else:
                print("The short link did not resolve to a lead detail URL.", flush=True)
        for url in urls:
            open_signed_in(browser, url)
            if LEAD_URL.fullmatch(url) and browser.current_url.rstrip("/") != url:
                print(f"Homeyou redirected {url}.", flush=True)
        listing = first_lead(open_leads(browser, LAST_WEEK))
        if listing is not None:
            return listing
        latest = first_lead(open_leads(browser, ALL_LEADS), include_empty=True)
        return (*latest[:-1], "0")


def read_sheet_short_links(sheet, row_number=None):
    headers = {name.strip().casefold(): index for index, name in enumerate(sheet.row_values(1), start=1)}
    requested_column = headers.get("requested_url")
    column = next(
        (headers[name] for name in ("requested_url", "short link id", "short link", "short_link")
         if name in headers),
        None,
    )
    if column is None:
        raise ValueError(f'Tab "{sheet.title}" needs a requested_url or Short Link ID column.')
    values = (
        enumerate(sheet.col_values(column)[1:], start=2) if row_number is None
        else [(row_number, sheet.cell(row_number, column).value)]
    )
    for index, cell in values:
        value = (cell or "").strip()
        if SHORT_LINK.fullmatch(value):
            yield index, value
        elif requested_column is None and re.fullmatch(r"[0-9a-zA-Z]+", value):
            yield index, f"https://homeyou.com/r/{value}"
        elif value or row_number is not None:
            expected = "a Homeyou short URL in requested_url" if requested_column else "a Homeyou short URL or ID"
            message = f'Row {index} of "{sheet.title}" needs {expected}.'
            if row_number is not None:
                raise ValueError(message)
            print(message, flush=True)


def iter_sheet_listings(sheet, row_number):
    for index, short_link in read_sheet_short_links(sheet, row_number):
        print(f"Processing row {index}: {short_link}", flush=True)
        try:
            listing = fetch_listing((), short_link, require_resolved_link=True)
        except (ValueError, TimeoutException) as exc:
            if row_number is not None:
                raise
            print(f"Row {index} failed: {exc}", flush=True)
            continue
        if listing[-1] == "0":
            print(f"Row {index}: Last Week first-page leads: 0.", flush=True)
        yield short_link, listing


def latest_lead_age(lead_date, today):
    date_text = lead_date.split(" - ", 1)[0].strip()
    try:
        latest = date.fromisoformat(date_text)
    except ValueError:
        try:
            latest = datetime.strptime(date_text, "%a, %b %d, %Y").date()
        except ValueError:
            return None
    age = (today - latest).days
    return age if age >= 0 else None


def lead_activity(lead_date, weekly_count, today):
    count_text = str(weekly_count).strip()
    count = int(count_text) if count_text.isdecimal() else None
    age = latest_lead_age(lead_date, today)
    if count:
        status = "Active"
    elif age is None:
        status = "Date Unavailable"
    elif age <= 7:
        status = "Recent Lead"
    elif age <= 30:
        status = "Quiet"
    else:
        status = "Dormant"

    if count is None:
        weekly_detail = "Weekly count unavailable"
    else:
        lead_label = "lead" if count == 1 else "leads"
        weekly_detail = f"{count} {lead_label} last week"
    if age is None:
        date_detail = "Latest lead date unavailable"
    elif age == 0:
        date_detail = "Latest lead today"
    elif age == 1:
        date_detail = "Latest lead yesterday"
    else:
        date_detail = f"Latest lead {age} days ago"
    return status, f"{weekly_detail} \N{MIDDLE DOT} {date_detail}"


def style_activity_columns(sheet, *, replace_previous=False):
    color = gspread.utils.convert_hex_to_colors_dict
    requests = []
    if replace_previous:
        metadata = sheet.spreadsheet.fetch_sheet_metadata(
            params={"fields": "sheets(properties(sheetId),conditionalFormats)"}
        )
        rules = next(tab.get("conditionalFormats", []) for tab in metadata["sheets"]
                     if tab["properties"]["sheetId"] == sheet.id)
        previous_labels = {"Active", "Recent Lead", "Inactive", "No Lead Date"}
        for index, rule in reversed(list(enumerate(rules))):
            condition = rule.get("booleanRule", {}).get("condition", {})
            label = next(iter(condition.get("values", [])), {}).get("userEnteredValue")
            ranges = rule.get("ranges", [])
            if condition.get("type") == "TEXT_EQ" and label in previous_labels and len(ranges) == 1:
                grid = ranges[0]
                if (grid.get("startRowIndex"), grid.get("startColumnIndex"), grid.get("endColumnIndex")) == (1, 9, 10):
                    requests.append({"deleteConditionalFormatRule": {"sheetId": sheet.id, "index": index}})
    for label, (background, foreground) in STATUS_COLORS.items():
        requests.append({"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [{"sheetId": sheet.id, "startRowIndex": 1, "startColumnIndex": 9, "endColumnIndex": 10}],
            "booleanRule": {
                "condition": {"type": "TEXT_EQ", "values": [{"userEnteredValue": label}]},
                "format": {
                    "backgroundColor": color(background),
                    "textFormat": {"bold": True, "foregroundColor": color(foreground)},
                },
            },
        }}})
    for dimension, start, end, size in (("ROWS", 0, 1, 36), ("COLUMNS", 9, 10, 160), ("COLUMNS", 10, 11, 350)):
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": sheet.id, "dimension": dimension, "startIndex": start, "endIndex": end},
            "properties": {"pixelSize": size}, "fields": "pixelSize",
        }})
    sheet.spreadsheet.batch_update({"requests": requests})
    sheet.batch_format([
        {"range": "A1:K1", "format": {
            "backgroundColor": color("#172554"), "verticalAlignment": "MIDDLE",
            "textFormat": {"bold": True, "foregroundColor": color("#FFFFFF")},
        }},
        {"range": "J2:J", "format": {"horizontalAlignment": "CENTER", "verticalAlignment": "MIDDLE"}},
        {"range": "K2:K", "format": {
            "backgroundColor": color("#F8FAFC"), "textFormat": {"foregroundColor": color("#334155")},
            "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP",
        }},
    ])


def prepare_sheet(sheet, *, today=None):
    today = today or date.today()
    if sheet.col_count < len(OUTPUT_FIELDS):
        sheet.add_cols(len(OUTPUT_FIELDS) - sheet.col_count)
    last_column = gspread.utils.rowcol_to_a1(1, min(sheet.col_count, 12))[:-1]
    saved = sheet.get(f"A:{last_column}")
    if not any(any(row) for row in saved):
        return []
    if tuple(saved[0]) == OUTPUT_FIELDS:
        return saved

    headers = tuple(saved[0])
    if headers in (PREVIOUS_OUTPUT_FIELDS, STATUS_OUTPUT_FIELDS):
        migrated = [list(OUTPUT_FIELDS)]
        for row in saved[1:]:
            lead = row[:9] + [""] * (len(PREVIOUS_OUTPUT_FIELDS) - len(row[:9]))
            activity = lead_activity(lead[2], lead[8], today) if any(lead) else ("", "")
            migrated.append([*lead, *activity])
        sheet.update([row[9:] for row in migrated], range_name="J1", value_input_option="RAW")
        style_activity_columns(sheet, replace_previous=headers == STATUS_OUTPUT_FIELDS)
        return migrated
    previous_fields = (*FIELDS, LEGACY_COUNT_FIELD)
    if headers not in (
        LEGACY_FIELDS, (*LEGACY_FIELDS, LEGACY_COUNT_FIELD), previous_fields,
        (*previous_fields, SHORT_LINK_FIELD), (SHORT_LINK_FIELD, *previous_fields),
        (SHORT_LINK_FIELD, *FIELDS, OLD_COUNT_FIELD),
    ):
        raise ValueError(f"Use an empty tab or a tab with these headers: {', '.join(OUTPUT_FIELDS)}.")

    migrated = [list(OUTPUT_FIELDS)]
    for row in saved[1:]:
        values = dict(zip(headers, row))
        city, state = split_location(values["location"]) if "location" in values else (
            values.get("city", ""), values.get("state", ""),
        )
        row_date = values.get("date", "")
        count = values.get(OLD_COUNT_FIELD, "")
        migrated.append([
            values.get(SHORT_LINK_FIELD, ""), values.get("lead_number", ""),
            row_date, city, state, values.get("services", ""),
            values.get("company_name", ""), values.get("total_pages", ""),
            count, *(lead_activity(row_date, count, today) if any(row) else ("", "")),
        ])
    # The current layout already has the short links in column A. Leave those cells intact.
    first_column = 1 if headers[0] == SHORT_LINK_FIELD else 0
    padding = [""] * (len(headers) - len(OUTPUT_FIELDS))
    sheet.update(
        [row[first_column:] + padding for row in migrated],
        range_name="B1" if first_column else "A1", value_input_option="RAW",
    )
    if not first_column and SHORT_LINK_FIELD in headers:
        formats = [
            {"range": f"A{index}", "format": {"textFormat": {"link": {"uri": f"https://homeyou.com/r/{row[0]}"}}}}
            for index, row in enumerate(migrated[1:], start=2) if row[0]
        ]
        if formats:
            sheet.batch_format(formats)
    style_activity_columns(sheet)
    return migrated


def save_listings(sheet, listings, output, *, write_header=True):
    fields = OUTPUT_FIELDS
    today = date.today()
    saved = prepare_sheet(sheet, today=today)
    candidates = {}
    for index, saved_row in enumerate(saved[1:], start=2):
        padded = tuple(saved_row) + ("",) * (len(fields) - len(saved_row))
        candidates.setdefault(padded[1:-3], {}).setdefault(padded[0], (index, *padded[-3:]))
    records = {}
    updates = []
    empty_row = ("",) * (len(fields) - 4)
    for short_link, listing in listings:
        row = (*listing[:5], listing[7], listing[6])
        count = listing[-1]
        status, detail = lead_activity(row[1], count, today)
        short_id = urlsplit(short_link).path.rsplit("/", 1)[-1] if short_link else ""
        matches = candidates.get(row, {})
        saved_id = short_id if short_id in matches else ""
        if not short_id and "" not in matches:
            saved_id = next(iter(matches), "")
        if saved_id in matches:
            index, saved_count, saved_status, saved_detail = matches.pop(saved_id)
            short_id = short_id or saved_id
            if (count, status, detail) != (saved_count, saved_status, saved_detail):
                updates.append({"range": f"I{index}:K{index}", "values": [[count, status, detail]]})
            if short_id != saved_id:
                updates.append({"range": f"A{index}", "values": [[short_id]]})
        elif short_id and count == "0" and row != empty_row:
            placeholders = candidates.get(empty_row, {})
            placeholder = placeholders.get(short_id)
            if placeholder and placeholder[1] == "0":
                index, _, _, _ = placeholders.pop(short_id)
                updates.append({"range": f"B{index}:K{index}", "values": [[*row, count, status, detail]]})
        records[(short_id, *row, count, status, detail)] = short_link
    if updates:
        sheet.batch_update(updates, value_input_option="RAW")
    added = append_matches(sheet, records, output, fields=fields, write_header=write_header)
    if not saved:
        style_activity_columns(sheet)
    if any(records.values()):
        formats = []
        for index, saved_row in enumerate(sheet.get("A2:K"), start=2):
            short_link = records.get(tuple(saved_row))
            if short_link:
                formats.append({"range": f"A{index}", "format": {"textFormat": {"link": {"uri": short_link}}}})
        if formats:
            sheet.batch_format(formats)
    return added


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("source", nargs="?", type=Path, help="CSV containing resolved final URLs")
    source.add_argument("--short-link", help="Follow one Homeyou short link in Chrome")
    source.add_argument("--input-tab", help="Follow all short links in a Google Sheets tab")
    source.add_argument("--html", type=Path, help="Use a saved last-week page instead of Chrome")
    parser.add_argument("--input-row", type=int, help="Limit --input-tab to one Google Sheets row")
    parser.add_argument("--tab", default="Last Week Leads", help="Destination tab in GOOGLE_SHEET_ID")
    args = parser.parse_args()
    if args.input_row is not None and (not args.input_tab or args.input_row < 2):
        parser.error("--input-row requires --input-tab and must be 2 or greater.")
    if args.input_tab and args.input_tab == args.tab:
        parser.error("Choose different input and destination tabs.")
    if args.short_link and not SHORT_LINK.fullmatch(args.short_link):
        parser.error("--short-link must be a Homeyou HTTPS link in the form https://homeyou.com/r/CODE.")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    spreadsheet_id = os.getenv("GOOGLE_SHEET_ID")
    credentials = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if not spreadsheet_id or not credentials:
        parser.error("Set GOOGLE_SHEET_ID and GOOGLE_APPLICATION_CREDENTIALS in .env.")
    try:
        client = gspread.service_account(
            filename=credentials, scopes=["https://www.googleapis.com/auth/spreadsheets"]
        )
        spreadsheet = client.open_by_key(spreadsheet_id)
        if args.input_tab:
            listings = iter_sheet_listings(spreadsheet.worksheet(args.input_tab), args.input_row)
            first_result = next(listings, None)
            if first_result is None:
                parser.exit(1, "No Last Week results to save. Check the source links and row messages.\n")
            listings = chain((first_result,), listings)
        else:
            if args.html:
                listing = first_lead(args.html.read_text(encoding="utf-8-sig"))
            elif args.short_link:
                listing = fetch_listing((), short_link=args.short_link)
            else:
                urls = dict.fromkeys(row[2] for row in matching_rows(args.source))
                listing = fetch_listing(urls)
            if listing is None:
                print("Last Week first-page leads: 0.")
                return
            listings = [(args.short_link, listing)]
        try:
            sheet = spreadsheet.worksheet(args.tab)
        except gspread.WorksheetNotFound:
            sheet = spreadsheet.add_worksheet(title=args.tab, rows=1000, cols=len(OUTPUT_FIELDS))
        run_dir = Path("exports") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        run_dir.mkdir(parents=True)
        csv_path = run_dir / "results.csv"
        count = processed = 0
        with csv_path.open("x", encoding="utf-8", newline="") as output:
            if args.input_tab:
                print(f'Saving each completed result to "{sheet.title}" and {csv_path}.', flush=True)
            for result in listings:
                count += save_listings(sheet, [result], output, write_header=processed == 0)
                processed += 1
    except NoSuchWindowException:
        parser.exit(1, "The Chrome window closed before the workflow finished.\n")
    except WebDriverException as exc:
        parser.exit(1, f"Chrome could not complete the workflow. {exc.msg or ''}\n")
    except (OSError, ValueError, gspread.exceptions.GSpreadException) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Saved {processed} results to {args.tab} ({count} new rows). CSV: {csv_path}")
    if not args.input_tab:
        print(f"Last Week first-page leads: {listing[-1]}.")


if __name__ == "__main__":
    main()
