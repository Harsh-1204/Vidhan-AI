"""Safe, transactional, one-time SQLite -> PostgreSQL migration for VidhanAI.

Safeguards:
    - Does NOT import app.py (so importing this module never triggers db.create_all()).
    - Always opens the SQLite source snapshot in read-only mode (mode=ro).
    - Rejects known stale backup filenames (e.g. pre_step8_10).
    - Unconditionally refuses to write into any target database containing
      existing rows (no --allow-non-empty override).
    - --dry-run is strictly read-only on the target: never calls create_all(),
      never executes DDL/DML/setval, uses SET TRANSACTION READ ONLY on
      PostgreSQL, and reports missing tables plus any non-empty tables.
    - Never prints or logs DATABASE_URI or credentials (errors are redacted).
    - Runs schema creation, inserts, sequence resets, exact full primary-key
      set checks, dynamic foreign-key checks across ALL relationships, canonical
      record checks, and content SHA-256 spot checks in ONE transaction.
    - Closes all SQLite and SQLAlchemy connections in finally blocks.

Usage (from backend/, with DATABASE_URI set in the environment):
    python scripts/setup/migrate_sqlite_to_postgres.py --snapshot /path/to/fresh_snapshot.db --dry-run
    python scripts/setup/migrate_sqlite_to_postgres.py --snapshot /path/to/fresh_snapshot.db
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, Engine

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from models import db  # noqa: E402

# FK-safe insertion order covering all 13 VidhanAI tables.
TABLE_ORDER = [
    "users",
    "bills",
    "bill_contents",
    "bill_versions",
    "bill_summaries",
    "search_history",
    "search_analytics",
    "user_favorites",
    "user_reading_history",
    "user_subscriptions",
    "bill_notifications",
    "ingestion_runs",
    "bill_match_reviews",
]

CANONICAL_PRESENT = (50, 8, 30, 48, 49)
DELETED_DUPLICATES_ABSENT = (110, 103, 105, 111, 112)
HASH_CHECK_BILL_IDS = (50, 8, 119)

_CRED_URL_RE = re.compile(r"(postgres(?:ql)?(?:\+\w+)?://)([^/\s:@]+):([^@\s/]+)@", re.IGNORECASE)


def _normalize_pg_uri(uri: str) -> str:
    u = (uri or "").strip()
    if u.startswith("postgres://"):
        u = "postgresql://" + u[len("postgres://"):]
    return u


def _redact_text(msg: str, uri: str = "") -> str:
    """Redact credentials and raw connection URIs from error strings."""
    cleaned = str(msg)
    if uri:
        cleaned = cleaned.replace(uri, "[REDACTED_DATABASE_URI]")
        try:
            parts = urlsplit(uri)
            if parts.password:
                cleaned = cleaned.replace(parts.password, "***")
            if parts.username:
                cleaned = cleaned.replace(f"{parts.username}:", "***:")
        except Exception:
            pass
    cleaned = _CRED_URL_RE.sub(r"\1***:***@", cleaned)
    return cleaned


def _quote_ident(name: str, conn: Connection | None = None) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    if conn is not None:
        return conn.dialect.identifier_preparer.quote(name)
    return f'"{name}"'


def create_readonly_snapshot(active_db_path: Path, snapshot_path: Path) -> None:
    """Create a fresh consistent online SQLite snapshot without touching source data."""
    if not active_db_path.exists():
        raise FileNotFoundError(f"Active SQLite database not found: {active_db_path}")
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{active_db_path}?mode=ro", uri=True)
    dst: sqlite3.Connection | None = None
    try:
        dst = sqlite3.connect(str(snapshot_path))
        with dst:
            src.backup(dst)
        ic = [r[0] for r in dst.execute("PRAGMA integrity_check").fetchall()]
        if ic != ["ok"]:
            raise RuntimeError(f"Snapshot integrity_check failed: {ic}")
        fk = dst.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            raise RuntimeError(f"Snapshot foreign_key_check failed: {len(fk)} violation(s)")
    finally:
        if dst is not None:
            dst.close()
        src.close()


def _coerce_value(val: Any, col_type: str) -> Any:
    if val is None:
        return None
    t = col_type.upper()
    if "BOOL" in t:
        return bool(val)
    if "JSON" in t and isinstance(val, str):
        return json.loads(val)
    if "DATETIME" in t or "TIMESTAMP" in t:
        if isinstance(val, str):
            return datetime.fromisoformat(val.replace("Z", "+00:00")).replace(tzinfo=None)
    elif "DATE" in t:
        if isinstance(val, str):
            return date.fromisoformat(val[:10])
    return val


def _assert_metadata_matches_table_order() -> None:
    model_tables = set(db.metadata.tables.keys())
    expected_tables = set(TABLE_ORDER)
    if model_tables != expected_tables:
        missing = sorted(model_tables - expected_tables)
        extra = sorted(expected_tables - model_tables)
        raise RuntimeError(
            f"TABLE_ORDER out of sync with SQLAlchemy models (missing={missing}, extra={extra})."
        )


def _verify_source_integrity(s_cur: sqlite3.Cursor) -> dict[str, int]:
    ic = [r[0] for r in s_cur.execute("PRAGMA integrity_check").fetchall()]
    if ic != ["ok"]:
        raise RuntimeError(f"Source SQLite integrity_check failed: {ic}")
    fk = s_cur.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise RuntimeError(f"Source SQLite foreign_key_check failed: {len(fk)} violation(s)")
    existing_src_tables = {
        r[0]
        for r in s_cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    missing_src = [t for t in TABLE_ORDER if t not in existing_src_tables]
    if missing_src:
        raise RuntimeError(f"Source SQLite snapshot missing expected tables: {missing_src}")

    src_counts: dict[str, int] = {}
    for tbl in TABLE_ORDER:
        q_tbl = _quote_ident(tbl)
        src_counts[tbl] = int(s_cur.execute(f"SELECT COUNT(*) FROM {q_tbl}").fetchone()[0])
    return src_counts


def _inspect_target_schema(conn: Connection) -> dict[str, Any]:
    """Read-only inspection of target tables and row counts (never creates/modifies tables)."""
    inspector = inspect(conn)
    existing_tables = set(inspector.get_table_names())
    missing_tables = [t for t in TABLE_ORDER if t not in existing_tables]
    table_counts: dict[str, int] = {}
    non_empty_tables: dict[str, int] = {}
    for tbl in TABLE_ORDER:
        if tbl in existing_tables:
            q_tbl = _quote_ident(tbl, conn)
            cnt = int(conn.execute(text(f"SELECT COUNT(*) FROM {q_tbl}")).scalar_one())
            table_counts[tbl] = cnt
            if cnt > 0:
                non_empty_tables[tbl] = cnt
    return {
        "existing_tables": sorted(t for t in TABLE_ORDER if t in existing_tables),
        "missing_tables": missing_tables,
        "schema_ready": len(missing_tables) == 0,
        "table_counts": table_counts,
        "non_empty_tables": non_empty_tables,
    }


def _collect_all_foreign_keys(conn: Connection) -> list[tuple[str, tuple[str, ...], str, tuple[str, ...]]]:
    """Dynamically gather every FK constraint from SQLAlchemy metadata AND target DB inspector."""
    relationships: set[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = set()

    # 1. All ORM/metadata-declared foreign keys across every table in TABLE_ORDER
    for tbl in TABLE_ORDER:
        meta_table = db.metadata.tables[tbl]
        grouped: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for fk in meta_table.foreign_keys:
            parent_tbl = fk.column.table.name
            key = (fk.constraint.name or f"{tbl}_{fk.parent.name}_{parent_tbl}", parent_tbl)
            grouped.setdefault(key, []).append((fk.parent.name, fk.column.name))
        for (_cname, parent_tbl), col_pairs in grouped.items():
            col_pairs.sort()
            child_cols = tuple(c for c, _ in col_pairs)
            parent_cols = tuple(p for _, p in col_pairs)
            relationships.add((tbl, child_cols, parent_tbl, parent_cols))

    # 2. All foreign keys registered in the target database catalog
    inspector = inspect(conn)
    existing = set(inspector.get_table_names())
    for tbl in TABLE_ORDER:
        if tbl not in existing:
            continue
        for fk_info in inspector.get_foreign_keys(tbl):
            parent_tbl = fk_info.get("referred_table")
            child_cols = tuple(fk_info.get("constrained_columns") or ())
            parent_cols = tuple(fk_info.get("referred_columns") or ())
            if parent_tbl and child_cols and len(child_cols) == len(parent_cols):
                relationships.add((tbl, child_cols, parent_tbl, parent_cols))

    return sorted(relationships)


def _verify_all_foreign_keys(conn: Connection) -> list[dict[str, Any]]:
    """Verify every discovered FK relationship has zero orphan rows (null-safe NOT EXISTS)."""
    existing = set(inspect(conn).get_table_names())
    verified: list[dict[str, Any]] = []
    for child_tbl, child_cols, parent_tbl, parent_cols in _collect_all_foreign_keys(conn):
        if child_tbl not in existing or parent_tbl not in existing:
            raise RuntimeError(
                f"Cannot verify FK {child_tbl}{child_cols} -> {parent_tbl}{parent_cols}: table missing on target."
            )
        q_child = _quote_ident(child_tbl, conn)
        q_parent = _quote_ident(parent_tbl, conn)
        not_null_clause = " AND ".join(
            f"c.{_quote_ident(cc, conn)} IS NOT NULL" for cc in child_cols
        )
        join_clause = " AND ".join(
            f"p.{_quote_ident(pc, conn)} = c.{_quote_ident(cc, conn)}"
            for cc, pc in zip(child_cols, parent_cols)
        )
        sql = (
            f"SELECT COUNT(*) FROM {q_child} c "
            f"WHERE {not_null_clause} "
            f"AND NOT EXISTS (SELECT 1 FROM {q_parent} p WHERE {join_clause})"
        )
        orphans = int(conn.execute(text(sql)).scalar_one())
        if orphans != 0:
            raise RuntimeError(
                f"FK orphan detected: {child_tbl}({','.join(child_cols)}) -> "
                f"{parent_tbl}({','.join(parent_cols)}) has {orphans} orphan row(s)."
            )
        verified.append({
            "child": child_tbl,
            "child_columns": list(child_cols),
            "parent": parent_tbl,
            "parent_columns": list(parent_cols),
            "orphans": 0,
        })
    return verified


def _verify_complete_pk_sets(
    s_cur: sqlite3.Cursor,
    target_conn: Connection,
    tbl: str,
    pk_cols: list[str],
) -> dict[str, Any]:
    """Compare the COMPLETE set of primary keys (and duplicate-freedom) between source and target."""
    if not pk_cols:
        raise RuntimeError(f"Table {tbl} has no primary key columns defined.")

    src_q_tbl = _quote_ident(tbl)
    src_q_cols = ", ".join(_quote_ident(c) for c in pk_cols)
    src_rows = [tuple(r) for r in s_cur.execute(f"SELECT {src_q_cols} FROM {src_q_tbl}").fetchall()]
    src_set = set(src_rows)
    if len(src_rows) != len(src_set):
        raise RuntimeError(f"Duplicate primary keys detected in source table {tbl}.")

    dst_q_tbl = _quote_ident(tbl, target_conn)
    dst_q_cols = ", ".join(_quote_ident(c, target_conn) for c in pk_cols)
    dst_rows = [
        tuple(r)
        for r in target_conn.execute(text(f"SELECT {dst_q_cols} FROM {dst_q_tbl}")).fetchall()
    ]
    dst_set = set(dst_rows)
    if len(dst_rows) != len(dst_set):
        raise RuntimeError(f"Duplicate primary keys detected in target table {tbl}.")

    if src_set != dst_set:
        missing = sorted(src_set - dst_set)[:10]
        extra = sorted(dst_set - src_set)[:10]
        raise RuntimeError(
            f"Primary-key set mismatch on {tbl}: "
            f"src_count={len(src_set)}, dst_count={len(dst_set)}, "
            f"missing_sample={missing}, extra_sample={extra}"
        )

    return {
        "rows": len(dst_set),
        "pk_columns": pk_cols,
        "pk_set_exact_match": True,
    }


def _reset_pg_sequence(target_conn: Connection, tbl: str, pk_cols: list[str]) -> str | None:
    """Synchronize PostgreSQL SERIAL/IDENTITY sequence after preserving explicit integer PKs."""
    if target_conn.dialect.name != "postgresql" or pk_cols != ["id"]:
        return None
    seq_name = target_conn.execute(
        text("SELECT pg_get_serial_sequence(:tbl, 'id')"),
        {"tbl": tbl},
    ).scalar_one_or_none()
    if not seq_name:
        raise RuntimeError(f"Could not determine PostgreSQL sequence for {tbl}.id")
    q_tbl = _quote_ident(tbl, target_conn)
    target_conn.execute(
        text(
            f"SELECT setval(:seq, COALESCE((SELECT MAX(id) FROM {q_tbl}), 1), "
            f"(SELECT MAX(id) IS NOT NULL FROM {q_tbl}))"
        ),
        {"seq": seq_name},
    )
    return str(seq_name)


def _run_migration_with_engine(
    snapshot_path: Path,
    engine: Engine,
    *,
    dry_run: bool = False,
    canonical_present: tuple[int, ...] = CANONICAL_PRESENT,
    deleted_absent: tuple[int, ...] = DELETED_DUPLICATES_ABSENT,
    hash_check_ids: tuple[int, ...] = HASH_CHECK_BILL_IDS,
) -> dict[str, Any]:
    """Core transactional migration / read-only dry-run logic."""
    _assert_metadata_matches_table_order()

    s_conn = sqlite3.connect(f"file:{snapshot_path}?mode=ro", uri=True)
    s_conn.row_factory = sqlite3.Row
    target_conn: Connection | None = None
    trans = None
    try:
        s_cur = s_conn.cursor()
        src_counts = _verify_source_integrity(s_cur)

        report: dict[str, Any] = {
            "dry_run": dry_run,
            "tables": {},
            "foreign_keys_verified": [],
            "schema": {},
        }

        if dry_run:
            target_conn = engine.connect()
            trans = target_conn.begin()
            if target_conn.dialect.name == "postgresql":
                target_conn.execute(text("SET TRANSACTION READ ONLY"))
            schema_info = _inspect_target_schema(target_conn)
            report["schema"] = schema_info
            for tbl in TABLE_ORDER:
                report["tables"][tbl] = {
                    "source_rows": src_counts[tbl],
                    "target_exists": tbl not in schema_info["missing_tables"],
                    "target_rows": schema_info["table_counts"].get(tbl),
                }
            # Read-only check: do not create/modify tables, do not throw solely for missing schema in dry-run
            report["target_is_empty"] = len(schema_info["non_empty_tables"]) == 0
            report["ready_to_migrate"] = len(schema_info["non_empty_tables"]) == 0
            if schema_info["non_empty_tables"]:
                report["blocker"] = (
                    f"Target database is NOT empty ({schema_info['non_empty_tables']}). "
                    "Migration would be refused."
                )
            trans.rollback()
            trans = None
            return report

        # Non-dry-run: single atomic transaction covering emptiness check, DDL, data, sequences, and ALL checks.
        target_conn = engine.connect()
        trans = target_conn.begin()

        # Check pre-existing tables for rows BEFORE running any DDL.
        pre_schema = _inspect_target_schema(target_conn)
        if pre_schema["non_empty_tables"]:
            raise RuntimeError(
                f"Target database is NOT empty ({pre_schema['non_empty_tables']}). "
                "Migration unconditionally refuses to write into a database with existing records."
            )

        # Create missing schema inside the same transaction (transactional DDL on PostgreSQL).
        db.metadata.create_all(bind=target_conn)
        post_schema = _inspect_target_schema(target_conn)
        if post_schema["missing_tables"]:
            raise RuntimeError(f"Target database missing tables after create_all: {post_schema['missing_tables']}")
        if post_schema["non_empty_tables"]:
            raise RuntimeError(
                f"Target database is NOT empty ({post_schema['non_empty_tables']}). Aborting."
            )
        report["schema"] = post_schema

        # Copy all 13 tables in FK-safe order preserving exact PKs.
        for tbl in TABLE_ORDER:
            meta_table = db.metadata.tables[tbl]
            pk_cols = [c.name for c in meta_table.primary_key.columns]
            src_cols_info = s_cur.execute(f"PRAGMA table_info({_quote_ident(tbl)})").fetchall()
            src_cols = [c[1] for c in src_cols_info]
            target_cols = {c.name: str(c.type) for c in meta_table.columns}
            common_cols = [c for c in src_cols if c in target_cols]

            order_cols = ", ".join(_quote_ident(c) for c in pk_cols) if pk_cols else _quote_ident(common_cols[0])
            sel_cols = ", ".join(_quote_ident(c) for c in common_cols)
            rows = s_cur.execute(
                f"SELECT {sel_cols} FROM {_quote_ident(tbl)} ORDER BY {order_cols}"
            ).fetchall()

            if rows:
                payload = [
                    {c: _coerce_value(r[c], target_cols[c]) for c in common_cols}
                    for r in rows
                ]
                target_conn.execute(meta_table.insert(), payload)

            seq_name = _reset_pg_sequence(target_conn, tbl, pk_cols)
            pk_report = _verify_complete_pk_sets(s_cur, target_conn, tbl, pk_cols)
            if seq_name:
                pk_report["sequence_reset"] = seq_name
            report["tables"][tbl] = pk_report

        # Dynamically verify ALL foreign keys (metadata + target DB catalog).
        report["foreign_keys_verified"] = _verify_all_foreign_keys(target_conn)

        # Verify canonical IDs present and deleted duplicates absent.
        q_bills = _quote_ident("bills", target_conn)
        for cid in canonical_present:
            cnt = int(
                target_conn.execute(
                    text(f"SELECT COUNT(*) FROM {q_bills} WHERE id = :id"), {"id": cid}
                ).scalar_one()
            )
            if cnt != 1:
                raise RuntimeError(f"Canonical bill ID {cid} missing or duplicated in target (count={cnt}).")
        for did in deleted_absent:
            cnt = int(
                target_conn.execute(
                    text(f"SELECT COUNT(*) FROM {q_bills} WHERE id = :id"), {"id": did}
                ).scalar_one()
            )
            if cnt != 0:
                raise RuntimeError(f"Deleted duplicate bill ID {did} unexpectedly present in target (count={cnt}).")

        # Verify bill_contents full_text SHA-256 spot checks.
        q_bc = _quote_ident("bill_contents", target_conn)
        for bid in hash_check_ids:
            srow = s_cur.execute(
                'SELECT "full_text" FROM "bill_contents" WHERE "bill_id" = ?', (bid,)
            ).fetchone()
            if srow is None:
                raise RuntimeError(f"Source bill_contents row missing for bill_id={bid}.")
            dtxt = target_conn.execute(
                text(f"SELECT {_quote_ident('full_text', target_conn)} FROM {q_bc} WHERE {_quote_ident('bill_id', target_conn)} = :id"),
                {"id": bid},
            ).scalar_one()
            sh = hashlib.sha256((srow[0] or "").encode("utf-8")).hexdigest()
            dh = hashlib.sha256((dtxt or "").encode("utf-8")).hexdigest()
            if sh != dh:
                raise RuntimeError(f"bill_contents SHA-256 mismatch on bill_id={bid}.")

        trans.commit()
        trans = None
        return report
    except Exception:
        if trans is not None and trans.is_active:
            trans.rollback()
        raise
    finally:
        if target_conn is not None:
            target_conn.close()
        s_conn.close()


def migrate(snapshot_path: Path, target_uri: str, *, dry_run: bool = False) -> dict[str, Any]:
    pg_uri = _normalize_pg_uri(target_uri)
    if not pg_uri.startswith("postgresql"):
        raise ValueError("Target DATABASE_URI must be a PostgreSQL URL (postgresql://...).")
    if "pre_step8_10" in snapshot_path.name.lower():
        raise ValueError("Refusing to migrate from stale pre_step8_10 backup snapshot.")
    if not snapshot_path.exists():
        raise FileNotFoundError(f"Snapshot not found: {snapshot_path}")

    engine: Engine | None = None
    try:
        engine = create_engine(pg_uri, pool_pre_ping=True)
        return _run_migration_with_engine(snapshot_path, engine, dry_run=dry_run)
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        raise type(exc)(_redact_text(str(exc), pg_uri)) from None
    except Exception as exc:
        raise RuntimeError(_redact_text(str(exc), pg_uri)) from None
    finally:
        if engine is not None:
            engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Safe transactional one-time SQLite -> PostgreSQL migration (no credentials logged)."
    )
    parser.add_argument("--snapshot", type=Path, required=True, help="Path to fresh SQLite online backup snapshot.")
    parser.add_argument(
        "--create-snapshot-from",
        type=Path,
        default=None,
        help="Optional active SQLite DB to snapshot read-only first.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Strictly read-only target inspection (never creates or modifies tables or rows).",
    )
    args = parser.parse_args()

    target_uri = os.environ.get("DATABASE_URI", "").strip()
    if not target_uri:
        raise SystemExit("DATABASE_URI environment variable is required (never pass credentials as CLI args).")

    if args.create_snapshot_from:
        create_readonly_snapshot(args.create_snapshot_from, args.snapshot)

    try:
        rep = migrate(args.snapshot, target_uri, dry_run=args.dry_run)
    except Exception as exc:
        raise SystemExit(f"MIGRATION_FAILED: {_redact_text(str(exc), target_uri)}") from None

    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
