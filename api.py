"""HTTP API for validation and reconciliation.

Run with:  uvicorn api:app --reload

All business logic lives in validation.py and reconciliation.py; this module
only exposes it over HTTP and maps outcomes to status codes:

    200  success
    409  the two systems cannot be compared (snapshot date / currency differ)
    422  validation failed, so reconciliation was not run
    503  the database is missing or unreadable
"""

import sqlite3
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException

import reconciliation
import validation
from Database import DB_PATH

app = FastAPI(title="Invoice Reconciliation API")


def get_db_path() -> Path:
    """Database location. Tests override this dependency with a temporary DB."""
    return DB_PATH


def require_database(db_path: Path):
    if not Path(db_path).is_file():
        raise HTTPException(status_code=503, detail=f"Database not found: {Path(db_path).name}")


def validation_report(db_path):
    """Run validation and shape the results as JSON."""
    try:
        results = validation.validate_database(db_path)
    except sqlite3.Error as error:
        raise HTTPException(status_code=503, detail=f"Database error: {error}")

    tables = {
        table_name: {
            "row_count": row_count,
            "failure_count": len(failures),
            "failures": failures,
        }
        for table_name, (row_count, failures) in results.items()
    }
    return {
        "valid": all(t["failure_count"] == 0 for t in tables.values()),
        "tables": tables,
    }


@app.get("/health")
def health(db_path: Path = Depends(get_db_path)):
    require_database(db_path)
    return {"status": "ok", "database": "available"}


@app.get("/validation")
def get_validation(db_path: Path = Depends(get_db_path)):
    require_database(db_path)
    return validation_report(db_path)


@app.post("/reconcile")
def reconcile(db_path: Path = Depends(get_db_path)):
    require_database(db_path)

    report = validation_report(db_path)
    if not report["valid"]:
        raise HTTPException(
            status_code=422,
            detail={"message": "Validation failed; reconciliation not run.", "validation": report},
        )

    try:
        problems = reconciliation.comparability_problems(db_path)
        if problems:
            raise HTTPException(
                status_code=409,
                detail={"message": "Systems are not comparable.", "problems": problems},
            )
        return reconciliation.run_reconciliation(db_path)
    except sqlite3.Error as error:
        raise HTTPException(status_code=503, detail=f"Database error: {error}")
