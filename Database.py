import sqlite3
from decimal import Decimal
from pathlib import Path

import pandas as pd

# Project folder and database location
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "Data"
DB_PATH = BASE_DIR / "reconciliation.db"

# Source CSV file for each table
DATASETS = {
    "surepoint": "SUREPOINT - surepoint.csv.csv",
    "aderant": "ADERANT - aderant.csv.csv",
}

# Monetary columns, stored as integer cents
MONEY_COLUMNS = [
    "hourly_rate",
    "recorded_fees",
    "write_down",
    "disbursements",
    "invoice_amount",
    "amount_paid",
    "outstanding_balance",
]

# Columns included in aggregate financial totals.
# hourly_rate is a rate, not an amount, so summing it is meaningless.
TOTAL_COLUMNS = [c for c in MONEY_COLUMNS if c != "hourly_rate"]

# Billable hours, stored as integer tenths of an hour
HOURS_COLUMN = "billable_hours"

# invoice_id is deliberately NOT unique, so duplicate invoices are preserved.
# row_id is a surrogate key that keeps every CSV row distinct.
TABLE_SCHEMA = """
    row_id              INTEGER PRIMARY KEY,
    snapshot_date       TEXT NOT NULL,
    invoice_id          TEXT NOT NULL,
    invoice_date        TEXT NOT NULL,
    due_date            TEXT NOT NULL,
    client_id           TEXT NOT NULL,
    client_name         TEXT NOT NULL,
    matter_id           TEXT NOT NULL,
    matter_name         TEXT NOT NULL,
    practice_group      TEXT NOT NULL,
    timekeeper_id       TEXT NOT NULL,
    timekeeper_name     TEXT NOT NULL,
    billable_hours      INTEGER NOT NULL,
    hourly_rate         INTEGER NOT NULL,
    recorded_fees       INTEGER NOT NULL,
    write_down          INTEGER NOT NULL,
    disbursements       INTEGER NOT NULL,
    invoice_amount      INTEGER NOT NULL,
    amount_paid         INTEGER NOT NULL,
    outstanding_balance INTEGER NOT NULL,
    payment_status      TEXT NOT NULL,
    currency            TEXT NOT NULL
"""


def to_scaled_int(value, scale):
    """Convert a decimal string to an exact integer, e.g. '12.5' x 100 -> 1250."""
    scaled = Decimal(value) * scale
    if scaled != scaled.to_integral_value():
        raise ValueError(f"Value {value!r} has too many decimal places")
    return int(scaled)


def to_cents(value):
    return to_scaled_int(value, 100)


def to_tenths(value):
    return to_scaled_int(value, 10)


def read_csv(file_name):
    """Read a CSV as text and convert numeric columns to exact integers."""
    # Read as strings so values never pass through floating point
    df = pd.read_csv(DATA_DIR / file_name, dtype=str, keep_default_na=False)

    for column in MONEY_COLUMNS:
        df[column] = df[column].apply(to_cents)
    df[HOURS_COLUMN] = df[HOURS_COLUMN].apply(to_tenths)

    return df


def create_table(conn, table_name):
    """Drop and recreate the table so each run starts clean."""
    conn.execute(f"DROP TABLE IF EXISTS {table_name}")
    conn.execute(f"CREATE TABLE {table_name} ({TABLE_SCHEMA})")


def insert_rows(conn, table_name, df):
    """Insert all DataFrame rows with a single executemany call."""
    columns = ", ".join(df.columns)
    placeholders = ", ".join("?" for _ in df.columns)
    # astype(object) turns NumPy integers into plain Python ints for sqlite3
    rows = df.astype(object).itertuples(index=False, name=None)
    conn.executemany(
        f"INSERT INTO {table_name} ({columns}) VALUES ({placeholders})", rows
    )


def load_dataset(conn, table_name, file_name):
    df = read_csv(file_name)
    create_table(conn, table_name)
    insert_rows(conn, table_name, df)
    return len(df)


def print_summary(conn, table_name):
    """Print row count and totals, converted back to dollars and hours."""
    sums = ", ".join(f"SUM({c})" for c in [HOURS_COLUMN] + TOTAL_COLUMNS)
    row = conn.execute(f"SELECT COUNT(*), {sums} FROM {table_name}").fetchone()
    count, hours, *money = row

    print(f"\n{table_name}: {count} rows")
    print(f"  {HOURS_COLUMN:<20} {Decimal(hours) / 10:>14}")
    for column, cents in zip(TOTAL_COLUMNS, money):
        print(f"  {column:<20} {Decimal(cents) / 100:>14.2f}")


def initialize_database():
    # isolation_level=None disables sqlite3's implicit transactions,
    # so the BEGIN/COMMIT below covers the DROP/CREATE statements too
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    try:
        # One transaction: either both tables load or nothing changes
        conn.execute("BEGIN")
        try:
            for table_name, file_name in DATASETS.items():
                load_dataset(conn, table_name, file_name)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        for table_name in DATASETS:
            print_summary(conn, table_name)
    finally:
        conn.close()


if __name__ == "__main__":
    initialize_database()
