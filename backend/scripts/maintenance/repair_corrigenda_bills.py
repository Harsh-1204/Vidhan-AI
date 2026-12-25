"""Repair BillContent, official_source_url, and ChromaDB active vectors for corrigenda bills.

Restores the 6 bills (IDs 1, 11, 12, 15, 18, 33) whose BillContent and active
ChromaDB chunks were overwritten by corrigenda/errata notices during Phase 5 sync.
Uses strictly the verified latest non-corrigenda statutory BillVersion already stored
in SQLite (never invents URLs, never deletes historical BillVersion rows or chunks).

Usage:
    python scripts/maintenance/repair_corrigenda_bills.py --dry-run
    python scripts/maintenance/repair_corrigenda_bills.py --apply
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from typing import Any

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import create_app
from models import Bill, BillContent, BillVersion, db
from services.amendment_service import classify_legislative_document, split_into_sections
from services.vector_service import DEFAULT_CHROMA_PATH, DEFAULT_COLLECTION_NAME, get_collection, upsert_bill_version_vectors

TARGET_BILL_IDS = (1, 11, 12, 15, 18, 33)


def _find_latest_statutory_version(bill_pk: int) -> BillVersion | None:
    versions = (
        BillVersion.query.filter_by(bill_id=bill_pk)
        .order_by(BillVersion.version_number.desc())
        .all()
    )
    # Prefer official Sansad statutory stages (passed_both/passed_ls/passed_rs/assented/introduced)
    for v in versions:
        if (v.document_stage or "").lower() in ("corrigenda", "baseline"):
            continue
        if (v.full_text or "").strip() and classify_legislative_document(v.full_text, v.document_stage) == "statutory_bill":
            return v
    for v in versions:
        if (v.document_stage or "").lower() != "corrigenda" and (v.full_text or "").strip():
            return v
    return None


def inspect_or_repair(*, apply: bool = False) -> dict[str, Any]:
    app = create_app()
    report: dict[str, Any] = {
        "apply": apply,
        "repaired": [],
        "skipped": [],
    }
    with app.app_context():
        col = get_collection(DEFAULT_CHROMA_PATH, DEFAULT_COLLECTION_NAME, create_if_missing=False)
        report["chroma_before"] = col.count()

        for bid in TARGET_BILL_IDS:
            bill = Bill.query.get(bid)
            if bill is None:
                report["skipped"].append({"bill_id": bid, "reason": "bill_not_found"})
                continue

            statutory_v = _find_latest_statutory_version(bill.id)
            if statutory_v is None:
                report["skipped"].append({"bill_id": bid, "bill_slug": bill.bill_id, "reason": "no_statutory_version_found"})
                continue

            content = bill.content or BillContent.query.filter_by(bill_id=bill.id).first()
            before_info = {
                "bill_pk": bill.id,
                "bill_slug": bill.bill_id,
                "title": bill.title,
                "before_content_len": len((content.full_text or "") if content else ""),
                "before_pdf_link": content.pdf_link if content else None,
                "before_official_url": bill.official_source_url,
                "target_version": statutory_v.version_number,
                "target_stage": statutory_v.document_stage,
                "target_len": len(statutory_v.full_text or ""),
                "target_pdf_url": statutory_v.pdf_url,
            }

            if apply:
                if content is None:
                    content = BillContent(bill_id=bill.id)
                    bill.content = content
                    db.session.add(content)

                content.full_text = statutory_v.full_text
                content.sections = statutory_v.sections or split_into_sections(statutory_v.full_text or "")
                if statutory_v.pdf_url:
                    content.pdf_link = statutory_v.pdf_url[:500]
                    bill.official_source_url = statutory_v.pdf_url[:500]
                content.fetched_at = datetime.utcnow()
                db.session.commit()

                vec_res = upsert_bill_version_vectors(
                    bill_id=bill.bill_id,
                    title=bill.title,
                    source_url=statutory_v.pdf_url or statutory_v.source_url or bill.url,
                    full_text=statutory_v.full_text or "",
                    version_number=statutory_v.version_number,
                    version_id=statutory_v.id,
                    document_stage=statutory_v.document_stage or "introduced",
                    chroma_path=DEFAULT_CHROMA_PATH,
                    collection_name=DEFAULT_COLLECTION_NAME,
                )
                before_info["vector_result"] = vec_res

            report["repaired"].append(before_info)

        report["chroma_after"] = col.count()
        report["sqlite_counts"] = {
            "bills": Bill.query.count(),
            "bill_contents": BillContent.query.count(),
            "bill_versions": BillVersion.query.count(),
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Repair corrigenda-overwritten bills from verified statutory BillVersions.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Inspect without writing")
    mode.add_argument("--apply", action="store_true", help="Apply repair to SQLite and ChromaDB")
    args = parser.parse_args()

    res = inspect_or_repair(apply=bool(args.apply))
    import json
    print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
