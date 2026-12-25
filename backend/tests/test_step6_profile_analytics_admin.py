"""Step 6 regression tests: user profile get/update & privilege-escalation checks,
favorites persistence, reading & search history, user & platform analytics
(status breakdown + normalized ministry merge + heatmap), and admin-only access +
match-review approve/reject authorization.

Runs strictly against isolated temporary SQLite databases (no ingestion, no emails).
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
from models import (
    Bill,
    BillContent,
    BillMatchReview,
    IngestionRun,
    SearchHistory,
    User,
    UserReadingHistory,
    db,
)

TEST_SECRET = "test-only-step6-secret-key-minimum-64-chars-long-abcdefghijklm"


@pytest.fixture()
def isolated_app(tmp_path, monkeypatch):
    db_file = tmp_path / "test_step6.db"
    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_N8N_SECRET", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_ENABLE_SCHEDULER", "0")

    app = create_app(
        config_overrides={
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            "SECRET_KEY": TEST_SECRET,
            "VIDHANAI_N8N_SECRET": TEST_SECRET,
        }
    )

    with app.app_context():
        b1 = Bill(
            bill_id="the-cgst-amendment-bill-2026",
            title="The Central Goods and Services Tax (Amendment) Bill, 2026",
            ministry="FINANCE",
            status="Passed",
            url="https://prsindia.org/billtrack/the-cgst-amendment-bill-2026",
        )
        b2 = Bill(
            bill_id="the-income-tax-bill-2026",
            title="The Income-tax Bill, 2026",
            ministry="Ministry of Finance",
            status="Pending",
            url="https://prsindia.org/billtrack/the-income-tax-bill-2026",
        )
        b3 = Bill(
            bill_id="the-telecommunications-bill-2023",
            title="The Telecommunications Bill, 2023",
            ministry="Communications",
            status="Passed",
            url="https://prsindia.org/billtrack/the-telecommunications-bill-2023",
        )
        db.session.add_all([b1, b2, b3])
        db.session.flush()
        db.session.add(
            BillContent(
                bill_id=b1.id,
                full_text="1. Short title.\n2. CGST section 9(5) amendment text.",
                pdf_link="https://sansad.in/cgst-2026.pdf",
                sections=[],
                paragraphs=[],
            )
        )
        db.session.add(
            IngestionRun(
                source="sansad",
                trigger_type="manual",
                status="completed",
                bills_checked=36,
                bills_created=8,
                bills_updated=28,
                versions_created=26,
                ambiguous_matches=1,
            )
        )
        db.session.add(
            BillMatchReview(
                source_name="sansad",
                external_bill_number="12",
                external_bill_year=2026,
                external_house="Lok Sabha",
                external_title="The Goods and Services Tax Clarification Bill, 2026",
                candidate_bill_id=b1.id,
                match_reason="Similar title candidate",
                status="pending",
            )
        )
        db.session.commit()

    yield app


def _register_and_login(client, email, username, full_name=None):
    payload = {"email": email, "username": username, "password": "StrongPassword123!"}
    if full_name:
        payload["full_name"] = full_name
    reg = client.post("/api/users/register", json=payload)
    assert reg.status_code == 201, reg.get_json()
    data = reg.get_json()
    return data["user"], {"Authorization": f"Bearer {data['token']}"}


def test_user_profile_update_and_privilege_protection(isolated_app):
    client = isolated_app.test_client()
    alice, h_alice = _register_and_login(client, "alice@example.com", "alice1", "Alice Initial")
    bob, h_bob = _register_and_login(client, "bob@example.com", "bob1")

    # Unauthenticated and cross-user blocked
    assert client.get(f"/api/users/{alice['id']}").status_code == 401
    assert client.put(f"/api/users/{alice['id']}", json={"full_name": "Hacked"}).status_code == 401
    assert client.put(f"/api/users/{alice['id']}", headers=h_bob, json={"full_name": "Hacked"}).status_code == 403

    # Privilege escalation rejected
    r_priv = client.put(
        f"/api/users/{alice['id']}",
        headers=h_alice,
        json={"full_name": "Alice Escalated", "is_admin": True},
    )
    assert r_priv.status_code == 403

    # Duplicate username rejected
    r_dup = client.put(
        f"/api/users/{alice['id']}",
        headers=h_alice,
        json={"username": "bob1"},
    )
    assert r_dup.status_code == 409

    # Valid profile update succeeds and persists
    r_ok = client.put(
        f"/api/users/{alice['id']}",
        headers=h_alice,
        json={"username": "alice_updated", "full_name": "Alice Sharma"},
    )
    assert r_ok.status_code == 200
    assert r_ok.get_json()["user"]["username"] == "alice_updated"
    assert r_ok.get_json()["user"]["full_name"] == "Alice Sharma"

    r_get = client.get(f"/api/users/{alice['id']}", headers=h_alice)
    assert r_get.status_code == 200
    assert r_get.get_json()["user"]["username"] == "alice_updated"


def test_favorites_reading_history_and_user_analytics_persistence(isolated_app):
    client = isolated_app.test_client()
    alice, h_alice = _register_and_login(client, "alice@example.com", "alice1")

    with isolated_app.app_context():
        b1 = Bill.query.filter_by(bill_id="the-cgst-amendment-bill-2026").first()
        b1_id = b1.id
        db.session.add(SearchHistory(user_id=alice["id"], keyword="cgst amendment", results_count=1))
        db.session.commit()

    # Save favorite -> verify persisted after re-login -> remove
    r_add = client.post(
        f"/api/users/{alice['id']}/favorites",
        headers=h_alice,
        json={"bill_id": b1_id, "notes": "Key tax change"},
    )
    assert r_add.status_code == 201
    fav_id = r_add.get_json()["favorite_id"]

    r_login2 = client.post("/api/users/login", json={"email": "alice@example.com", "password": "StrongPassword123!"})
    h_alice2 = {"Authorization": f"Bearer {r_login2.get_json()['token']}"}

    r_favs = client.get(f"/api/users/{alice['id']}/favorites", headers=h_alice2)
    assert r_favs.status_code == 200
    assert r_favs.get_json()["count"] == 1
    assert r_favs.get_json()["favorites"][0]["bill"]["id"] == b1_id

    # View bill detail with track_reading=true -> updates reading history + analytics
    r_view = client.get(f"/api/bills/{b1_id}?track_reading=true", headers=h_alice2)
    assert r_view.status_code == 200

    r_hist = client.get(f"/api/users/{alice['id']}/history", headers=h_alice2)
    assert r_hist.status_code == 200
    assert r_hist.get_json()["count"] >= 1
    assert r_hist.get_json()["history"][0]["bill"]["id"] == b1_id

    r_ua = client.get(f"/api/users/{alice['id']}/analytics", headers=h_alice2)
    assert r_ua.status_code == 200
    ua = r_ua.get_json()["analytics"]
    assert ua["stats"]["total_reads"] >= 1
    assert ua["stats"]["favorites"] == 1
    assert ua["stats"]["searches"] == 1
    assert ua["recent_activity"][0]["bill_title"] == "The Central Goods and Services Tax (Amendment) Bill, 2026"

    # Remove favorite
    r_del = client.delete(f"/api/favorites/{fav_id}", headers=h_alice2)
    assert r_del.status_code == 200
    assert client.get(f"/api/users/{alice['id']}/favorites", headers=h_alice2).get_json()["count"] == 0


def test_platform_analytics_apis_and_ministry_normalization(isolated_app):
    client = isolated_app.test_client()
    with isolated_app.app_context():
        b1 = Bill.query.first()
        db.session.add(UserReadingHistory(user_id=None, bill_id=b1.id, time_spent_seconds=30, source="explore"))
        db.session.add(SearchHistory(user_id=None, keyword="telecommunications", results_count=1))
        db.session.commit()

    r_min = client.get("/api/analytics/ministry")
    assert r_min.status_code == 200
    mins = {m["ministry"]: m["bill_count"] for m in r_min.get_json()["ministries"]}
    # "FINANCE" and "Ministry of Finance" should normalize and sum to 2
    assert mins["Finance"] == 2
    assert mins["Communications"] == 1

    r_stats = client.get("/api/analytics/stats")
    assert r_stats.status_code == 200
    st = r_stats.get_json()["stats"]
    assert st["total_bills"] == 3
    status_map = {s["status"]: s["bill_count"] for s in st["status_distribution"]}
    assert status_map["Passed"] == 2
    assert status_map["Pending"] == 1
    assert len(st["trending_bills"]) == 3
    assert st["trending_bills"][0]["view_count"] >= 1

    assert client.get("/api/analytics/trending?limit=5").get_json()["count"] >= 1
    assert len(client.get("/api/analytics/heatmap?days=30").get_json()["data"]) >= 1


def test_admin_only_endpoints_and_match_review_resolution(isolated_app):
    client = isolated_app.test_client()
    normal, h_normal = _register_and_login(client, "normal@example.com", "normal1")
    admin_u, _ = _register_and_login(client, "admin@example.com", "admin1")

    with isolated_app.app_context():
        u = User.query.get(admin_u["id"])
        u.is_admin = True
        db.session.commit()
        review_id = BillMatchReview.query.first().id

    # Re-login admin to mint JWT with is_admin=True
    r_adm_login = client.post("/api/users/login", json={"email": "admin@example.com", "password": "StrongPassword123!"})
    h_admin = {"Authorization": f"Bearer {r_adm_login.get_json()['token']}"}

    # Unauthenticated -> 401; normal user -> 403
    for method, url in [
        ("GET", "/api/admin/ingestion/status"),
        ("GET", "/api/admin/ingestion/history"),
        ("GET", "/api/admin/match-reviews"),
        ("POST", f"/api/admin/match-reviews/{review_id}/resolve"),
    ]:
        if method == "GET":
            assert client.get(url).status_code == 401
            assert client.get(url, headers=h_normal).status_code == 403
        else:
            assert client.post(url, json={"status": "approved_merge"}).status_code == 401
            assert client.post(url, headers=h_normal, json={"status": "approved_merge"}).status_code == 403

    # Admin can inspect ingestion status & history cleanly
    r_st = client.get("/api/admin/ingestion/status", headers=h_admin)
    assert r_st.status_code == 200
    assert r_st.get_json()["scheduler"]["enabled"] is False
    assert r_st.get_json()["counts"]["pending_match_reviews"] == 1

    r_hist = client.get("/api/admin/ingestion/history", headers=h_admin)
    assert r_hist.status_code == 200
    assert r_hist.get_json()["count"] == 1

    r_rev = client.get("/api/admin/match-reviews?status=pending", headers=h_admin)
    assert r_rev.status_code == 200
    assert r_rev.get_json()["count"] == 1

    # Admin approves/rejects cleanly (including alias handling)
    r_res = client.post(
        f"/api/admin/match-reviews/{review_id}/resolve",
        headers=h_admin,
        json={"status": "approve"},
    )
    assert r_res.status_code == 200
    assert r_res.get_json()["review"]["status"] == "approved_merge"
