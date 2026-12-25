"""Historical BillVersion tracking and substantive-change gating service."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from models import Bill, BillVersion, db
from services.amendment_service import analyze_amendments, split_into_sections
from services.pdf_extractor import hash_normalized_text


def get_latest_version(bill_id: int) -> BillVersion | None:
    """Return the highest-numbered BillVersion for a local Bill.id."""
    return (
        BillVersion.query.filter_by(bill_id=bill_id)
        .order_by(BillVersion.version_number.desc())
        .first()
    )


def ensure_baseline_version(bill: Bill) -> BillVersion | None:
    """Backfill v1 baseline from existing BillContent without creating a false amendment."""
    existing = get_latest_version(bill.id)
    if existing:
        if not existing.content_hash and existing.full_text:
            existing.content_hash = hash_normalized_text(existing.full_text)
        return existing

    if not bill.content or not (bill.content.full_text or "").strip():
        return None

    text = bill.content.full_text
    baseline = BillVersion(
        bill_id=bill.id,
        version_number=1,
        version_date=bill.content.fetched_at or bill.introduction_date or datetime.utcnow(),
        change_type="baseline",
        title=bill.title,
        status=bill.status,
        full_text=text,
        sections=bill.content.sections or split_into_sections(text),
        changes_summary="Initial baseline version preserved from existing bill content.",
        source_name=bill.source_name or "PRS",
        source_url=bill.official_source_url or bill.url,
        pdf_url=bill.content.pdf_link,
        document_stage="baseline",
        content_hash=hash_normalized_text(text),
        is_official_amendment=False,
        verification_status="baseline",
        diff_payload=None,
    )
    db.session.add(baseline)
    return baseline


def record_version_if_changed(
    bill: Bill,
    new_text: str,
    *,
    source_name: str,
    source_url: str | None = None,
    pdf_url: str | None = None,
    document_stage: str = "introduced",
    status: str | None = None,
    version_date: datetime | None = None,
    is_official_amendment: bool = False,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Create a new BillVersion ONLY when substantive normalized text changes.

    Returns:
        {"created": bool, "version": BillVersion | None, "baseline_created": bool, "reason": str}
    """
    new_hash = hash_normalized_text(new_text)
    if not new_hash:
        return {
            "created": False,
            "version": None,
            "baseline_created": False,
            "reason": "empty_or_unextractable_text",
        }

    baseline_created = False
    had_versions = get_latest_version(bill.id) is not None
    latest = ensure_baseline_version(bill)
    if not had_versions and latest is not None:
        baseline_created = True

    # Case 1: No previous full-text baseline existed at all -> create initial baseline v1.
    if latest is None:
        v1 = BillVersion(
            bill_id=bill.id,
            version_number=1,
            version_date=version_date or datetime.utcnow(),
            change_type="introduced" if document_stage == "introduced" else "baseline",
            title=bill.title,
            status=status or bill.status,
            full_text=new_text,
            sections=split_into_sections(new_text),
            changes_summary=f"Initial {document_stage} full-text baseline recorded.",
            source_name=source_name,
            source_url=source_url or bill.official_source_url or bill.url,
            pdf_url=pdf_url,
            document_stage=document_stage,
            content_hash=new_hash,
            is_official_amendment=False,
            verification_status="official_stage" if document_stage != "baseline" else "baseline",
            diff_payload=None,
        )
        db.session.add(v1)
        return {
            "created": True,
            "version": v1,
            "baseline_created": True,
            "reason": "initial_baseline_created",
        }

    # Case 2: Prevent duplicate amendment versions when normalized content already matches
    # the latest version (or latest non-corrigenda statutory version for statutory stages).
    existing_versions = (
        BillVersion.query.filter_by(bill_id=bill.id)
        .order_by(BillVersion.version_number.asc())
        .all()
    )
    if document_stage == "corrigenda":
        if latest.content_hash == new_hash or any(
            v.document_stage == "corrigenda" and v.content_hash == new_hash
            for v in existing_versions
        ):
            return {
                "created": False,
                "version": latest,
                "baseline_created": baseline_created,
                "reason": "no_substantive_content_change",
            }
        compare_base = latest
    else:
        statutory_prior = [v for v in existing_versions if v.document_stage != "corrigenda"]
        matching_statutory = next((v for v in statutory_prior if v.content_hash == new_hash), None)
        if latest.content_hash == new_hash or matching_statutory is not None:
            return {
                "created": False,
                "version": matching_statutory or latest,
                "baseline_created": baseline_created,
                "reason": "no_substantive_content_change",
            }
        compare_base = statutory_prior[-1] if statutory_prior else latest

    # Case 3: Substantive content change -> analyze diff & create v(n+1).
    verification_status = "official_stage" if is_official_amendment else "detected_text_change"
    change_type = "amended" if is_official_amendment else "updated"
    evidence = {
        "source_name": source_name,
        "source_url": source_url or bill.official_source_url or bill.url,
        "pdf_url": pdf_url,
        "document_stage": document_stage,
    }
    analysis = analyze_amendments(
        compare_base.full_text or "",
        new_text,
        title_v1=f"v{compare_base.version_number} ({compare_base.document_stage or compare_base.change_type})",
        title_v2=f"v{latest.version_number + 1} ({document_stage})",
        stage_v1=compare_base.document_stage or compare_base.change_type,
        stage_v2=document_stage,
        is_official_amendment=is_official_amendment,
        verification_status=verification_status,
        source_evidence=evidence,
        use_llm=use_llm,
    )

    next_version = BillVersion(
        bill_id=bill.id,
        version_number=latest.version_number + 1,
        version_date=version_date or datetime.utcnow(),
        change_type=change_type,
        title=bill.title,
        status=status or bill.status,
        full_text=new_text,
        sections=split_into_sections(new_text),
        changes_summary=analysis["summary_text"],
        source_name=source_name,
        source_url=evidence["source_url"],
        pdf_url=pdf_url,
        document_stage=document_stage,
        content_hash=new_hash,
        is_official_amendment=bool(is_official_amendment),
        verification_status=verification_status,
        diff_payload={
            "narrative": analysis["narrative"],
            "narrative_model": analysis["narrative_model"],
            "comparison_reliable": bool(analysis.get("comparison_reliable", True)),
            "alignment_warning": analysis.get("alignment_warning"),
            "doc_kind_v1": analysis.get("doc_kind_v1"),
            "doc_kind_v2": analysis.get("doc_kind_v2"),
            "stats": analysis["diff"].get("stats", {}),
            "changes": analysis["changes"],
            "category_deltas": analysis["category_deltas"],
            "source_evidence": evidence,
        },
    )
    db.session.add(next_version)
    return {
        "created": True,
        "version": next_version,
        "baseline_created": baseline_created,
        "reason": "substantive_change_detected",
        "analysis": analysis,
    }


def compare_stored_versions(
    version_a: BillVersion,
    version_b: BillVersion,
    *,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Generate structured comparison between any two stored BillVersion objects."""
    evidence = {
        "v1_source": version_a.source_url or version_a.pdf_url,
        "v2_source": version_b.source_url or version_b.pdf_url,
        "v1_stage": version_a.document_stage or version_a.change_type,
        "v2_stage": version_b.document_stage or version_b.change_type,
    }
    return analyze_amendments(
        version_a.full_text or "",
        version_b.full_text or "",
        title_v1=f"v{version_a.version_number} ({evidence['v1_stage']})",
        title_v2=f"v{version_b.version_number} ({evidence['v2_stage']})",
        stage_v1=evidence["v1_stage"],
        stage_v2=evidence["v2_stage"],
        is_official_amendment=bool(version_b.is_official_amendment),
        verification_status=version_b.verification_status,
        source_evidence=evidence,
        use_llm=use_llm,
    )
