"""Automated tests for backend/scripts/setup/migrate_sqlite_to_postgres.py.

All tests run strictly against isolated temporary SQLite databases and never
touch the active instance/regulation_alert.db or instance/chroma_db.
"""
from __future__ import annotations

import pathlib
import sqlite3
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, inspect, text

from models import db
import scripts.setup.migrate_sqlite_to_postgres as mig


def _build_synthetic_snapshot(path: pathlib.Path, *, bill_ids=(50, 8, 30, 48, 49, 119)) -> pathlib.Path:
    """Create a complete synthetic 13-table SQLite snapshot matching VidhanAI models."""
    eng = create_engine(f"sqlite:///{path}")
    try:
        with eng.begin() as conn:
            db.metadata.create_all(bind=conn)
            conn.execute(
                text(
                    "INSERT INTO users (id, email, username, password_hash, full_name, is_active, is_admin) "
                    "VALUES (1, 'test@example.com', 'tester', 'hashed', 'Test User', 1, 1)"
                )
            )
            for bid in bill_ids:
                conn.execute(
                    text(
                        "INSERT INTO bills (id, bill_id, title, ministry, status, url) "
                        "VALUES (:id, :slug, :title, 'Finance', 'Pending', 'https://example.org/bill')"
                    ),
                    {"id": bid, "slug": f"bill-{bid}", "title": f"Test Bill {bid}"},
                )
                conn.execute(
                    text(
                        "INSERT INTO bill_contents (id, bill_id, full_text, sections, paragraphs) "
                        "VALUES (:id, :bid, :txt, '[]', '[]')"
                    ),
                    {"id": bid, "bid": bid, "txt": f"Full text for bill {bid}"},
                )
            conn.execute(
                text(
                    "INSERT INTO bill_versions (id, bill_id, version_number, title, status, full_text) "
                    "VALUES (10, 50, 1, 'Test Bill 50', 'Pending', 'Version 1 text')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO user_subscriptions (id, email, specific_bills, keywords, ministries, is_active, email_frequency) "
                    "VALUES (1, 'test@example.com', '[50]', '[]', '[]', 1, 'instant')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO bill_notifications (id, subscription_id, bill_id, notification_type, delivery_status, email_sent, retry_count) "
                    "VALUES (1, 1, 50, 'welcome', 'pending', 0, 0)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO search_history (id, user_id, keyword, results_count) "
                    "VALUES (1, NULL, 'anonymous-search', 1), (2, 1, 'user-search', 2)"
                )
            )
    finally:
        eng.dispose()
    return path


def test_import_does_not_load_app_or_chromadb():
    """Fresh subprocess import must never trigger app.py or import chromadb/torch/crewai."""
    code = (
        "import sys, pathlib; "
        "sys.path.insert(0, str(pathlib.Path('.').resolve())); "
        "import scripts.setup.migrate_sqlite_to_postgres; "
        "bad = [m for m in ('app', 'chromadb', 'torch', 'sentence_transformers', 'crewai') if m in sys.modules]; "
        "assert not bad, f'Unexpected imports: {bad}'; "
        "print('CLEAN_IMPORT_OK')"
    )
    backend_dir = pathlib.Path(__file__).resolve().parents[1]
    proc = subprocess.run([sys.executable, "-c", code], cwd=backend_dir, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "CLEAN_IMPORT_OK" in proc.stdout


def test_allow_non_empty_flag_removed():
    backend_dir = pathlib.Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "scripts/setup/migrate_sqlite_to_postgres.py", "--snapshot", "x.db", "--allow-non-empty"],
        cwd=backend_dir,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "unrecognized arguments: --allow-non-empty" in proc.stderr


def test_exact_primary_key_set_mismatch_detection(tmp_path):
    snap = _build_synthetic_snapshot(tmp_path / "src.db")
    dst = tmp_path / "dst.db"
    eng = create_engine(f"sqlite:///{dst}")
    try:
        with eng.begin() as conn:
            conn.execute(text('CREATE TABLE "users" (id INTEGER PRIMARY KEY)'))
            # Same row count (1) as source, but different PK (999 != 1).
            conn.execute(text('INSERT INTO "users" (id) VALUES (999)'))
            s_conn = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
            try:
                with pytest.raises(RuntimeError, match="Primary-key set mismatch on users"):
                    mig._verify_complete_pk_sets(s_conn.cursor(), conn, "users", ["id"])
            finally:
                s_conn.close()
    finally:
        eng.dispose()


def test_dynamic_foreign_key_orphan_detection(tmp_path):
    dst = tmp_path / "fk_orphan.db"
    eng = create_engine(f"sqlite:///{dst}")
    try:
        with eng.begin() as conn:
            db.metadata.create_all(bind=conn)
            conn.execute(
                text(
                    "INSERT INTO search_history (id, user_id, keyword, results_count) "
                    "VALUES (1, 999, 'orphan', 0)"
                )
            )
            with pytest.raises(RuntimeError, match=r"search_history\(user_id\) -> users\(id\)"):
                mig._verify_all_foreign_keys(conn)
    finally:
        eng.dispose()


def test_nullable_foreign_key_handling(tmp_path):
    dst = tmp_path / "fk_null.db"
    eng = create_engine(f"sqlite:///{dst}")
    try:
        with eng.begin() as conn:
            db.metadata.create_all(bind=conn)
            conn.execute(
                text(
                    "INSERT INTO search_history (id, user_id, keyword, results_count) "
                    "VALUES (1, NULL, 'anon', 0)"
                )
            )
            verified = mig._verify_all_foreign_keys(conn)
            assert len(verified) == 11
            assert all(item["orphans"] == 0 for item in verified)
    finally:
        eng.dispose()


def test_strictly_read_only_dry_run_on_empty_target(tmp_path):
    snap = _build_synthetic_snapshot(tmp_path / "src.db")
    dst = tmp_path / "dry_empty.db"
    eng = create_engine(f"sqlite:///{dst}")
    try:
        rep = mig._run_migration_with_engine(snap, eng, dry_run=True)
        assert rep["dry_run"] is True
        assert rep["schema"]["schema_ready"] is False
        assert len(rep["schema"]["missing_tables"]) == 13
        assert rep["target_is_empty"] is True
        assert rep["ready_to_migrate"] is True
        with eng.connect() as conn:
            assert inspect(conn).get_table_names() == []
    finally:
        eng.dispose()


def test_non_empty_target_unconditionally_rejected(tmp_path):
    snap = _build_synthetic_snapshot(tmp_path / "src.db")
    dst = tmp_path / "dst.db"
    eng = create_engine(f"sqlite:///{dst}")
    try:
        rep = mig._run_migration_with_engine(snap, eng, dry_run=False)
        assert rep["tables"]["bills"]["rows"] == 6
        assert rep["tables"]["search_history"]["rows"] == 2
        assert len(rep["foreign_keys_verified"]) == 11

        dry_ne = mig._run_migration_with_engine(snap, eng, dry_run=True)
        assert dry_ne["target_is_empty"] is False
        assert dry_ne["ready_to_migrate"] is False
        assert "blocker" in dry_ne

        with pytest.raises(RuntimeError, match="NOT empty"):
            mig._run_migration_with_engine(snap, eng, dry_run=False)
    finally:
        eng.dispose()


def test_transaction_rollback_on_failure(tmp_path):
    snap = _build_synthetic_snapshot(tmp_path / "src.db")
    dst = tmp_path / "rb.db"
    eng = create_engine(f"sqlite:///{dst}")
    try:
        with pytest.raises(RuntimeError, match="999999"):
            mig._run_migration_with_engine(snap, eng, dry_run=False, canonical_present=(999999,))
        with eng.connect() as conn:
            existing = inspect(conn).get_table_names()
            if "bills" in existing:
                assert conn.execute(text("SELECT COUNT(*) FROM bills")).scalar_one() == 0
    finally:
        eng.dispose()


def test_credential_redaction_and_stale_backup_rejection(tmp_path):
    raw_uri = "postgresql://demo_user:VerySecretPw42@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
    redacted = mig._redact_text(f"OperationalError connecting to {raw_uri} password=VerySecretPw42", raw_uri)
    assert "VerySecretPw42" not in redacted
    assert "demo_user" not in redacted
    assert "[REDACTED_DATABASE_URI]" in redacted

    stale = tmp_path / "regulation_alert_pre_step8_10_20261225_215812.db"
    stale.write_bytes(b"placeholder")
    with pytest.raises(ValueError, match="stale pre_step8_10"):
        mig.migrate(stale, raw_uri)

    with pytest.raises(ValueError, match="PostgreSQL URL"):
        mig.migrate(stale, "sqlite:///not_postgres.db")
