"""Idempotent additive schema migration for VidhanAI Phase 5.

Safely adds nullable parliamentary source, bill version, ingestion run,
and ambiguous-match review columns/tables without modifying or deleting
existing records.

Usage:
    python scripts/maintenance/migrate_phase5_schema.py [--db PATH]
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys

DEFAULT_DB_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "instance", "regulation_alert.db"
)

BILLS_NEW_COLUMNS = [
    ("bill_number", "VARCHAR(50)"),
    ("bill_year", "INTEGER"),
    ("house", "VARCHAR(50)"),
    ("bill_category", "VARCHAR(100)"),
    ("bill_type", "VARCHAR(50)"),
    ("introduced_by", "VARCHAR(200)"),
    ("assented_date", "DATETIME"),
    ("act_number", "VARCHAR(50)"),
    ("source_name", "VARCHAR(100)"),
    ("official_source_url", "VARCHAR(500)"),
    ("official_status", "VARCHAR(100)"),
    ("prs_status", "VARCHAR(100)"),
]

BILL_VERSIONS_NEW_COLUMNS = [
    ("source_name", "VARCHAR(100)"),
    ("source_url", "VARCHAR(500)"),
    ("pdf_url", "VARCHAR(500)"),
    ("document_stage", "VARCHAR(50)"),
    ("content_hash", "VARCHAR(64)"),
    ("is_official_amendment", "BOOLEAN DEFAULT 0"),
    ("verification_status", "VARCHAR(50) DEFAULT 'baseline'"),
    ("diff_payload", "JSON"),
]

CREATE_INGESTION_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS ingestion_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source VARCHAR(100) NOT NULL,
    trigger_type VARCHAR(50) DEFAULT 'manual',
    started_at DATETIME,
    finished_at DATETIME,
    status VARCHAR(50) DEFAULT 'running',
    bills_checked INTEGER DEFAULT 0,
    bills_created INTEGER DEFAULT 0,
    bills_updated INTEGER DEFAULT 0,
    versions_created INTEGER DEFAULT 0,
    ambiguous_matches INTEGER DEFAULT 0,
    errors_json JSON,
    details_json JSON
)
"""

CREATE_BILL_MATCH_REVIEWS_SQL = """
CREATE TABLE IF NOT EXISTS bill_match_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_name VARCHAR(100) NOT NULL,
    external_bill_number VARCHAR(50),
    external_bill_year INTEGER,
    external_house VARCHAR(50),
    external_title VARCHAR(500) NOT NULL,
    external_url VARCHAR(500),
    candidate_bill_id INTEGER REFERENCES bills(id),
    match_reason VARCHAR(500),
    status VARCHAR(50) DEFAULT 'pending',
    raw_payload JSON,
    created_at DATETIME,
    resolved_at DATETIME
)
"""

INDEX_STATEMENTS = [
    "CREATE INDEX IF NOT EXISTS ix_bills_bill_number ON bills (bill_number)",
    "CREATE INDEX IF NOT EXISTS ix_bills_bill_year ON bills (bill_year)",
    "CREATE INDEX IF NOT EXISTS ix_bills_house ON bills (house)",
    "CREATE INDEX IF NOT EXISTS ix_bill_versions_content_hash ON bill_versions (content_hash)",
    "CREATE INDEX IF NOT EXISTS ix_ingestion_runs_source ON ingestion_runs (source)",
    "CREATE INDEX IF NOT EXISTS ix_ingestion_runs_started_at ON ingestion_runs (started_at)",
    "CREATE INDEX IF NOT EXISTS ix_ingestion_runs_status ON ingestion_runs (status)",
    "CREATE INDEX IF NOT EXISTS ix_bill_match_reviews_candidate_bill_id ON bill_match_reviews (candidate_bill_id)",
    "CREATE INDEX IF NOT EXISTS ix_bill_match_reviews_status ON bill_match_reviews (status)",
    "CREATE INDEX IF NOT EXISTS ix_bill_match_reviews_created_at ON bill_match_reviews (created_at)",
]


def _get_existing_columns(cur: sqlite3.Cursor, table_name: str) -> set[str]:
    cur.execute(f"PRAGMA table_info({table_name})")
    return {row[1] for row in cur.fetchall()}


def migrate_database(db_path: str) -> dict:
    """Apply additive Phase 5 schema migrations idempotently."""
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"Database not found at {db_path}")

    conn = sqlite3.connect(db_path, timeout=30)
    try:
        cur = conn.cursor()
        added_columns = []

        existing_bill_cols = _get_existing_columns(cur, "bills")
        for col_name, col_type in BILLS_NEW_COLUMNS:
            if col_name not in existing_bill_cols:
                cur.execute(f"ALTER TABLE bills ADD COLUMN {col_name} {col_type}")
                added_columns.append(f"bills.{col_name}")

        existing_version_cols = _get_existing_columns(cur, "bill_versions")
        for col_name, col_type in BILL_VERSIONS_NEW_COLUMNS:
            if col_name not in existing_version_cols:
                cur.execute(f"ALTER TABLE bill_versions ADD COLUMN {col_name} {col_type}")
                added_columns.append(f"bill_versions.{col_name}")

        cur.execute(CREATE_INGESTION_RUNS_SQL)
        cur.execute(CREATE_BILL_MATCH_REVIEWS_SQL)

        for stmt in INDEX_STATEMENTS:
            cur.execute(stmt)

        conn.commit()

        ic = cur.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {
            t: cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in (
                "bills",
                "bill_contents",
                "bill_versions",
                "users",
                "user_subscriptions",
                "bill_notifications",
                "ingestion_runs",
                "bill_match_reviews",
            )
        }
        return {
            "db_path": db_path,
            "added_columns": added_columns,
            "integrity_check": ic,
            "row_counts": counts,
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="VidhanAI Phase 5 additive DB migration")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to SQLite database")
    args = parser.parse_args()

    result = migrate_database(args.db)
    print("MIGRATION_RESULT:", result)
    return 0 if result["integrity_check"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
