"""Reconcile SurePoint (source) against Aderant (target) in reconciliation.db.

Records are matched on invoice_id, never on row position. Duplicate invoice
IDs are identified first and reported as duplicates, so they are never
joined field by field (which would multiply rows and double count).

Results are plain dicts, lists and strings, so a FastAPI endpoint can return
them directly later. Money is reported in dollars and hours in hours, as
decimal strings so the values stay exact.

The database is opened read-only.
"""

import sqlite3
from decimal import Decimal
from pathlib import Path

from Database import DB_PATH, HOURS_COLUMN, MONEY_COLUMNS, TOTAL_COLUMNS

SOURCE = "surepoint"
TARGET = "aderant"

# Columns that describe the record itself, not a field to compare
KEY_COLUMNS = {"row_id", "invoice_id"}

# Columns summed for financial totals (hourly_rate is a rate, not an amount)
SUMMARY_COLUMNS = [HOURS_COLUMN, *TOTAL_COLUMNS]

# Fields that change because of an upstream difference, not on their own
DERIVED_FIELDS = {"recorded_fees", "invoice_amount", "outstanding_balance"}

# When a matched invoice differs, the first rule that applies names the issue.
# Order goes from root cause to consequence: a wrong client mapping or wrong
# hours/rate explains the fee and balance changes that follow from it.
ISSUE_RULES = [
    ("client_matter_mapping_mismatch", ["client_id", "matter_id"]),
    ("billable_hours_mismatch", [HOURS_COLUMN]),
    ("hourly_rate_mismatch", ["hourly_rate"]),
    ("payment_amount_mismatch", ["amount_paid"]),
]


# ---------------------------------------------------------------------------
# Unit conversion: stored integers -> reporting strings
# ---------------------------------------------------------------------------

def to_dollars(cents):
    return f"{Decimal(cents) / 100:.2f}"


def to_hours(tenths):
    return f"{Decimal(tenths) / 10:.1f}"


def to_display(column, value):
    """Convert one stored value into its reporting form."""
    if value is None:
        return None
    if column in MONEY_COLUMNS:
        return to_dollars(value)
    if column == HOURS_COLUMN:
        return to_hours(value)
    return value


# ---------------------------------------------------------------------------
# Database access
# ---------------------------------------------------------------------------

def connect_read_only(db_path):
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def compare_columns(conn):
    """Every column except the keys, in table order."""
    columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({SOURCE})")]
    return [c for c in columns if c not in KEY_COLUMNS]


def invoice_row_counts(conn):
    """Return {invoice_id: (source_row_count, target_row_count)} for every ID."""
    query = f"""
        WITH all_rows AS (
            SELECT invoice_id, 1 AS in_source, 0 AS in_target FROM {SOURCE}
            UNION ALL
            SELECT invoice_id, 0, 1 FROM {TARGET}
        )
        SELECT invoice_id,
               SUM(in_source) AS source_rows,
               SUM(in_target) AS target_rows
        FROM all_rows
        GROUP BY invoice_id
        ORDER BY invoice_id
    """
    return {
        row["invoice_id"]: (row["source_rows"], row["target_rows"])
        for row in conn.execute(query)
    }


def rows_by_invoice(conn, table_name):
    """Return {invoice_id: [row, ...]} with every row kept, duplicates included."""
    rows = {}
    for row in conn.execute(f"SELECT * FROM {table_name} ORDER BY row_id"):
        rows.setdefault(row["invoice_id"], []).append(dict(row))
    return rows


def raw_totals(conn, table_name):
    """Totals across all rows, duplicates included, as stored integers."""
    sums = ", ".join(f"SUM({c}) AS {c}" for c in SUMMARY_COLUMNS)
    return dict(conn.execute(f"SELECT {sums} FROM {table_name}").fetchone())


def distinct_values(conn, table_name, column):
    rows = conn.execute(f"SELECT DISTINCT {column} FROM {table_name} ORDER BY 1")
    return [row[0] for row in rows]


# Both systems must describe the same point in time in the same currency
COMPARABILITY_COLUMNS = ["snapshot_date", "currency"]


def comparability_problems(db_path=DB_PATH):
    """Return a list of reasons the two systems cannot be compared (empty if OK).

    Each table must hold a single snapshot date and a single currency,
    and both tables must agree on them.
    """
    conn = connect_read_only(db_path)
    try:
        problems = []
        for column in COMPARABILITY_COLUMNS:
            source_values = distinct_values(conn, SOURCE, column)
            target_values = distinct_values(conn, TARGET, column)
            if len(source_values) > 1 or len(target_values) > 1 or source_values != target_values:
                problems.append(
                    f"{column} differs: {SOURCE} has {source_values}, {TARGET} has {target_values}"
                )
        return problems
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Invoice-level comparison
# ---------------------------------------------------------------------------

def classify_invoice(source_count, target_count):
    """Decide how an invoice ID is handled, before any field comparison."""
    if source_count > 1 or target_count > 1:
        return "duplicate_invoice"
    if target_count == 0:
        return "missing_invoice"
    if source_count == 0:
        return "extra_invoice"
    return "one_to_one"


def differing_fields(source_row, target_row, columns):
    """Return {field: {"source": ..., "target": ...}} for every differing field."""
    return {
        column: {
            "source": to_display(column, source_row[column]),
            "target": to_display(column, target_row[column]),
        }
        for column in columns
        if source_row[column] != target_row[column]
    }


def issue_type_for(changed_fields):
    """Name the issue and its primary field from the set of differing fields."""
    for issue_type, fields in ISSUE_RULES:
        for field in fields:
            if field in changed_fields:
                # For a mapping mismatch the matter is the more specific key
                if issue_type == "client_matter_mapping_mismatch" and "matter_id" in changed_fields:
                    field = "matter_id"
                return issue_type, field

    # Anything else: name it after the first non-derived field that differs
    independent = [f for f in changed_fields if f not in DERIVED_FIELDS]
    primary = (independent or list(changed_fields))[0]
    return "field_mismatch", primary


def build_issue(invoice_id, issue_type, primary_field, source_rows, target_rows, changed_fields):
    return {
        "invoice_id": invoice_id,
        "issue_type": issue_type,
        "primary_field": primary_field,
        "source_row_count": len(source_rows),
        "target_row_count": len(target_rows),
        "changed_fields": changed_fields,
        "source_invoice_amounts": [to_dollars(r["invoice_amount"]) for r in source_rows],
        "target_invoice_amounts": [to_dollars(r["invoice_amount"]) for r in target_rows],
    }


def compare_invoices(row_counts, source_rows, target_rows, columns):
    """Return (issues, matched_invoice_ids). Each invoice ID appears at most once."""
    issues = []
    matched = []

    for invoice_id, (source_count, target_count) in row_counts.items():
        sources = source_rows.get(invoice_id, [])
        targets = target_rows.get(invoice_id, [])
        category = classify_invoice(source_count, target_count)

        if category != "one_to_one":
            issues.append(build_issue(invoice_id, category, None, sources, targets, {}))
            continue

        changed = differing_fields(sources[0], targets[0], columns)
        if not changed:
            matched.append(invoice_id)
            continue

        issue_type, primary_field = issue_type_for(changed)
        issues.append(build_issue(invoice_id, issue_type, primary_field, sources, targets, changed))

    return issues, matched


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def format_totals(totals):
    """Stored integer totals -> 2-decimal strings in dollars and hours."""
    return {
        column: f"{Decimal(value) / (10 if column == HOURS_COLUMN else 100):.2f}"
        for column, value in totals.items()
    }


def build_summary(row_counts, issues, matched, source_totals, target_totals):
    source_ids = [i for i, (s, _) in row_counts.items() if s > 0]
    target_ids = [i for i, (_, t) in row_counts.items() if t > 0]

    counts_by_issue_type = {}
    for issue in issues:
        counts_by_issue_type[issue["issue_type"]] = counts_by_issue_type.get(issue["issue_type"], 0) + 1

    return {
        "source_rows": sum(s for s, _ in row_counts.values()),
        "target_rows": sum(t for _, t in row_counts.values()),
        "source_unique_invoice_ids": len(source_ids),
        "target_unique_invoice_ids": len(target_ids),
        "matched_invoice_ids": len(matched),
        "affected_source_invoice_ids": sum(1 for i in issues if i["source_row_count"] > 0),
        "unexpected_target_invoice_ids": sum(1 for i in issues if i["source_row_count"] == 0),
        "total_exception_invoice_ids": len(issues),
        "counts_by_issue_type": dict(sorted(counts_by_issue_type.items())),
        "source_raw_totals": format_totals(source_totals),
        "target_raw_totals": format_totals(target_totals),
        "raw_variance_target_minus_source": format_totals(
            {c: target_totals[c] - source_totals[c] for c in SUMMARY_COLUMNS}
        ),
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run_reconciliation(db_path=DB_PATH):
    """Run the full reconciliation and return a JSON-serialisable dict."""
    conn = connect_read_only(db_path)
    try:
        columns = compare_columns(conn)
        row_counts = invoice_row_counts(conn)
        source_rows = rows_by_invoice(conn, SOURCE)
        target_rows = rows_by_invoice(conn, TARGET)
        source_totals = raw_totals(conn, SOURCE)
        target_totals = raw_totals(conn, TARGET)
    finally:
        conn.close()

    issues, matched = compare_invoices(row_counts, source_rows, target_rows, columns)
    snapshot_dates = sorted({r["snapshot_date"] for rows in source_rows.values() for r in rows})

    return {
        "source_system": SOURCE,
        "target_system": TARGET,
        "snapshot_dates": snapshot_dates,
        "summary": build_summary(row_counts, issues, matched, source_totals, target_totals),
        "issues": issues,
    }


def print_report(result):
    summary = result["summary"]
    print(f"Reconciliation: {result['source_system']} (source) vs {result['target_system']} (target)")
    print(f"Snapshot: {', '.join(result['snapshot_dates'])}\n")

    print(f"Rows:               source {summary['source_rows']:>4}   target {summary['target_rows']:>4}")
    print(f"Unique invoice IDs: source {summary['source_unique_invoice_ids']:>4}"
          f"   target {summary['target_unique_invoice_ids']:>4}")
    print(f"Matched cleanly:    {summary['matched_invoice_ids']}")
    print(f"Exceptions:         {summary['total_exception_invoice_ids']}"
          f" ({summary['affected_source_invoice_ids']} source IDs affected,"
          f" {summary['unexpected_target_invoice_ids']} unexpected target IDs)\n")

    print("Issues by type:")
    for issue_type, count in summary["counts_by_issue_type"].items():
        print(f"  {issue_type:<32} {count}")

    print(f"\n{'Totals':<22}{'Source':>14}{'Target':>14}{'Variance':>14}")
    for column in SUMMARY_COLUMNS:
        print(f"  {column:<20}"
              f"{summary['source_raw_totals'][column]:>14}"
              f"{summary['target_raw_totals'][column]:>14}"
              f"{summary['raw_variance_target_minus_source'][column]:>14}")

    print("\nIssues:")
    for issue in result["issues"]:
        print(f"  {issue['invoice_id']}  {issue['issue_type']}"
              f"  (rows: source {issue['source_row_count']}, target {issue['target_row_count']})")
        for field, values in issue["changed_fields"].items():
            print(f"      {field:<20} {values['source']!s:>32} -> {values['target']}")


if __name__ == "__main__":
    print_report(run_reconciliation())
