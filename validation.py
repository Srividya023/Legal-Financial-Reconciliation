"""Validate records loaded into reconciliation.db.

The database is opened read-only: records are never modified or deleted,
and duplicate invoices are validated row by row like any other record.

Storage units (see Database.py):
- monetary values are integer cents
- billable hours are integer tenths of an hour
"""

import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from Database import DATASETS, DB_PATH, HOURS_COLUMN, MONEY_COLUMNS

REQUIRED_COLUMNS = [
    "snapshot_date",
    "invoice_id",
    "invoice_date",
    "due_date",
    "client_id",
    "client_name",
    "matter_id",
    "matter_name",
    "practice_group",
    "timekeeper_id",
    "timekeeper_name",
    HOURS_COLUMN,
    *MONEY_COLUMNS,
    "payment_status",
    "currency",
]

DATE_COLUMNS = ["snapshot_date", "invoice_date", "due_date"]

CLIENT_ID_PATTERN = re.compile(r"CL-(\d{5})")
MATTER_ID_PATTERN = re.compile(r"(\d{5})-\d{4}")


def failure(row, field, reason):
    return {"invoice_id": row["invoice_id"], "field": field, "reason": reason}


def format_money(cents):
    return f"{cents / 100:.2f}"


# ---------------------------------------------------------------------------
# Row-level checks: each takes one record and returns a list of failures
# ---------------------------------------------------------------------------

def check_required(row):
    return [
        failure(row, column, "missing required value")
        for column in REQUIRED_COLUMNS
        if row[column] is None or str(row[column]).strip() == ""
    ]


def parse_date(value):
    """Return a date for a strict YYYY-MM-DD string, otherwise None."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def check_dates(row):
    failures = []
    dates = {}
    for column in DATE_COLUMNS:
        if not row[column]:
            continue  # already reported as missing
        parsed = parse_date(row[column])
        if parsed is None:
            failures.append(failure(row, column, f"invalid date {row[column]!r}"))
        else:
            dates[column] = parsed

    invoice, due, snapshot = (
        dates.get("invoice_date"), dates.get("due_date"), dates.get("snapshot_date")
    )
    if invoice and due and due < invoice:
        failures.append(failure(row, "due_date", f"due date {due} is before invoice date {invoice}"))
    if invoice and snapshot and invoice > snapshot:
        failures.append(failure(row, "invoice_date", f"invoice date {invoice} is after snapshot date {snapshot}"))
    return failures


def check_client_matter_format(row):
    """Client ID must look like CL-12345 and matter ID like 12345-0001
    with the same 5-digit client number."""
    client = CLIENT_ID_PATTERN.fullmatch(row["client_id"] or "")
    matter = MATTER_ID_PATTERN.fullmatch(row["matter_id"] or "")

    if row["client_id"] and not client:
        return [failure(row, "client_id", f"invalid client ID format {row['client_id']!r}")]
    if row["matter_id"] and not matter:
        return [failure(row, "matter_id", f"invalid matter ID format {row['matter_id']!r}")]
    if client and matter and client.group(1) != matter.group(1):
        return [failure(
            row, "matter_id",
            f"matter {row['matter_id']} does not belong to client {row['client_id']}",
        )]
    return []


def check_negative_amounts(row):
    failures = [
        failure(row, column, f"negative amount {format_money(row[column])}")
        for column in MONEY_COLUMNS
        if row[column] is not None and row[column] < 0
    ]
    if row[HOURS_COLUMN] is not None and row[HOURS_COLUMN] < 0:
        failures.append(failure(row, HOURS_COLUMN, f"negative hours {row[HOURS_COLUMN] / 10}"))
    return failures


def check_recorded_fees(row):
    """recorded_fees = billable_hours x hourly_rate.

    tenths x cents gives tenths of a cent, so divide by 10 and round half up
    to whole cents.
    """
    expected = (row[HOURS_COLUMN] * row["hourly_rate"] + 5) // 10
    if row["recorded_fees"] != expected:
        return [failure(
            row, "recorded_fees",
            f"{format_money(row['recorded_fees'])} != hours {row[HOURS_COLUMN] / 10}"
            f" x rate {format_money(row['hourly_rate'])} = {format_money(expected)}",
        )]
    return []


def check_invoice_amount(row):
    """invoice_amount = recorded_fees - write_down + disbursements"""
    expected = row["recorded_fees"] - row["write_down"] + row["disbursements"]
    if row["invoice_amount"] != expected:
        return [failure(
            row, "invoice_amount",
            f"{format_money(row['invoice_amount'])} != fees - write-down + disbursements"
            f" = {format_money(expected)}",
        )]
    return []


def check_outstanding_balance(row):
    """outstanding_balance = invoice_amount - amount_paid"""
    expected = row["invoice_amount"] - row["amount_paid"]
    if row["outstanding_balance"] != expected:
        return [failure(
            row, "outstanding_balance",
            f"{format_money(row['outstanding_balance'])} != invoice amount - amount paid"
            f" = {format_money(expected)}",
        )]
    return []


def expected_payment_status(row):
    paid, invoiced = row["amount_paid"], row["invoice_amount"]
    if paid == 0:
        return "UNPAID"
    if paid == invoiced:
        return "PAID"
    if 0 < paid < invoiced:
        return "PARTIAL"
    return None  # overpaid: no status is correct


def check_payment_status(row):
    expected = expected_payment_status(row)
    if expected is None:
        return [failure(
            row, "amount_paid",
            f"amount paid {format_money(row['amount_paid'])} exceeds invoice amount"
            f" {format_money(row['invoice_amount'])}",
        )]
    if row["payment_status"] != expected:
        return [failure(
            row, "payment_status",
            f"status {row['payment_status']!r} should be {expected!r}"
            f" (paid {format_money(row['amount_paid'])} of {format_money(row['invoice_amount'])})",
        )]
    return []


ROW_CHECKS = [
    check_required,
    check_dates,
    check_client_matter_format,
    check_negative_amounts,
    check_recorded_fees,
    check_invoice_amount,
    check_outstanding_balance,
    check_payment_status,
]

# Arithmetic checks need every numeric field present
ARITHMETIC_CHECKS = {
    check_recorded_fees,
    check_invoice_amount,
    check_outstanding_balance,
    check_payment_status,
}
NUMERIC_COLUMNS = [HOURS_COLUMN, *MONEY_COLUMNS]


# ---------------------------------------------------------------------------
# Table-level check: relationships across records
# ---------------------------------------------------------------------------

def check_matter_ownership(rows):
    """Each matter ID must belong to exactly one client within a table."""
    clients_by_matter = defaultdict(set)
    for row in rows:
        clients_by_matter[row["matter_id"]].add(row["client_id"])

    return [
        failure(row, "matter_id", f"matter {row['matter_id']} is linked to multiple clients"
                f" {sorted(clients_by_matter[row['matter_id']])}")
        for row in rows
        if len(clients_by_matter[row["matter_id"]]) > 1
    ]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def validate_rows(rows):
    failures = []
    for row in rows:
        has_numbers = all(row[c] is not None for c in NUMERIC_COLUMNS)
        for check in ROW_CHECKS:
            if check in ARITHMETIC_CHECKS and not has_numbers:
                continue
            failures.extend(check(row))
    failures.extend(check_matter_ownership(rows))
    return failures


def load_rows(conn, table_name):
    conn.row_factory = sqlite3.Row
    return [dict(row) for row in conn.execute(f"SELECT * FROM {table_name} ORDER BY row_id")]


def validate_database(db_path=DB_PATH):
    """Return {table_name: (row_count, [failure, ...])}."""
    # Read-only connection guarantees no records are changed
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        results = {}
        for table_name in DATASETS:
            rows = load_rows(conn, table_name)
            results[table_name] = (len(rows), validate_rows(rows))
        return results
    finally:
        conn.close()


def print_report(results):
    for table_name, (row_count, failures) in results.items():
        print(f"\n{table_name}: {row_count} rows checked, {len(failures)} failures")
        if not failures:
            continue
        by_field = Counter(f["field"] for f in failures)
        print("  by field: " + ", ".join(f"{k}={v}" for k, v in sorted(by_field.items())))
        for f in failures:
            print(f"  {f['invoice_id']:<15} {f['field']:<20} {f['reason']}")


if __name__ == "__main__":
    print_report(validate_database())
