"""Step 3 regression tests: pagination, multi-keyword search (no PRS live scrape),
ministry/status filtering, bill details/reading tracking, news, and favorites.

Runs strictly against an isolated temporary SQLite database.
"""
from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import create_app
from models import Bill, BillContent, UserReadingHistory, db

TEST_SECRET = "test-only-step3-secret-key-minimum-64-chars-long-abcdefghijklm"


@pytest.fixture()
def isolated_app(tmp_path, monkeypatch):
    db_file = tmp_path / "test_step3.db"
    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_N8N_SECRET", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_ENABLE_SCHEDULER", "0")

    app = create_app(
        config_overrides={
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            "SECRET_KEY": TEST_SECRET,
        }
    )

    with app.app_context():
        samples = [
            Bill(
                bill_id="the-telecommunications-bill-2023",
                title="The Telecommunications Bill, 2023",
                ministry="Communications",
                status="Passed",
                url="https://prsindia.org/billtrack/the-telecommunications-bill-2023",
                introduction_date=datetime.datetime(2023, 12, 18),
            ),
            Bill(
                bill_id="the-cgst-amendment-bill-2026",
                title="The Central Goods and Services Tax (Amendment) Bill, 2026",
                ministry="FINANCE",
                status="Pending",
                url="https://prsindia.org/billtrack/the-cgst-amendment-bill-2026",
                introduction_date=datetime.datetime(2026, 12, 21),
            ),
            Bill(
                bill_id="the-income-tax-ordinance-2026",
                title="The Income-tax (Amendment) Ordinance, 2026",
                ministry="Finance",
                status="Ordinance: In force",
                url="https://prsindia.org/billtrack/the-income-tax-ordinance-2026",
            ),
        ]
        # Pad total to 105 bills so >100 pagination is exercised
        for i in range(4, 106):
            samples.append(
                Bill(
                    bill_id=f"sample-bill-{i}",
                    title=f"Sample Parliamentary Bill {i}, 2025",
                    ministry="Law and Justice" if i % 2 == 0 else "Home Affairs",
                    status="In Committee" if i % 3 == 0 else "Assented",
                    url=f"https://prsindia.org/billtrack/sample-bill-{i}",
                )
            )
        db.session.add_all(samples)
        db.session.flush()
        db.session.add(
            BillContent(
                bill_id=samples[0].id,
                full_text="BE it enacted by Parliament. Spectrum assignment and telecom cybersecurity penalty up to Rs. 5 crore.",
                pdf_link="https://sansad.in/telecom.pdf",
                sections=[],
                paragraphs=[],
            )
        )
        db.session.commit()

    yield app


@pytest.fixture()
def client(isolated_app):
    return isolated_app.test_client()


def test_pagination_and_normalized_ministry_status_filters(client):
    p1 = client.get("/api/bills?page=1&per_page=100").get_json()
    p2 = client.get("/api/bills?page=2&per_page=100").get_json()
    assert p1["total"] == 105
    assert p1["pages"] == 2
    assert len(p1["bills"]) == 100
    assert len(p2["bills"]) == 5

    # Normalized ministry prefix ("Ministry of Finance" matches both "FINANCE" and "Finance")
    fin = client.get("/api/bills?ministry=Ministry%20of%20Finance&per_page=50").get_json()
    assert fin["total"] == 2

    ord_bills = client.get("/api/bills?status=Ordinance:%20In%20force&per_page=50").get_json()
    assert ord_bills["total"] == 1


def test_search_multi_keyword_partial_and_no_live_prs_scrape(client, monkeypatch):
    # Ensure PRS scraper is never called on normal searches, even on 0-hit queries
    monkeypatch.setattr(
        "src.scraping.prs_billtrack_scraper.PRSBillTrackScraper.fetch_bill_list",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Live PRS scrape should not run")),
    )

    # Partial + multi-keyword match ("telecom 2023" matches "The Telecommunications Bill, 2023")
    res = client.get("/api/search?keyword=telecom%202023").get_json()
    assert res["success"] is True
    assert res["total"] >= 1
    assert res["results"][0]["bill_id"] == "the-telecommunications-bill-2023"

    # Non-existent query returns 0 without scraping PRS
    miss = client.get("/api/search?keyword=nonexistent_quantum_banana").get_json()
    assert miss["success"] is True
    assert miss["total"] == 0


def test_bill_detail_pdf_sentiment_timeline_and_reading_history(client, isolated_app):
    reg = client.post(
        "/api/users/register",
        json={"email": "reader@example.com", "username": "reader1", "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201
    reg_json = reg.get_json()
    uid = reg_json["user"]["id"]
    tok = reg_json["token"]

    with isolated_app.app_context():
        b_id = Bill.query.filter_by(bill_id="the-telecommunications-bill-2023").first().id

    detail = client.get(
        f"/api/bills/{b_id}?user_id={uid}&track_reading=true",
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert detail.status_code == 200
    body = detail.get_json()
    assert body["bill"]["content"]["pdf_link"] == "https://sansad.in/telecom.pdf"
    assert "Spectrum assignment" in body["bill"]["content"]["full_text"]
    assert body["bill"]["sentiment"]
    assert len(body["bill"]["timeline"]["events"]) >= 2

    with isolated_app.app_context():
        assert UserReadingHistory.query.filter_by(user_id=uid, bill_id=b_id).count() == 1


def test_authenticated_favorites_add_list_delete_and_validation(client, isolated_app):
    reg = client.post(
        "/api/users/register",
        json={"email": "fav@example.com", "username": "favuser", "password": "StrongPassword123!"},
    )
    uid = reg.get_json()["user"]["id"]
    tok = reg.get_json()["token"]
    hdrs = {"Authorization": f"Bearer {tok}"}

    with isolated_app.app_context():
        b_id = Bill.query.first().id

    # Invalid bill_id returns clean 404 instead of 500 FK IntegrityError
    bad = client.post(f"/api/users/{uid}/favorites", json={"bill_id": 999999}, headers=hdrs)
    assert bad.status_code == 404

    add_ok = client.post(f"/api/users/{uid}/favorites", json={"bill_id": b_id}, headers=hdrs)
    assert add_ok.status_code == 201
    fav_id = add_ok.get_json()["favorite_id"]

    # Duplicate blocked cleanly
    dup = client.post(f"/api/users/{uid}/favorites", json={"bill_id": b_id}, headers=hdrs)
    assert dup.status_code == 400

    listed = client.get(f"/api/users/{uid}/favorites", headers=hdrs).get_json()
    assert listed["count"] == 1

    removed = client.delete(f"/api/favorites/{fav_id}", headers=hdrs)
    assert removed.status_code == 200
