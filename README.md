# Legal Financial Data Reconciliation

A proof of concept that reconciles invoice data between two legal billing systems: **SurePoint LMS** (source) and **Aderant Expert** (target). It loads both exports into SQLite, validates every record, compares the systems invoice by invoice, and presents the results through a REST API and a Streamlit dashboard.

> **Proof of concept, synthetic data.** All clients, matters, timekeepers and amounts in `Data/` are fictional and were generated for testing. This project is not connected to, endorsed by or affiliated with SurePoint or Aderant, and it is not intended for production use.

## Features

- **Exact arithmetic:** money is stored as integer cents and hours as integer tenths of an hour. Values never pass through floating point.
- **Record validation:** checks for missing values, invalid dates, client/matter ID mismatches, negative amounts, and the arithmetic rules (fees = hours × rate, invoice = fees − write-down + disbursements, balance = invoice − paid), plus payment-status consistency.
- **Reconciliation on invoice ID:** reports missing, extra and duplicate invoices; billable-hours, hourly-rate, payment-amount and client/matter mismatches; and any other differing field.
- **Duplicates handled first:** duplicate invoice IDs are detected before any field comparison, so they are never mis-joined, double counted or reported as matches.
- **Financial summary:** totals for both systems and the variance between them.
- **REST API (FastAPI):** validation runs before every reconciliation, comparisons are refused when snapshot dates or currencies differ, and errors use clear HTTP status codes.
- **Dashboard (Streamlit):** KPI cards, a discrepancy chart, the financial comparison, filterable discrepancy details, invoice-level side-by-side comparison and a CSV export.
- **Read-only analysis:** validation, reconciliation and the API open the database read-only.

## Architecture

```
Data/*.csv ──► Database.py ──► reconciliation.db (SQLite)
                                      │ read-only
                    ┌─────────────────┴─────────────────┐
              validation.py                    reconciliation.py
                    └─────────────────┬─────────────────┘
                                   api.py  (FastAPI, :8000)
                                      │ HTTP/JSON
                                   app.py  (Streamlit dashboard)
```

| File | Responsibility |
|---|---|
| `Database.py` | Reads both CSVs and rebuilds `reconciliation.db` in a single transaction. Safe to rerun. |
| `validation.py` | Row-level and cross-record validation rules. |
| `reconciliation.py` | Invoice matching, discrepancy classification and financial totals. Returns JSON-ready results. |
| `api.py` | `GET /health`, `GET /validation`, `POST /reconcile`. |
| `app.py` | Dashboard that reads all of its figures from the API. |
| `Tests/` | pytest suite. `expected_results.json` holds the ground truth for the synthetic data. |

## Getting started

Requires **Python 3.12+** (tested with 3.13).

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

### 1. Build the database

```bash
python Database.py
```

This creates `reconciliation.db`. The database is generated and git-ignored, so run this step after cloning and before the tests.

### 2. Run validation or reconciliation from the command line (optional)

```bash
python validation.py
python reconciliation.py
```

### 3. Start the API

```bash
uvicorn api:app
```

Interactive API docs are at <http://127.0.0.1:8000/docs>.

| Endpoint | Description |
|---|---|
| `GET /health` | Returns `200` when the database is available, `503` if it is missing. |
| `GET /validation` | Validation results for both tables, with each failure's invoice ID, field and reason. |
| `POST /reconcile` | Validates the data, then reconciles. Returns `422` if validation fails, `409` if snapshot dates or currencies differ, `503` on database errors. |

### 4. Start the dashboard

In a second terminal, with the API running:

```bash
streamlit run app.py
```

The dashboard opens at <http://localhost:8501>. Select **Run Reconciliation** to load the results.

### 5. Run the tests

```bash
python -m pytest -v
```

## Results on the synthetic dataset

| | SurePoint | Aderant |
|---|---|---|
| Records | 150 | 151 |
| Unique invoice IDs | 150 | 149 |

**137 invoices match exactly. 15 invoice IDs have discrepancies:**

| Issue type | Invoices |
|---|---|
| Missing invoice | 3 |
| Payment amount mismatch | 3 |
| Billable hours mismatch | 2 |
| Duplicate invoice | 2 |
| Extra invoice | 2 |
| Hourly rate mismatch | 2 |
| Client/matter mapping mismatch | 1 |

Aggregate variance (Aderant − SurePoint): invoice amount −$7,812.00, amount paid −$21,810.00, outstanding balance +$13,998.00. Raw totals include duplicate rows. Hourly rate is excluded from totals because it is a rate, not an amount.

## Test results

```
52 passed
```

The suite covers:
- record counts, matched invoices and discrepancy counts by type
- the exact affected invoice IDs, and every changed field with its source and target values
- financial totals and variances
- duplicate handling, and that identical datasets produce zero discrepancies
- validation catching intentionally invalid records
- every API endpoint and its error status codes
- that the database is never modified

Edge-case tests use temporary SQLite databases, so the original data is never touched.
