"""Reversible regeneration of historical bill_versions diff_payload & changes_summary.

Safety & Reversibility:
    - Defaults to --dry-run (opens SQLite in strict read-only URI mode when dry-running).
    - Never fetches external URLs or alters full_text, sections, content_hash, bills, or ChromaDB.
    - When --apply is explicitly passed, first exports a complete JSON backup of existing
      (id, changes_summary, diff_payload) values and creates an online SQLite backup.
    - Supports --rollback <backup_json> to restore prior snapshots verbatim.

Usage:
    python scripts/maintenance/recompute_version_diffs.py --dry-run
    python scripts/maintenance/recompute_version_diffs.py --apply
    python scripts/maintenance/recompute_version_diffs.py --rollback PATH
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import sys
from typing import Any

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from services.amendment_service import analyze_amendments

DEFAULT_DB_PATH = os.path.join(BACKEND_DIR, "instance", "regulation_alert.db")
DEFAULT_BACKUP_DIR = os.path.join(BACKEND_DIR, "instance", "backups")


def _safe_json_loads(raw: Any) -> dict[str, Any] | None:
    if not raw or raw == "null":
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def compute_proposed_diffs(db_path: str) -> dict[str, Any]:
    """Read stored bill_versions read-only and compute old vs proposed comparison stats."""
    # Strict SQLite read-only mode guarantees zero mutations during dry-run.
    ro_uri = f"file:{os.path.abspath(db_path)}?mode=ro"
    conn = sqlite3.connect(ro_uri, uri=True)
    try:
        cur = conn.cursor()
        ic = cur.execute("PRAGMA integrity_check").fetchone()[0]
        rows = cur.execute(
            """
            SELECT bv.id, bv.bill_id, b.bill_id AS bill_slug, b.title,
                   bv.version_number, bv.change_type, bv.document_stage,
                   bv.is_official_amendment, bv.verification_status,
                   bv.source_name, bv.source_url, bv.pdf_url,
                   bv.full_text, bv.changes_summary, bv.diff_payload
            FROM bill_versions bv
            JOIN bills b ON b.id = bv.bill_id
            ORDER BY bv.bill_id ASC, bv.version_number ASC
            """
        ).fetchall()

        counts = {
            t: cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in (
                "bills",
                "bill_contents",
                "bill_versions",
                "user_subscriptions",
                "bill_notifications",
                "users",
                "ingestion_runs",
                "bill_match_reviews",
            )
        }
    finally:
        conn.close()

    by_bill: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_bill.setdefault(r[1], []).append({
            "id": r[0],
            "bill_pk": r[1],
            "bill_slug": r[2],
            "bill_title": r[3],
            "version_number": r[4],
            "change_type": r[5],
            "document_stage": r[6],
            "is_official_amendment": bool(r[7]),
            "verification_status": r[8],
            "source_name": r[9],
            "source_url": r[10],
            "pdf_url": r[11],
            "full_text": r[12] or "",
            "changes_summary": r[13],
            "diff_payload": _safe_json_loads(r[14]),
        })

    items: list[dict[str, Any]] = []
    unreliable_records: list[dict[str, Any]] = []
    summary_stats = {
        "total_versions": len(rows),
        "baseline_v1_untouched": 0,
        "transition_versions_evaluated": 0,
        "comparable_transitions": 0,
        "unreliable_transitions": 0,
        "prs_vs_statutory_warnings": 0,
        "corrigenda_warnings": 0,
        "low_alignment_warnings": 0,
        "old_total_removed_sections": 0,
        "new_total_removed_sections": 0,
        "old_total_modified_sections": 0,
        "new_total_modified_sections": 0,
        "old_total_facts_delta": 0,
        "new_total_facts_delta": 0,
        "old_total_changes": 0,
        "new_total_changes": 0,
    }

    for _bill_pk, vlist in by_bill.items():
        if len(vlist) < 2:
            summary_stats["baseline_v1_untouched"] += len(vlist)
            continue

        summary_stats["baseline_v1_untouched"] += 1  # v1 stays baseline
        for idx in range(1, len(vlist)):
            prev_v = vlist[idx - 1]
            curr_v = vlist[idx]
            summary_stats["transition_versions_evaluated"] += 1

            stage1 = prev_v["document_stage"] or prev_v["change_type"]
            stage2 = curr_v["document_stage"] or curr_v["change_type"]
            evidence = {
                "source_name": curr_v["source_name"],
                "source_url": curr_v["source_url"],
                "pdf_url": curr_v["pdf_url"],
                "document_stage": stage2,
            }
            analysis = analyze_amendments(
                prev_v["full_text"],
                curr_v["full_text"],
                title_v1=f"v{prev_v['version_number']} ({stage1})",
                title_v2=f"v{curr_v['version_number']} ({stage2})",
                stage_v1=stage1,
                stage_v2=stage2,
                is_official_amendment=curr_v["is_official_amendment"],
                verification_status=curr_v["verification_status"],
                source_evidence=evidence,
                use_llm=False,
            )

            old_dp = curr_v["diff_payload"] or {}
            old_stats = old_dp.get("stats") or {}
            old_changes_cnt = len(old_dp.get("changes") or [])

            new_diff = analysis["diff"]
            new_stats = new_diff.get("stats") or {}
            new_changes_cnt = len(analysis["changes"])
            reliable = bool(analysis.get("comparison_reliable", True))
            warning = analysis.get("alignment_warning")

            summary_stats["old_total_removed_sections"] += int(old_stats.get("removed", 0) or 0)
            summary_stats["new_total_removed_sections"] += int(new_stats.get("removed", 0) or 0)
            summary_stats["old_total_modified_sections"] += int(old_stats.get("modified", 0) or 0)
            summary_stats["new_total_modified_sections"] += int(new_stats.get("modified", 0) or 0)
            summary_stats["old_total_facts_delta"] += int(old_stats.get("facts_added", 0) or 0) + int(old_stats.get("facts_removed", 0) or 0)
            summary_stats["new_total_facts_delta"] += int(new_stats.get("facts_added", 0) or 0) + int(new_stats.get("facts_removed", 0) or 0)
            summary_stats["old_total_changes"] += old_changes_cnt
            summary_stats["new_total_changes"] += new_changes_cnt

            if reliable:
                summary_stats["comparable_transitions"] += 1
            else:
                summary_stats["unreliable_transitions"] += 1
                w_low = (warning or "").lower()
                if "prs narrative summary" in w_low:
                    summary_stats["prs_vs_statutory_warnings"] += 1
                elif "corrigenda" in w_low:
                    summary_stats["corrigenda_warnings"] += 1
                else:
                    summary_stats["low_alignment_warnings"] += 1
                unreliable_records.append({
                    "version_id": curr_v["id"],
                    "bill_slug": curr_v["bill_slug"],
                    "transition": f"v{prev_v['version_number']}({stage1}) -> v{curr_v['version_number']}({stage2})",
                    "warning": warning,
                    "old_stats": old_stats,
                    "old_changes_count": old_changes_cnt,
                    "new_stats": new_stats,
                })

            proposed_payload = {
                "narrative": analysis["narrative"],
                "narrative_model": analysis["narrative_model"],
                "comparison_reliable": reliable,
                "alignment_warning": warning,
                "doc_kind_v1": analysis.get("doc_kind_v1"),
                "doc_kind_v2": analysis.get("doc_kind_v2"),
                "stripped_appendices_v1": analysis.get("stripped_appendices_v1", []),
                "stripped_appendices_v2": analysis.get("stripped_appendices_v2", []),
                "formatting_only_clauses": analysis.get("formatting_only_clauses", 0),
                "stats": new_stats,
                "changes": analysis["changes"],
                "category_deltas": analysis["category_deltas"],
                "source_evidence": evidence,
            }

            items.append({
                "version_id": curr_v["id"],
                "bill_slug": curr_v["bill_slug"],
                "bill_title": curr_v["bill_title"],
                "version_number": curr_v["version_number"],
                "transition": f"v{prev_v['version_number']}({stage1}) -> v{curr_v['version_number']}({stage2})",
                "is_official_amendment": curr_v["is_official_amendment"],
                "verification_status": curr_v["verification_status"],
                "comparison_reliable": reliable,
                "alignment_warning": warning,
                "stripped_appendices_v1": analysis.get("stripped_appendices_v1", []),
                "formatting_only_clauses": analysis.get("formatting_only_clauses", 0),
                "old_stats": old_stats,
                "old_changes_count": old_changes_cnt,
                "new_stats": new_stats,
                "new_changes_count": new_changes_cnt,
                "proposed_summary": analysis["summary_text"],
                "proposed_payload": proposed_payload,
            })

    return {
        "db_path": db_path,
        "integrity_check": ic,
        "db_counts": counts,
        "summary": summary_stats,
        "unreliable_records": unreliable_records,
        "records": items,
    }


def apply_recompute(db_path: str, dry_result: dict[str, Any], backup_dir: str) -> dict[str, Any]:
    """Back up DB + original snapshots, verify both backups, then transactionally update."""
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    sqlite_backup_path = os.path.join(backup_dir, f"regulation_alert_pre_diff_recompute_{ts}.db")
    rollback_json_path = os.path.join(backup_dir, f"bill_versions_diff_rollback_{ts}.json")

    # 1. Create fresh SQLite online backup & verify integrity BEFORE any write.
    s = sqlite3.connect(db_path)
    d = sqlite3.connect(sqlite_backup_path)
    s.backup(d)
    d.close()

    bak_chk = sqlite3.connect(sqlite_backup_path)
    bak_ic = bak_chk.execute("PRAGMA integrity_check").fetchone()[0]
    bak_versions_count = bak_chk.execute("SELECT COUNT(*) FROM bill_versions").fetchone()[0]
    bak_chk.close()
    if bak_ic != "ok" or bak_versions_count != dry_result["summary"]["total_versions"]:
        s.close()
        raise RuntimeError(f"SQLite backup verification failed: ic={bak_ic}, count={bak_versions_count}")

    # 2. Export & verify rollback JSON containing exact original id, diff_payload, changes_summary.
    cur = s.cursor()
    target_ids = [r["version_id"] for r in dry_result["records"]]
    rollback_rows = []
    for vid in target_ids:
        row = cur.execute("SELECT id, changes_summary, diff_payload FROM bill_versions WHERE id=?", (vid,)).fetchone()
        if row:
            rollback_rows.append({"id": row[0], "changes_summary": row[1], "diff_payload": row[2]})
    with open(rollback_json_path, "w", encoding="utf-8") as fh:
        json.dump(rollback_rows, fh, indent=2)

    with open(rollback_json_path, "r", encoding="utf-8") as fh:
        verified_rb = json.load(fh)
    if len(verified_rb) != len(target_ids):
        s.close()
        raise RuntimeError(
            f"Rollback JSON verification failed: expected {len(target_ids)} rows, got {len(verified_rb)}"
        )

    # Snapshot full_text/content_hash checksums before update to verify zero non-diff edits
    before_immutable = cur.execute(
        "SELECT id, length(full_text), document_stage, content_hash, version_number FROM bill_versions ORDER BY id"
    ).fetchall()

    # 3. Transactional update: full recomputed diffs on comparable transitions;
    # diff generation skipped (warning-only metadata clearing stale false diffs) on unreliable ones.
    updated_comparable = 0
    skipped_unreliable = 0
    skipped_details = []
    try:
        cur.execute("BEGIN")
        for rec in dry_result["records"]:
            if not rec["comparison_reliable"]:
                skipped_unreliable += 1
                skipped_details.append({
                    "version_id": rec["version_id"],
                    "bill_slug": rec["bill_slug"],
                    "transition": rec["transition"],
                    "reason": rec["alignment_warning"],
                })
            else:
                updated_comparable += 1

            cur.execute(
                "UPDATE bill_versions SET changes_summary = ?, diff_payload = ? WHERE id = ?",
                (rec["proposed_summary"], json.dumps(rec["proposed_payload"]), rec["version_id"]),
            )
        s.commit()
    except Exception:
        s.rollback()
        s.close()
        raise

    after_immutable = cur.execute(
        "SELECT id, length(full_text), document_stage, content_hash, version_number FROM bill_versions ORDER BY id"
    ).fetchall()
    ic_after = cur.execute("PRAGMA integrity_check").fetchone()[0]
    counts_after = {
        t: cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in (
            "bills",
            "bill_contents",
            "bill_versions",
            "user_subscriptions",
            "bill_notifications",
            "users",
            "ingestion_runs",
            "bill_match_reviews",
        )
    }

    # Verify stored DB diff_payload matches dry-run stats for every updated record
    mismatches = []
    for rec in dry_result["records"]:
        row = cur.execute("SELECT diff_payload FROM bill_versions WHERE id=?", (rec["version_id"],)).fetchone()
        stored = _safe_json_loads(row[0]) if row else None
        if not stored or stored.get("stats") != rec["new_stats"] or len(stored.get("changes", [])) != rec["new_changes_count"]:
            mismatches.append(rec["version_id"])

    s.close()
    return {
        "total_eligible": len(dry_result["records"]),
        "updated_comparable_diffs": updated_comparable,
        "skipped_unreliable_diff_generation": skipped_unreliable,
        "skipped_details": skipped_details,
        "sqlite_backup": sqlite_backup_path,
        "sqlite_backup_integrity": bak_ic,
        "rollback_json": rollback_json_path,
        "rollback_json_count": len(verified_rb),
        "immutable_columns_preserved": before_immutable == after_immutable,
        "dry_run_verification_mismatches": mismatches,
        "integrity_check": ic_after,
        "counts_after": counts_after,
    }


def rollback_from_json(db_path: str, rollback_json_path: str) -> dict[str, Any]:
    """Restore original changes_summary and diff_payload snapshots from rollback JSON."""
    with open(rollback_json_path, "r", encoding="utf-8") as fh:
        rows = json.load(fh)
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    restored = 0
    for r in rows:
        cur.execute(
            "UPDATE bill_versions SET changes_summary = ?, diff_payload = ? WHERE id = ?",
            (r["changes_summary"], r["diff_payload"], r["id"]),
        )
        restored += 1
    conn.commit()
    ic = cur.execute("PRAGMA integrity_check").fetchone()[0]
    conn.close()
    return {"restored": restored, "integrity_check": ic}


def main() -> int:
    parser = argparse.ArgumentParser(description="Reversible regeneration of bill_versions.diff_payload")
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--dry-run", action="store_true", help="Compute and report without modifying DB (default)")
    parser.add_argument("--apply", action="store_true", help="Write recomputed snapshots after backups")
    parser.add_argument("--rollback", default=None, help="Restore original diff_payloads from rollback JSON")
    parser.add_argument("--report-out", default=None, help="Optional JSON output path for dry-run report")
    args = parser.parse_args()

    if args.rollback:
        res = rollback_from_json(args.db, args.rollback)
        print("ROLLBACK_RESULT:", res)
        return 0 if res["integrity_check"] == "ok" else 1

    dry_res = compute_proposed_diffs(args.db)
    print("INTEGRITY_CHECK:", dry_res["integrity_check"])
    print("DB_COUNTS:", dry_res["db_counts"])
    print("DRY_RUN_SUMMARY:", json.dumps(dry_res["summary"], indent=2))
    print(f"UNRELIABLE_RECORDS ({len(dry_res['unreliable_records'])}):")
    for u in dry_res["unreliable_records"]:
        print(" ", u["bill_slug"], u["transition"], "| old_removed:", u["old_stats"].get("removed"), "-> new_removed:", u["new_stats"].get("removed"), "| reason:", u["warning"][:90])

    if args.report_out:
        compact_report = {
            "integrity_check": dry_res["integrity_check"],
            "db_counts": dry_res["db_counts"],
            "summary": dry_res["summary"],
            "unreliable_records": dry_res["unreliable_records"],
            "comparisons": [
                {k: v for k, v in rec.items() if k not in ("proposed_payload", "proposed_summary")}
                for rec in dry_res["records"]
            ],
        }
        with open(args.report_out, "w", encoding="utf-8") as fh:
            json.dump(compact_report, fh, indent=2)
        print("REPORT_WRITTEN:", args.report_out)

    if args.apply and not args.dry_run:
        apply_res = apply_recompute(args.db, dry_res, DEFAULT_BACKUP_DIR)
        print("APPLY_RESULT:", apply_res)

    return 0


if __name__ == "__main__":
    sys.exit(main())
