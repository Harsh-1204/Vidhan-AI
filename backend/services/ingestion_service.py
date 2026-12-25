"""Unified Parliamentary Data Ingestion Orchestrator (Sansad primary + PRS supplementary).

Reuses existing models, PRSBillTrackScraper, and newly modularized helpers:
    - sansad_client.SansadClient
    - pdf_extractor.download_and_extract_pdf / normalize_bill_text
    - bill_matcher.match_external_bill / make_canonical_bill_slug
    - version_service.ensure_baseline_version / record_version_if_changed
    - vector_service.upsert_bill_version_vectors
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any

from models import (
    Bill,
    BillContent,
    BillMatchReview,
    IngestionRun,
    db,
)
from services.amendment_service import split_into_sections
from services.bill_matcher import make_canonical_bill_slug, match_external_bill
from services.pdf_extractor import download_and_extract_pdf, normalize_bill_text
from services.sansad_client import SansadClient
from services.vector_service import DEFAULT_COLLECTION_NAME, upsert_bill_version_vectors
from services.version_service import ensure_baseline_version, record_version_if_changed

logger = logging.getLogger(__name__)

STALE_LOCK_MINUTES = 30


def _ensure_prs_scraper():
    from src.scraping.prs_billtrack_scraper import PRSBillTrackScraper

    return PRSBillTrackScraper()


def _upsert_match_review(external: dict[str, Any], candidate_bill: Bill | None, reason: str) -> bool:
    """Record an ambiguous match once for manual review without overwriting local bills."""
    ext_title = (external.get("title") or "").strip()[:500]
    ext_num = (str(external.get("bill_number") or "").strip()) or None
    ext_year = external.get("bill_year")
    ext_house = (str(external.get("house") or "").strip()) or None

    existing = BillMatchReview.query.filter_by(
        status="pending",
        external_title=ext_title,
        external_bill_year=ext_year,
        external_house=ext_house,
        external_bill_number=ext_num,
    ).first()
    if existing:
        return False

    review = BillMatchReview(
        source_name=external.get("source_name") or "Sansad",
        external_bill_number=ext_num,
        external_bill_year=ext_year,
        external_house=ext_house,
        external_title=ext_title,
        external_url=external.get("official_source_url") or external.get("url"),
        candidate_bill_id=candidate_bill.id if candidate_bill else None,
        match_reason=reason[:500],
        status="pending",
        raw_payload=external.get("raw_payload") if isinstance(external.get("raw_payload"), dict) else None,
    )
    db.session.add(review)
    return True


def _apply_metadata_updates(bill: Bill, ext: dict[str, Any], is_new: bool = False) -> bool:
    """Apply non-destructive metadata enrichments and reconcile official vs PRS statuses."""
    changed = False
    ext_source = (ext.get("source_name") or "").strip()
    ext_status = (ext.get("status") or "").strip() or None

    # Preserve existing PRS status (e.g. 'In Committee') before reconciling official Sansad status.
    if not is_new and ext_source == "Sansad" and not getattr(bill, "prs_status", None) and getattr(bill, "status", None):
        bill.prs_status = bill.status
        changed = True

    if ext_source == "Sansad" and ext_status:
        if getattr(bill, "official_status", None) != ext_status:
            bill.official_status = ext_status
            changed = True
    elif ext_source == "PRS" and ext_status:
        if getattr(bill, "prs_status", None) != ext_status:
            bill.prs_status = ext_status
            changed = True

    updatable_fields = (
        ("title", "title"),
        ("ministry", "ministry"),
        ("introduction_date", "introduction_date"),
        ("bill_number", "bill_number"),
        ("bill_year", "bill_year"),
        ("house", "house"),
        ("bill_category", "bill_category"),
        ("bill_type", "bill_type"),
        ("introduced_by", "introduced_by"),
        ("assented_date", "assented_date"),
        ("act_number", "act_number"),
        ("source_name", "source_name"),
        ("official_source_url", "official_source_url"),
    )
    for target_attr, ext_key in updatable_fields:
        new_val = ext.get(ext_key)
        if new_val is None or new_val == "":
            continue
        cur_val = getattr(bill, target_attr, None)
        if target_attr == "title" and not is_new and cur_val:
            continue
        if cur_val != new_val:
            setattr(bill, target_attr, new_val)
            changed = True

    # Status reconciliation: keep specific 'In Committee' distinction when Sansad only reports 'Pending'.
    if ext_status:
        cur_status = getattr(bill, "status", None)
        cur_is_committee = bool(cur_status and "committee" in cur_status.lower())
        if cur_is_committee and ext_status.lower() == "pending":
            # Keep bill.status='In Committee'; official Sansad 'Pending' is preserved in bill.official_status.
            pass
        elif cur_status != ext_status:
            bill.status = ext_status
            changed = True

    if is_new and not getattr(bill, "url", None):
        bill.url = ext.get("official_source_url") or ext.get("portal_url") or "https://sansad.in/ls/legislation/bills"
    return changed


def _fetch_prs_records(max_items: int = 20, delay_sec: float = 10.0) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch supplementary bills from PRS BillTrack while honoring Crawl-delay: 10."""
    scraper = _ensure_prs_scraper()
    errors: list[str] = []
    normalized_records: list[dict[str, Any]] = []

    raw_list = scraper.fetch_bill_list(max_items=max_items) or []
    for idx, item in enumerate(raw_list):
        detail_url = item.get("url")
        if not detail_url:
            continue
        if idx > 0 and delay_sec > 0:
            time.sleep(delay_sec)
        try:
            details = scraper.fetch_bill_details(detail_url) or {}
            full_text = details.get("full_text") or ""
            pdf_link = details.get("pdf_link")
            intro_dt = item.get("introduction_date")
            bill_year = intro_dt.year if isinstance(intro_dt, datetime) else None
            normalized_records.append({
                "source_name": "PRS",
                "bill_number": None,
                "bill_year": bill_year,
                "house": None,
                "title": item.get("title") or "",
                "ministry": details.get("ministry") or item.get("ministry"),
                "status": item.get("status"),
                "introduction_date": intro_dt,
                "official_source_url": detail_url,
                "url": detail_url,
                "primary_pdf_url": pdf_link,
                "inline_text": full_text,
                "latest_stage": "prs_text",
                "document_stages": (
                    [{"stage": "prs_text", "pdf_url": pdf_link, "is_official_amendment": False, "is_english": True}]
                    if pdf_link
                    else []
                ),
            })
        except Exception as exc:
            errors.append(f"PRS detail fetch failed for {detail_url}: {exc}")

    return normalized_records, errors


def ingest_records(
    records: list[dict[str, Any]],
    *,
    source_label: str = "sansad",
    trigger_type: str = "manual",
    download_pdfs: bool = True,
    index_vectors: bool = False,
    chroma_path: str | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    use_llm: bool = False,
    sansad_session: Any = None,
    initial_errors: list[str] | None = None,
) -> dict[str, Any]:
    """Process normalized parliamentary records into SQLite, BillVersion, and ChromaDB safely."""
    cutoff = datetime.utcnow() - timedelta(minutes=STALE_LOCK_MINUTES)
    active_run = IngestionRun.query.filter(
        IngestionRun.status == "running",
        IngestionRun.started_at >= cutoff,
    ).first()
    if active_run:
        return {
            "success": False,
            "skipped": True,
            "reason": "Another ingestion run is already in progress",
            "active_run_id": active_run.id,
        }

    run = IngestionRun(
        source=source_label,
        trigger_type=trigger_type,
        status="running",
        started_at=datetime.utcnow(),
    )
    db.session.add(run)
    db.session.commit()

    stats = {
        "run_id": run.id,
        "source": source_label,
        "bills_checked": 0,
        "bills_created": 0,
        "bills_updated": 0,
        "versions_created": 0,
        "ambiguous_matches": 0,
        "vectors_indexed": 0,
        "errors": list(initial_errors or []),
        "created_bill_ids": [],
        "updated_bill_ids": [],
    }

    try:
        existing_bills = Bill.query.all()
        existing_slugs = {b.bill_id for b in existing_bills if b.bill_id}

        for rec in records:
            stats["bills_checked"] += 1
            title = (rec.get("title") or "").strip()
            if not title:
                stats["errors"].append("Skipped record with empty title")
                continue

            match = match_external_bill(rec, existing_bills)
            if match["status"] == "ambiguous":
                added_review = _upsert_match_review(rec, match["bill"], match["reason"])
                if added_review:
                    stats["ambiguous_matches"] += 1
                db.session.commit()
                continue

            is_new = match["status"] == "new_bill"
            if is_new:
                new_slug = make_canonical_bill_slug(rec, existing_slugs=existing_slugs)
                existing_slugs.add(new_slug)
                bill = Bill(
                    bill_id=new_slug,
                    title=title[:500],
                    url=(rec.get("official_source_url") or rec.get("portal_url") or "https://sansad.in/ls/legislation/bills")[:500],
                )
                _apply_metadata_updates(bill, rec, is_new=True)
                db.session.add(bill)
                db.session.flush()
                existing_bills.append(bill)
                stats["bills_created"] += 1
                stats["created_bill_ids"].append(bill.bill_id)
            else:
                bill = match["bill"]
                if bill.content and (bill.content.full_text or "").strip():
                    ensure_baseline_version(bill)
                meta_changed = _apply_metadata_updates(bill, rec, is_new=False)
                if meta_changed:
                    stats["bills_updated"] += 1
                    stats["updated_bill_ids"].append(bill.bill_id)

            # Determine ordered stages to ingest without overwriting valid content on failure.
            stages = [s for s in (rec.get("document_stages") or []) if s.get("is_english", True)]
            if not stages and rec.get("primary_pdf_url"):
                stages = [{
                    "stage": rec.get("latest_stage") or "introduced",
                    "pdf_url": rec["primary_pdf_url"],
                    "is_official_amendment": False,
                    "is_english": True,
                }]

            latest_statutory_version_obj = None
            new_statutory_version_created = False

            # Track already-stored pdf_urls/stages on this bill so repeat runs avoid re-downloading old PDFs.
            known_stage_urls = {
                v.pdf_url for v in bill.versions.all() if getattr(v, "pdf_url", None)
            }

            for stage in stages:
                if not stage.get("is_english", True):
                    continue
                stage_name = stage.get("stage") or "introduced"
                pdf_url = stage.get("pdf_url")
                if not pdf_url or pdf_url in known_stage_urls:
                    continue

                extracted_text = ""
                if download_pdfs:
                    dl = download_and_extract_pdf(pdf_url, session=sansad_session)
                    if not dl["success"]:
                        stats["errors"].append(
                            f"[{bill.bill_id}] stage={stage_name} pdf_failed={dl['error']}"
                        )
                        continue
                    extracted_text = dl["text"]
                elif rec.get("inline_text"):
                    extracted_text = normalize_bill_text(rec["inline_text"])
                else:
                    continue

                ver_res = record_version_if_changed(
                    bill,
                    extracted_text,
                    source_name=rec.get("source_name") or source_label,
                    source_url=rec.get("official_source_url") or pdf_url,
                    pdf_url=pdf_url,
                    document_stage=stage_name,
                    status=rec.get("status") or bill.status,
                    is_official_amendment=bool(stage.get("is_official_amendment", False)),
                    use_llm=use_llm,
                )
                if ver_res["created"] and ver_res["version"] is not None:
                    stats["versions_created"] += 1
                    known_stage_urls.add(pdf_url)

                    # Corrigenda/errata are line-level correction notices, NOT full statutory
                    # bill texts — preserve them in BillVersion history, but never overwrite
                    # substantive BillContent or active ChromaDB chunks with them.
                    if stage_name == "corrigenda":
                        db.session.flush()
                        continue

                    new_statutory_version_created = True
                    latest_statutory_version_obj = ver_res["version"]

                    # Reuse or create single BillContent row safely across multi-stage loops.
                    content = bill.content or BillContent.query.filter_by(bill_id=bill.id).first()
                    if content is None:
                        content = BillContent(bill_id=bill.id)
                        bill.content = content
                        db.session.add(content)
                    content.full_text = extracted_text
                    content.sections = split_into_sections(extracted_text)
                    content.pdf_link = pdf_url[:500]
                    content.fetched_at = datetime.utcnow()
                    db.session.flush()

            # Fallback for inline text when no stage PDFs exist (e.g. PRS text-only detail page).
            if not stages and (rec.get("inline_text") or "").strip():
                inline_clean = normalize_bill_text(rec["inline_text"])
                if len(inline_clean) >= 80:
                    ver_res = record_version_if_changed(
                        bill,
                        inline_clean,
                        source_name=rec.get("source_name") or source_label,
                        source_url=rec.get("official_source_url") or bill.url,
                        pdf_url=rec.get("primary_pdf_url"),
                        document_stage=rec.get("latest_stage") or "prs_text",
                        status=rec.get("status") or bill.status,
                        is_official_amendment=False,
                        use_llm=use_llm,
                    )
                    if ver_res["created"] and ver_res["version"] is not None:
                        stats["versions_created"] += 1
                        new_statutory_version_created = True
                        latest_statutory_version_obj = ver_res["version"]
                        content = bill.content or BillContent.query.filter_by(bill_id=bill.id).first()
                        if content is None:
                            content = BillContent(bill_id=bill.id)
                            bill.content = content
                            db.session.add(content)
                        content.full_text = inline_clean
                        content.sections = split_into_sections(inline_clean)
                        content.fetched_at = datetime.utcnow()
                        db.session.flush()

            db.session.commit()

            # Optional ChromaDB indexing for newly created or substantively updated statutory versions.
            if (
                index_vectors
                and latest_statutory_version_obj is not None
                and latest_statutory_version_obj.document_stage != "corrigenda"
                and (is_new or new_statutory_version_created)
            ):
                try:
                    vec_res = upsert_bill_version_vectors(
                        bill_id=bill.bill_id,
                        title=bill.title,
                        source_url=latest_statutory_version_obj.pdf_url or latest_statutory_version_obj.source_url or bill.url,
                        full_text=latest_statutory_version_obj.full_text or "",
                        version_number=latest_statutory_version_obj.version_number,
                        version_id=latest_statutory_version_obj.id,
                        document_stage=latest_statutory_version_obj.document_stage or "introduced",
                        chroma_path=chroma_path,
                        collection_name=collection_name,
                    )
                    stats["vectors_indexed"] += vec_res.get("indexed_chunks", 0)
                except Exception as vec_exc:
                    stats["errors"].append(f"[{bill.bill_id}] chroma_index_failed={vec_exc}")

        run.bills_checked = stats["bills_checked"]
        run.bills_created = stats["bills_created"]
        run.bills_updated = stats["bills_updated"]
        run.versions_created = stats["versions_created"]
        run.ambiguous_matches = stats["ambiguous_matches"]
        run.errors_json = stats["errors"][:100]
        run.details_json = {
            "created_bill_ids": stats["created_bill_ids"][:50],
            "updated_bill_ids": stats["updated_bill_ids"][:50],
            "vectors_indexed": stats["vectors_indexed"],
        }
        run.status = "partial" if stats["errors"] and (stats["bills_created"] or stats["bills_updated"] or stats["versions_created"]) else (
            "failed" if stats["errors"] and stats["bills_checked"] == 0 else "completed"
        )
        run.finished_at = datetime.utcnow()
        db.session.commit()
        stats["status"] = run.status
        stats["success"] = True
        return stats

    except Exception as exc:
        logger.exception("Ingestion run failed: %s", exc)
        db.session.rollback()
        run.status = "failed"
        run.errors_json = (stats["errors"] + [str(exc)])[:100]
        run.finished_at = datetime.utcnow()
        db.session.commit()
        return {
            "success": False,
            "run_id": run.id,
            "status": "failed",
            "error": str(exc),
        }


def run_parliamentary_ingestion(
    *,
    source: str = "sansad",
    trigger_type: str = "manual",
    bill_year: int | None = None,
    house: str = "",
    bill_type: str | None = None,
    limit: int = 25,
    prs_limit: int = 10,
    prs_delay_sec: float = 10.0,
    download_pdfs: bool = True,
    index_vectors: bool = False,
    chroma_path: str | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Fetch parliamentary bills from official Sansad (and optional PRS) and ingest."""
    records: list[dict[str, Any]] = []
    preflight_errors: list[str] = []
    sansad_session = None

    if source in ("sansad", "sansad+prs"):
        client = SansadClient()
        sansad_session = client.session
        try:
            page_size = min(100, max(1, int(limit)))
            fetched = client.fetch_bills(
                house=house,
                bill_year=bill_year,
                bill_type=bill_type,
                page=1,
                size=page_size,
            )
            records.extend(fetched.get("records") or [])
        except Exception as exc:
            preflight_errors.append(f"Sansad fetch failed: {exc}")

    if source in ("prs", "sansad+prs"):
        prs_recs, prs_errs = _fetch_prs_records(max_items=prs_limit, delay_sec=prs_delay_sec)
        records.extend(prs_recs)
        preflight_errors.extend(prs_errs)

    result = ingest_records(
        records[:limit] if limit else records,
        source_label=source,
        trigger_type=trigger_type,
        download_pdfs=download_pdfs,
        index_vectors=index_vectors,
        chroma_path=chroma_path,
        collection_name=collection_name,
        use_llm=use_llm,
        sansad_session=sansad_session,
        initial_errors=preflight_errors,
    )
    return result
