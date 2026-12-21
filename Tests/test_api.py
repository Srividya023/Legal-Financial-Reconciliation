"""Tests for api.py using FastAPI's TestClient.

The happy-path tests use the real database (read-only). Error-path tests
point the API at temporary databases via a dependency override.
"""

import hashlib

import pytest
from fastapi.testclient import TestClient

import Database
from api import app, get_db_path
from helpers import build_database

SOURCE_CSV = Database.DATASETS["surepoint"]


@pytest.fixture
def client():
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def use_database(client):
    """Point the API at a different database file for one test."""
    def _use(db_path):
        app.dependency_overrides[get_db_path] = lambda: db_path
        return client
    return _use


@pytest.fixture(scope="module")
def source_df():
    return Database.read_csv(SOURCE_CSV)


# ---------------------------------------------------------------------------
# Real database
# ---------------------------------------------------------------------------

def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "available"}


def test_validation_endpoint(client):
    response = client.get("/validation")
    assert response.status_code == 200

    body = response.json()
    assert body["valid"] is True
    assert body["tables"]["surepoint"]["row_count"] == 150
    assert body["tables"]["aderant"]["row_count"] == 151
    assert all(t["failures"] == [] for t in body["tables"].values())


def test_reconcile_endpoint(client):
    response = client.post("/reconcile")
    assert response.status_code == 200

    body = response.json()
    summary = body["summary"]
    assert summary["matched_invoice_ids"] == 137
    assert summary["total_exception_invoice_ids"] == 15
    assert len(body["issues"]) == 15
    assert len({issue["invoice_id"] for issue in body["issues"]}) == 15
    assert summary["raw_variance_target_minus_source"]["invoice_amount"] == "-7812.00"


def test_reconcile_requires_post(client):
    assert client.get("/reconcile").status_code == 405


def test_api_does_not_modify_database(client):
    before = hashlib.sha256(Database.DB_PATH.read_bytes()).hexdigest()
    client.get("/validation")
    client.post("/reconcile")
    assert hashlib.sha256(Database.DB_PATH.read_bytes()).hexdigest() == before


# ---------------------------------------------------------------------------
# Error handling on temporary databases
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "method, path",
    [("get", "/health"), ("get", "/validation"), ("post", "/reconcile")],
)
def test_missing_database_returns_503(use_database, tmp_path, method, path):
    client = use_database(tmp_path / "does_not_exist.db")
    response = getattr(client, method)(path)
    assert response.status_code == 503


def test_invalid_records_block_reconciliation(use_database, tmp_path, source_df):
    target_df = source_df.copy()
    target_df.loc[0, "outstanding_balance"] += 1
    client = use_database(build_database(tmp_path / "invalid.db", source_df, target_df))

    validation_response = client.get("/validation")
    assert validation_response.status_code == 200
    assert validation_response.json()["valid"] is False

    response = client.post("/reconcile")
    assert response.status_code == 422
    failures = response.json()["detail"]["validation"]["tables"]["aderant"]["failures"]
    assert [f["field"] for f in failures] == ["outstanding_balance"]


@pytest.mark.parametrize(
    "column, other_value",
    [("snapshot_date", "2026-06-30"), ("currency", "EUR")],
)
def test_different_snapshot_or_currency_is_rejected(use_database, tmp_path, source_df, column, other_value):
    target_df = source_df.copy()
    target_df[column] = other_value
    client = use_database(build_database(tmp_path / "mismatch.db", source_df, target_df))

    response = client.post("/reconcile")

    assert response.status_code == 409
    problems = response.json()["detail"]["problems"]
    assert len(problems) == 1 and problems[0].startswith(column)


def test_identical_systems_reconcile_cleanly(use_database, tmp_path, source_df):
    client = use_database(build_database(tmp_path / "same.db", source_df, source_df.copy()))

    response = client.post("/reconcile")

    assert response.status_code == 200
    assert response.json()["issues"] == []
    assert response.json()["summary"]["matched_invoice_ids"] == 150
