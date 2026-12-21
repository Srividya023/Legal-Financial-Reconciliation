"""Shared helpers for building throwaway test databases."""

import sqlite3

import Database


def build_database(db_path, source_df, target_df):
    """Create a temporary database with the same schema as the real one."""
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            for table_name, df in [("surepoint", source_df), ("aderant", target_df)]:
                Database.create_table(conn, table_name)
                Database.insert_rows(conn, table_name, df)
    finally:
        conn.close()
    return db_path
