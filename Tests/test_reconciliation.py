"""Tests for reconciliation.py and validation.py.

Tests against the real data read reconciliation.db (read-only) and compare
the results with expected_results.json. Edge-case tests build their own
SQLite databases in pytest's temporary directory, so the original CSVs and
database are never touched.
"""

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

import Database
import reconciliation
import validation
from helpers import build_database

EXPECTED_PATH = Path(__file__).resolve().parent / "expected_results.json"
SOURCE_CSV = Database.DATASETS["surepoint"]

SUMMARY_COUNT_KEYS = [
    "source_rows",
    "target_rows",
    "source_unique_invoice_ids",
    "target_unique_invoice_ids",
    "matched_invoice_ids",
    "affected_source_invoice_ids",
    "unexpected_target_invoice_ids",
    "total_exception_invoice_ids",
]


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def expected():
    return json.loads(EXPECTED_PATH.read_text())


@pytest.fixture(scope="module")
def result():
    return reconciliation.run_reconciliation()


@pytest.fixture(scope="module")
def summary(result):
    return result["summary"]


@pytest.fixture(scope="module")
def issues_by_id(result):
    return {issue["invoice_id"]: issue for issue in result["issues"]}


@pytest.fixture(scope="module")
def expected_by_id(expected):
    return {issue["invoice_id"]: issue for issue in expected["issues"]}


@pytest.fixture(scope="module")
def source_df():
    """SurePoint records, converted to stored units, held in memory."""
    return Database.read_csv(SOURCE_CSV)


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Real data vs expected_results.json
# ---------------------------------------------------------------------------

def test_record_counts(summary, expected):
    assert summary["source_rows"] == expected["source_rows"] == 150
    assert summary["target_rows"] == expected["target_rows"] == 151


@pytest.mark.parametrize("key", SUMMARY_COUNT_KEYS)
def test_summary_counts(summary, expected, key):
    assert summary[key] == expected[key]


def test_matched_invoice_count(summary, expected):
    assert summary["matched_invoice_ids"] == expected["matched_invoice_ids"] == 137


def test_counts_by_issue_type(summary, expected):
    assert summary["counts_by_issue_type"] == expected["counts_by_issue_type"]


def test_exact_affected_invoice_ids(issues_by_id, expected_by_id):
    assert sorted(issues_by_id) == sorted(expected_by_id)


def test_each_invoice_reported_once(result):
    invoice_ids = [issue["invoice_id"] for issue in result["issues"]]
    assert len(invoice_ids) == len(set(invoice_ids))


def test_issue_types_and_primary_fields(issues_by_id, expected_by_id):
    for invoice_id, want in expected_by_id.items():
        got = issues_by_id[invoice_id]
        assert got["issue_type"] == want["issue_type"], invoice_id
        assert got["primary_field"] == want["primary_field"], invoice_id
        assert got["source_row_count"] == want["source_row_count"], invoice_id
        assert got["target_row_count"] == want["target_row_count"], invoice_id


def test_changed_fields_and_values(issues_by_id, expected_by_id):
    for invoice_id, want in expected_by_id.items():
        assert issues_by_id[invoice_id]["changed_fields"] == want["changed_fields"], invoice_id


def test_invoice_amounts_per_issue(issues_by_id, expected_by_id):
    for invoice_id, want in expected_by_id.items():
        got = issues_by_id[invoice_id]
        expected_source = [want["source_invoice_amount"]] if want["source_invoice_amount"] else []
        assert got["source_invoice_amounts"] == expected_source, invoice_id
        assert got["target_invoice_amounts"] == want["target_invoice_amounts"], invoice_id


@pytest.mark.parametrize(
    "key",
    ["source_raw_totals", "target_raw_totals", "raw_variance_target_minus_source"],
)
def test_financial_totals_and_variance(summary, expected, key):
    assert summary[key] == expected[key]


def test_duplicates_are_not_counted_as_matches(summary, issues_by_id):
    duplicates = [i for i in issues_by_id.values() if i["issue_type"] == "duplicate_invoice"]
    assert sorted(d["invoice_id"] for d in duplicates) == ["INV-2026-0082", "INV-2026-0090"]

    for duplicate in duplicates:
        assert duplicate["target_row_count"] == 2
        assert duplicate["changed_fields"] == {}

    # Every source invoice is either a clean match or an exception, never both
    assert (
        summary["matched_invoice_ids"] + summary["affected_source_invoice_ids"]
        == summary["source_unique_invoice_ids"]
    )


def test_reconciliation_does_not_modify_database():
    before = file_hash(Database.DB_PATH)
    reconciliation.run_reconciliation()
    validation.validate_database()
    assert file_hash(Database.DB_PATH) == before


def test_loaded_database_passes_validation():
    for table_name, (row_count, failures) in validation.validate_database().items():
        assert row_count > 0, table_name
        assert failures == [], table_name


# ---------------------------------------------------------------------------
# Edge cases on temporary databases
# ---------------------------------------------------------------------------

def test_identical_datasets_produce_zero_discrepancies(tmp_path, source_df):
    db_path = build_database(tmp_path / "identical.db", source_df, source_df.copy())

    result = reconciliation.run_reconciliation(db_path)
    summary = result["summary"]

    assert result["issues"] == []
    assert summary["total_exception_invoice_ids"] == 0
    assert summary["counts_by_issue_type"] == {}
    assert summary["matched_invoice_ids"] == len(source_df)
    assert summary["source_raw_totals"] == summary["target_raw_totals"]
    assert all(v in ("0.00", "-0.00") for v in summary["raw_variance_target_minus_source"].values())


def test_duplicate_row_is_reported_not_matched(tmp_path, source_df):
    duplicated_row = source_df.iloc[[0]]
    target_df = pd.concat([source_df, duplicated_row], ignore_index=True)
    db_path = build_database(tmp_path / "duplicate.db", source_df, target_df)

    result = reconciliation.run_reconciliation(db_path)
    summary = result["summary"]
    duplicate_id = duplicated_row["invoice_id"].iloc[0]

    assert [i["invoice_id"] for i in result["issues"]] == [duplicate_id]
    assert result["issues"][0]["issue_type"] == "duplicate_invoice"
    assert summary["matched_invoice_ids"] == len(source_df) - 1
    assert summary["target_rows"] == len(source_df) + 1
    # Raw totals include the duplicate row exactly once more
    assert summary["raw_variance_target_minus_source"]["invoice_amount"] == (
        reconciliation.to_dollars(int(duplicated_row["invoice_amount"].iloc[0]))
    )


def test_single_field_difference_is_reported(tmp_path, source_df):
    target_df = source_df.copy()
    target_df.loc[0, "practice_group"] = "Changed Group"
    db_path = build_database(tmp_path / "field.db", source_df, target_df)

    result = reconciliation.run_reconciliation(db_path)

    assert len(result["issues"]) == 1
    issue = result["issues"][0]
    assert issue["issue_type"] == "field_mismatch"
    assert issue["changed_fields"] == {
        "practice_group": {
            "source": source_df.loc[0, "practice_group"],
            "target": "Changed Group",
        }
    }


# ---------------------------------------------------------------------------
# Validation detects intentionally invalid records (in memory)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def valid_row(source_df):
    """A real, valid PARTIAL invoice (INV-2026-0002) as a stored-units dict."""
    row = source_df[source_df["invoice_id"] == "INV-2026-0002"].iloc[0]
    return {k: (int(v) if not isinstance(v, str) else v) for k, v in row.items()}


def test_valid_row_has_no_failures(valid_row):
    assert validation.validate_rows([valid_row]) == []


@pytest.mark.parametrize(
    "change, expected_field",
    [
        ({"client_name": ""}, "client_name"),
        ({"due_date": "2026-02-30"}, "due_date"),
        ({"invoice_date": "31/03/2026"}, "invoice_date"),
        ({"due_date": "2026-01-01"}, "due_date"),
        ({"matter_id": "10099-0001"}, "matter_id"),
        ({"client_id": "10020"}, "client_id"),
        ({"write_down": -100}, "write_down"),
        ({"billable_hours": 36}, "recorded_fees"),
        ({"disbursements": 4501}, "invoice_amount"),
        ({"outstanding_balance": 105339}, "outstanding_balance"),
        ({"payment_status": "PAID"}, "payment_status"),
        ({"payment_status": "UNKNOWN"}, "payment_status"),
    ],
)
def test_validation_detects_invalid_record(valid_row, change, expected_field):
    bad_row = {**valid_row, "invoice_id": "INV-TEST", **change}

    failures = validation.validate_rows([bad_row])

    assert any(
        f["field"] == expected_field and f["invoice_id"] == "INV-TEST" for f in failures
    ), failures


def test_validation_detects_matter_linked_to_two_clients(valid_row):
    other_client = {**valid_row, "invoice_id": "INV-OTHER", "client_id": "CL-99999"}

    failures = validation.validate_rows([valid_row, other_client])

    reasons = [f["reason"] for f in failures]
    assert any("linked to multiple clients" in r for r in reasons), failures


def test_validation_on_temporary_database(tmp_path, source_df):
    target_df = source_df.copy()
    target_df.loc[0, "outstanding_balance"] += 1
    db_path = build_database(tmp_path / "invalid.db", source_df, target_df)

    results = validation.validate_database(db_path)

    assert results["surepoint"][1] == []
    assert [(f["invoice_id"], f["field"]) for f in results["aderant"][1]] == [
        (target_df.loc[0, "invoice_id"], "outstanding_balance")
    ]
