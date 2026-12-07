"""Read CSV rows with matching Homeyou lead URLs."""

import argparse
import csv
import re

FIELDS = ("id", "requested_url", "final_url")
ID_PATTERN = re.compile(r"[0-9a-z]{5}")
LEAD_URL = re.compile(r"https://pro\.homeyou\.com/leads/view/[0-9]+")


def parse_id(value):
    if not ID_PATTERN.fullmatch(value):
        raise argparse.ArgumentTypeError("expected five characters from 0-9 and a-z")
    return value


def id_in_range(value, start, end):
    return bool(value and ID_PATTERN.fullmatch(value) and start <= value <= end)


def read_matches(source):
    reader = csv.DictReader(source)
    missing = set(FIELDS).difference(reader.fieldnames or [])
    if missing:
        raise ValueError(f"Missing columns: {', '.join(sorted(missing))}")
    for row in reader:
        if LEAD_URL.fullmatch(row.get("final_url") or ""):
            yield tuple(row[field] for field in FIELDS)


def matching_rows(source_path):
    with source_path.open(newline="", encoding="utf-8-sig") as source:
        yield from read_matches(source)
