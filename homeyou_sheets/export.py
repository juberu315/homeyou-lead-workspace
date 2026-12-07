"""Export matching rows from a CSV for Google Sheets."""

import argparse
import csv
from pathlib import Path

from .lead_rows import FIELDS, id_in_range, matching_rows, parse_id


def export_leads(source_path, output_path, start=None, end=None):
    rows = list(matching_rows(source_path))
    if start is not None or end is not None:
        rows = [row for row in rows if id_in_range(row[0], start or "00000", end or "zzzzz")]
    with output_path.open("x", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(FIELDS)
        writer.writerows(rows)
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Path to results.csv")
    parser.add_argument("--output", type=Path, default=Path("leads.csv"))
    parser.add_argument("--start", type=parse_id, help="First ID to export, inclusive")
    parser.add_argument("--end", type=parse_id, help="Last ID to export, inclusive")
    args = parser.parse_args()
    if args.start is not None and args.end is not None and args.start > args.end:
        parser.error("--start must come before or equal --end")
    try:
        count = export_leads(args.source, args.output, args.start, args.end)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Exported {count} matching rows to {args.output}")


if __name__ == "__main__":
    main()
