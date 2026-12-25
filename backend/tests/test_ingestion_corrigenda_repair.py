"""Step 2 regression tests for Hindi URL filtering, corrigenda protection, and version reliability.

All tests run strictly in isolated temporary SQLite + ChromaDB directories.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import create_app
from models import Bill, BillContent, BillVersion, db
from services.ingestion_service import ingest_records
from services.sansad_client import is_english_document_url, normalize_sansad_record
from services.vector_service import get_collection
from services.version_service import record_version_if_changed

TEST_SECRET = "test-only-step2-secret-key-minimum-64-chars-long-abcdefghijklm"


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_step2.db"
    chroma_dir = tmp_path / "chroma_step2"
    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_N8N_SECRET", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_ENABLE_SCHEDULER", "0")
    monkeypatch.setenv("VIDHANAI_HF_LOCAL_ONLY", "1")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")

    app = create_app(
        config_overrides={
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            "SECRET_KEY": TEST_SECRET,
        }
    )
    return app, str(chroma_dir)


def test_is_english_document_url_blocks_hindi_corrigenda():
    assert not is_english_document_url(
        "https://sansad.in/getFile/BillsTexts/LSBillTexts/Errata/Hindi%20Corrigenda8102026124303PM.pdf?source=legislation"
    )
    assert not is_english_document_url(
        "https://sansad.in/getFile/BillsTexts/RSBillTexts/Hindi/abc.pdf?source=legislation"
    )
    assert is_english_document_url(
        "https://sansad.in/getFile/BillsTexts/LSBillTexts/PassedBothHouses/153821202623736PM.pdf?source=legislation"
    )


def test_normalize_sansad_record_prefers_statutory_over_corrigenda():
    rec = normalize_sansad_record({
        "billNumber": "153",
        "billYear": 2026,
        "billIntroducedInHouse": "Lok Sabha",
        "billName": "The Tribunals Reforms Bill, 2026",
        "billIntroducedFile": "BillsTexts/LSBillTexts/Asintroduced/intro.pdf",
        "billPassedInBothHousesFile": "BillsTexts/LSBillTexts/PassedBothHouses/passed.pdf",
        "errataFile": "BillsTexts/LSBillTexts/Errata/Hindi Corrigenda.pdf",
    })
    assert rec["latest_stage"] == "passed_both"
    assert "PassedBothHouses/passed.pdf" in rec["primary_pdf_url"]
    assert "PassedBothHouses/passed.pdf" in rec["official_source_url"]
    cor = [s for s in rec["document_stages"] if s["stage"] == "corrigenda"][0]
    assert cor["is_english"] is False


def test_corrigenda_never_overwrites_bill_content_or_active_chroma(isolated_env, monkeypatch):
    app, chroma_dir = isolated_env

    statutory_text = (
        "Bill No. 153-F of 2026\nTHE SAMPLE REFORM BILL, 2026\nA BILL\n"
        "BE it enacted by Parliament in the Seventy-seventh Year of the Republic of India as follows:\n"
        "1. Short title. This Act may be called the Sample Reform Act, 2026.\n"
        "2. Definitions. In this Act, 'Authority' means the Central Regulatory Authority established under section 3 "
        "with penalty up to Rs. 50,000 for violations.\n"
    )
    corrigenda_text = (
        "LOK SABHA\nCORRIGENDUM\nto\nThe Sample Reform Bill, 2026\n"
        "S. No. Page Line Correction\n1. 4 12 For 'shall' read 'may'.\n"
    )

    url_map = {
        "https://example.org/statutory.pdf": statutory_text,
        "https://example.org/errata.pdf": corrigenda_text,
    }

    monkeypatch.setattr(
        "services.ingestion_service.download_and_extract_pdf",
        lambda url, session=None: {"success": True, "text": url_map[url], "error": None},
    )

    record = {
        "source_name": "Sansad",
        "bill_number": "999",
        "bill_year": 2026,
        "house": "Lok Sabha",
        "title": "The Sample Reform Bill, 2026",
        "status": "Passed",
        "official_source_url": "https://example.org/statutory.pdf",
        "primary_pdf_url": "https://example.org/statutory.pdf",
        "latest_stage": "passed_both",
        "document_stages": [
            {
                "stage": "passed_both",
                "pdf_url": "https://example.org/statutory.pdf",
                "is_official_amendment": True,
                "is_english": True,
            },
            {
                "stage": "corrigenda",
                "pdf_url": "https://example.org/errata.pdf",
                "is_official_amendment": True,
                "is_english": True,
            },
        ],
    }

    with app.app_context():
        res = ingest_records(
            [record],
            source_label="sansad",
            download_pdfs=True,
            index_vectors=True,
            chroma_path=chroma_dir,
            collection_name="test_bills",
        )
        assert res["success"] is True
        assert res["versions_created"] == 2

        bill = Bill.query.first()
        assert "RS. 50,000" in (bill.content.full_text or "").upper()
        assert "CORRIGENDUM" not in (bill.content.full_text or "").upper()
        assert bill.content.pdf_link == "https://example.org/statutory.pdf"

        col = get_collection(chroma_dir, "test_bills", create_if_missing=False)
        items = col.get(include=["metadatas", "documents"])
        assert len(items["ids"]) >= 1
        for meta, doc in zip(items["metadatas"], items["documents"]):
            assert meta["is_current"] is True
            assert meta["document_stage"] == "passed_both"
            assert "CORRIGENDUM" not in doc

        # Re-running same text must NOT create duplicate amendment records
        dup_res = record_version_if_changed(
            bill,
            statutory_text,
            source_name="Sansad",
            pdf_url="https://example.org/statutory_reprint.pdf",
            document_stage="assented",
            is_official_amendment=True,
        )
        assert dup_res["created"] is False
        assert dup_res["reason"] == "no_substantive_content_change"


def test_version_service_persists_comparison_reliable_and_alignment_warning(isolated_env):
    app, _ = isolated_env
    prs_summary = "Highlights of the Bill\nThe Bill sets up an Authority. PRS Legislative Research."
    statutory = (
        "Bill No. 10 of 2026\nTHE TEST BILL, 2026\nA BILL\n"
        "BE it enacted by Parliament in the Seventy-seventh Year of the Republic of India as follows:\n"
        "1. Short title. This Act may be called the Test Act, 2026.\n"
        "2. Establishment. The Central Government may establish a Board.\n"
    )
    with app.app_context():
        bill = Bill(
            bill_id="the-test-bill-2026",
            title="The Test Bill, 2026",
            status="Pending",
            url="https://prsindia.org/billtrack/the-test-bill-2026",
        )
        db.session.add(bill)
        db.session.flush()
        db.session.add(BillContent(bill_id=bill.id, full_text=prs_summary))
        db.session.commit()

        res = record_version_if_changed(
            bill,
            statutory,
            source_name="Sansad",
            pdf_url="https://example.org/test.pdf",
            document_stage="introduced",
            is_official_amendment=False,
        )
        assert res["created"] is True
        dp = res["version"].diff_payload
        assert dp["comparison_reliable"] is False
        assert dp["alignment_warning"]
        assert "PRS" in dp["alignment_warning"]
        assert dp["changes"] == []
