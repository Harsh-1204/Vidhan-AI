"""Step 5 regression tests: subscriptions, historical notification preservation,
failed delivery + retry + idempotency, status/amendment alerts, instant/daily/weekly
frequency grouping, n8n shared-secret auth, and workflow JSON integrity.

Runs strictly against isolated temporary SQLite databases (no emails sent).
"""
from __future__ import annotations

import datetime
import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import ai_service
from app import create_app
from models import Bill, BillContent, BillNotification, BillSummary, BillVersion, User, UserSubscription, db
from services.pdf_extractor import hash_normalized_text

TEST_SECRET = "test-only-step5-secret-key-minimum-64-chars-long-abcdefghijklm"


@pytest.fixture()
def isolated_app(tmp_path, monkeypatch):
    db_file = tmp_path / "test_step5.db"
    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_N8N_SECRET", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_ENABLE_SCHEDULER", "0")
    monkeypatch.setattr(ai_service, "_get_groq_client", lambda: None)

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
            ministry="Finance",
            status="Introduced",
            url="https://prsindia.org/billtrack/the-cgst-amendment-bill-2026",
            date_scraped=datetime.datetime.utcnow() - datetime.timedelta(days=5),
        )
        b2 = Bill(
            bill_id="the-anti-doping-amendment-bill-2026",
            title="The National Anti-Doping (Amendment) Bill, 2026",
            ministry="Youth Affairs and Sports",
            status="Pending",
            url="https://prsindia.org/billtrack/the-anti-doping-amendment-bill-2026",
            date_scraped=datetime.datetime.utcnow() - datetime.timedelta(days=5),
        )
        db.session.add_all([b1, b2])
        db.session.flush()
        db.session.add_all([
            BillContent(
                bill_id=b1.id,
                full_text=(
                    "1. Short title and commencement.\n"
                    "This Act may be called the Central Goods and Services Tax (Amendment) Act, 2026.\n\n"
                    "2. Amendment of section 9.\n"
                    "In the Central Goods and Services Tax Act, 2017, section 9(5) applies to intra-State electronic commerce supplies up to Rs. 100 crore."
                ),
                sections=[],
                paragraphs=[],
            ),
            BillContent(
                bill_id=b2.id,
                full_text="1. Short title.\n2. Appellate anti-doping review panels.",
                sections=[],
                paragraphs=[],
            ),
            BillSummary(
                bill_id=b1.id,
                summary="CGST summary citing section 9(5) e-commerce operator tax liability.",
                summary_type="extractive",
                model_version="rule_based_extractive_v2",
            ),
            BillSummary(
                bill_id=b2.id,
                summary="Anti-Doping summary establishing appellate review mechanisms.",
                summary_type="extractive",
                model_version="rule_based_extractive_v2",
            ),
            BillVersion(
                bill_id=b1.id,
                version_number=1,
                document_stage="introduced",
                source_name="sansad",
                full_text=(
                    "1. Short title and commencement.\n"
                    "This Act may be called the Central Goods and Services Tax (Amendment) Act, 2026.\n\n"
                    "2. Amendment of section 9.\n"
                    "In the Central Goods and Services Tax Act, 2017, section 9(5) applies to intra-State electronic commerce supplies up to Rs. 100 crore."
                ),
                content_hash=hash_normalized_text(
                    "1. Short title and commencement.\n"
                    "This Act may be called the Central Goods and Services Tax (Amendment) Act, 2026.\n\n"
                    "2. Amendment of section 9.\n"
                    "In the Central Goods and Services Tax Act, 2017, section 9(5) applies to intra-State electronic commerce supplies up to Rs. 100 crore."
                ),
            ),
        ])
        db.session.commit()

    yield app


def _register_and_login(client, email, username):
    reg = client.post(
        "/api/users/register",
        json={"email": email, "username": username, "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201, reg.get_json()
    data = reg.get_json()
    return data["user"], {"Authorization": f"Bearer {data['token']}"}


def test_legacy_bill_notifications_migration_preserves_history(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy_step5.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(120), username VARCHAR(80), password_hash VARCHAR(255))")
    conn.execute("CREATE TABLE bills (id INTEGER PRIMARY KEY, bill_id VARCHAR(200), title VARCHAR(500))")
    conn.execute("CREATE TABLE user_subscriptions (id INTEGER PRIMARY KEY, email VARCHAR(200))")
    conn.execute(
        """
        CREATE TABLE bill_notifications (
            id INTEGER NOT NULL PRIMARY KEY,
            subscription_id INTEGER NOT NULL,
            bill_id INTEGER NOT NULL,
            matched_keywords JSON,
            summary_sent TEXT,
            bill_status VARCHAR(100),
            email_sent BOOLEAN,
            email_sent_at DATETIME,
            email_opened BOOLEAN,
            email_clicked BOOLEAN,
            created_at DATETIME,
            CONSTRAINT unique_subscription_bill UNIQUE (subscription_id, bill_id),
            FOREIGN KEY(subscription_id) REFERENCES user_subscriptions(id),
            FOREIGN KEY(bill_id) REFERENCES bills(id)
        )
        """
    )
    conn.execute("INSERT INTO bills (id, bill_id, title) VALUES (5, 'bill-5', 'Legacy Bill 5')")
    conn.execute("INSERT INTO user_subscriptions (id, email) VALUES (1, 'user@example.com')")
    conn.execute(
        "INSERT INTO bill_notifications (id, subscription_id, bill_id, matched_keywords, summary_sent, bill_status, email_sent, email_sent_at, created_at) "
        "VALUES (1, 1, 5, '[\"Explicit Request\"]', 'Welcome summary', 'Pending', 1, '2026-12-24 10:00:00', '2026-12-24 09:59:00')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_N8N_SECRET", TEST_SECRET)
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}", "SECRET_KEY": TEST_SECRET})

    conn = sqlite3.connect(str(db_file))
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    row = conn.execute(
        "SELECT id, notification_type, delivery_status, idempotency_key, email_sent FROM bill_notifications WHERE id=1"
    ).fetchone()
    assert row == (1, "welcome", "sent", "sub:1:bill:5:welcome:id:1", 1)
    ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name='bill_notifications'").fetchone()[0]
    assert "unique_subscription_bill" not in ddl
    conn.close()


def test_subscription_creation_updates_duplicates_and_unsubscribe(isolated_app):
    client = isolated_app.test_client()
    alice, h_alice = _register_and_login(client, "alice@example.com", "alice1")

    with isolated_app.app_context():
        bills = {b.bill_id: b.id for b in Bill.query.all()}
    id1 = bills["the-cgst-amendment-bill-2026"]
    id2 = bills["the-anti-doping-amendment-bill-2026"]

    # Empty new subscription rejected
    r_empty = client.post("/api/subscribe", headers=h_alice, json={"email": alice["email"], "specific_bills": []})
    assert r_empty.status_code == 400

    # Subscribe Bill A (preserving Bill A + welcome notification)
    r1 = client.post(
        "/api/subscribe",
        headers=h_alice,
        json={"email": alice["email"], "specific_bills": [id1], "keywords": ["tax"], "ministries": ["Finance"], "email_frequency": "daily"},
    )
    assert r1.status_code == 201
    j1 = r1.get_json()
    assert j1["welcome_alerts_count"] == 1
    assert j1["subscription"]["specific_bills"] == [id1]
    assert j1["subscription"]["email_frequency"] == "daily"

    # Subscribe Bill B -> must preserve Bill A, keywords, ministries!
    r2 = client.post(
        "/api/subscribe",
        headers=h_alice,
        json={"email": alice["email"], "specific_bills": [id2]},
    )
    assert r2.status_code == 200
    j2 = r2.get_json()
    assert j2["subscription"]["specific_bills"] == [id1, id2]
    assert j2["subscription"]["keywords"] == ["tax"]
    assert j2["subscription"]["ministries"] == ["Finance"]
    assert j2["welcome_alerts_count"] == 1

    # Duplicate subscribe to Bill A -> no duplicate notification created or resent
    r_dup = client.post(
        "/api/subscribe",
        headers=h_alice,
        json={"email": alice["email"], "specific_bills": [id1]},
    )
    assert r_dup.status_code == 200
    assert r_dup.get_json()["welcome_alerts_count"] == 0

    # Untrack only Bill A via /api/unsubscribe {bill_id}
    r_rm = client.post("/api/unsubscribe", headers=h_alice, json={"email": alice["email"], "bill_id": id1})
    assert r_rm.status_code == 200
    assert r_rm.get_json()["subscription"]["specific_bills"] == [id2]
    assert r_rm.get_json()["subscription"]["is_active"] is True

    # Global unsubscribe pauses is_active while preserving history
    r_unsub = client.post("/api/unsubscribe", headers=h_alice, json={"email": alice["email"]})
    assert r_unsub.status_code == 200
    assert r_unsub.get_json()["subscription"]["is_active"] is False

    subs = client.get("/api/subscriptions", headers=h_alice).get_json()["subscriptions"]
    assert len(subs[0]["notifications"]) == 2


def test_delivery_tracking_failure_retry_and_idempotency(isolated_app):
    client = isolated_app.test_client()
    alice, h_alice = _register_and_login(client, "alice@example.com", "alice1")
    bob, h_bob = _register_and_login(client, "bob@example.com", "bob1")

    with isolated_app.app_context():
        b_id = Bill.query.first().id

    r_sub = client.post("/api/subscribe", headers=h_alice, json={"email": alice["email"], "specific_bills": [b_id]})
    nid = r_sub.get_json()["welcome_alerts"][0]["notification_id"]

    # Auth enforcement on failed / retry / sent
    assert client.post(f"/api/notifications/{nid}/failed", json={"error": "smtp down"}).status_code == 401
    assert client.post(f"/api/notifications/{nid}/failed", headers=h_bob, json={"error": "spoof"}).status_code == 403
    assert client.post(f"/api/notifications/{nid}/retry", headers=h_bob, json={}).status_code == 403

    # Record failure via n8n shared secret
    r_fail = client.post(
        f"/api/notifications/{nid}/failed",
        headers={"X-VidhanAI-Secret": TEST_SECRET},
        json={"error": "SMTP 535 Authentication failed"},
    )
    assert r_fail.status_code == 200
    nf = r_fail.get_json()["notification"]
    assert nf["delivery_status"] == "failed"
    assert nf["retry_count"] == 1
    assert "535" in nf["delivery_error"]
    assert nf["email_sent"] is False

    # Owner triggers safe retry
    r_retry = client.post(f"/api/notifications/{nid}/retry", headers=h_alice)
    assert r_retry.status_code == 200
    jr = r_retry.get_json()
    assert jr["already_sent"] is False
    assert jr["notification"]["delivery_status"] == "pending"
    assert len(jr["welcome_alerts"]) == 1

    # Confirm delivery via n8n secret
    r_sent = client.post(
        f"/api/notifications/{nid}/sent",
        headers={"X-VidhanAI-Secret": TEST_SECRET},
        json={"delivery_confirmed": True},
    )
    assert r_sent.status_code == 200
    assert r_sent.get_json()["already_sent"] is False
    sent_at_1 = r_sent.get_json()["notification"]["email_sent_at"]
    assert sent_at_1 is not None

    # Idempotency: second /sent leaves email_sent_at unchanged
    r_sent2 = client.post(
        f"/api/notifications/{nid}/sent",
        headers={"X-VidhanAI-Secret": TEST_SECRET},
        json={"delivery_confirmed": True},
    )
    assert r_sent2.status_code == 200
    assert r_sent2.get_json()["already_sent"] is True
    assert r_sent2.get_json()["notification"]["email_sent_at"] == sent_at_1

    # Late /failed and /retry cannot downgrade or resend an already-delivered notification
    r_late_fail = client.post(
        f"/api/notifications/{nid}/failed",
        headers={"X-VidhanAI-Secret": TEST_SECRET},
        json={"error": "timeout"},
    )
    assert r_late_fail.get_json()["notification"]["delivery_status"] == "sent"
    r_dup_retry = client.post(f"/api/notifications/{nid}/retry", headers=h_alice)
    assert r_dup_retry.get_json()["already_sent"] is True
    assert r_dup_retry.get_json()["welcome_alerts"] == []


def test_history_preserved_on_status_and_amendment_alerts(isolated_app):
    client = isolated_app.test_client()
    alice, h_alice = _register_and_login(client, "alice@example.com", "alice1")

    with isolated_app.app_context():
        cgst = Bill.query.filter_by(bill_id="the-cgst-amendment-bill-2026").first()
        cgst_id = cgst.id

    r_sub = client.post("/api/subscribe", headers=h_alice, json={"email": alice["email"], "specific_bills": [cgst_id]})
    welcome_nid = r_sub.get_json()["welcome_alerts"][0]["notification_id"]
    client.post(f"/api/notifications/{welcome_nid}/sent", headers={"X-VidhanAI-Secret": TEST_SECRET}, json={})

    # Status change: Introduced -> Passed
    with isolated_app.app_context():
        b = Bill.query.get(cgst_id)
        b.status = "Passed"
        db.session.commit()

    r_chk1 = client.post("/api/check-new-bills", headers={"X-VidhanAI-Secret": TEST_SECRET}, json={"lookback_hours": 1})
    assert r_chk1.status_code == 200
    j1 = r_chk1.get_json()
    assert j1["alerts_count"] == 1
    assert j1["alerts"][0]["alert_type"] == "status_update"
    assert j1["alerts"][0]["previous_status"] == "Introduced"
    assert j1["alerts"][0]["notification_id"] != welcome_nid

    # Verify welcome row was NOT overwritten!
    hist1 = client.get("/api/subscriptions", headers=h_alice).get_json()["subscriptions"][0]["notifications"]
    assert len(hist1) == 2
    types = {n["id"]: n["notification_type"] for n in hist1}
    assert types[welcome_nid] == "welcome"
    assert any(n["notification_type"] == "status_update" for n in hist1)
    assert any(n["notification_type"] == "welcome" and n["email_sent"] is True for n in hist1)

    # Genuine substantive amendment detected against BillVersion v1
    with isolated_app.app_context():
        c = BillContent.query.filter_by(bill_id=cgst_id).first()
        c.full_text = (
            "1. Short title and commencement.\n"
            "This Act may be called the Central Goods and Services Tax (Amendment) Act, 2026.\n\n"
            "2. Amendment of section 9.\n"
            "In the Central Goods and Services Tax Act, 2017, section 9(5) penalty threshold is raised to Rs. 500 crore effective 1 April 2027.\n\n"
            "3. Digital compliance audits.\n"
            "Electronic commerce operators shall submit quarterly compliance returns within 30 days."
        )
        db.session.commit()

    r_chk2 = client.post("/api/check-new-bills", headers={"X-VidhanAI-Secret": TEST_SECRET}, json={"lookback_hours": 1})
    j2 = r_chk2.get_json()
    assert any(a["alert_type"] == "amendment_update" for a in j2["alerts"])

    # Repeat tick must NOT generate duplicates (idempotency!)
    r_chk3 = client.post("/api/check-new-bills", headers={"X-VidhanAI-Secret": TEST_SECRET}, json={"lookback_hours": 1})
    assert r_chk3.get_json()["alerts_count"] == 0


def test_frequency_grouping_daily_weekly_and_period_idempotency(isolated_app):
    client = isolated_app.test_client()
    daily_u, h_daily = _register_and_login(client, "daily@example.com", "daily1")
    weekly_u, h_weekly = _register_and_login(client, "weekly@example.com", "weekly1")
    instant_u, h_instant = _register_and_login(client, "instant@example.com", "instant1")

    client.post("/api/subscribe", headers=h_daily, json={"email": daily_u["email"], "keywords": ["solar"], "email_frequency": "daily"})
    client.post("/api/subscribe", headers=h_weekly, json={"email": weekly_u["email"], "keywords": ["solar"], "email_frequency": "weekly"})
    client.post("/api/subscribe", headers=h_instant, json={"email": instant_u["email"], "keywords": ["solar"], "email_frequency": "instant"})

    now = datetime.datetime.utcnow()
    with isolated_app.app_context():
        sub_w = UserSubscription.query.filter_by(email=weekly_u["email"]).first()
        sub_w.last_notified = now - datetime.timedelta(days=2)  # NOT due yet (within 7d)
        sub_d = UserSubscription.query.filter_by(email=daily_u["email"]).first()
        sub_d.last_notified = now - datetime.timedelta(hours=25)  # DUE!

        for idx in (1, 2):
            nb = Bill(
                bill_id=f"solar-bill-{idx}-2026",
                title=f"The Solar Energy Storage Bill {idx}, 2026",
                ministry="New and Renewable Energy",
                status="Introduced",
                url=f"https://prsindia.org/billtrack/solar-bill-{idx}-2026",
                date_scraped=now - datetime.timedelta(minutes=10),
            )
            db.session.add(nb)
            db.session.flush()
            db.session.add(BillSummary(bill_id=nb.id, summary=f"Solar summary {idx}", summary_type="extractive"))
        db.session.commit()

    r = client.post("/api/check-new-bills", headers={"X-VidhanAI-Secret": TEST_SECRET}, json={"lookback_hours": 1})
    assert r.status_code == 200
    data = r.get_json()

    daily_alerts = [a for a in data["alerts"] if a["email"] == daily_u["email"]]
    weekly_alerts = [a for a in data["alerts"] if a["email"] == weekly_u["email"]]
    instant_alerts = [a for a in data["alerts"] if a["email"] == instant_u["email"]]

    # Instant gets 2 individual alerts; Daily gets 1 grouped digest; Weekly held by frequency window
    assert len(instant_alerts) == 2
    assert len(daily_alerts) == 1
    assert daily_alerts[0]["alert_type"] == "daily_digest"
    assert daily_alerts[0]["digest_count"] == 2
    assert len(daily_alerts[0]["notification_ids"]) == 2
    assert len(weekly_alerts) == 0

    # Mark daily digest sent via primary + notification_ids
    d_alert = daily_alerts[0]
    r_dsent = client.post(
        f"/api/notifications/{d_alert['notification_id']}/sent",
        headers={"X-VidhanAI-Secret": TEST_SECRET},
        json={"notification_ids": d_alert["notification_ids"]},
    )
    assert r_dsent.status_code == 200
    assert r_dsent.get_json()["updated_count"] == 2

    # Another matching bill arriving later the same day must be queued, NOT emailed immediately!
    with isolated_app.app_context():
        nb3 = Bill(
            bill_id="solar-bill-3-2026",
            title="The Solar Rooftop Subsidy Bill 3, 2026",
            ministry="New and Renewable Energy",
            status="Introduced",
            url="https://prsindia.org/billtrack/solar-bill-3-2026",
            date_scraped=datetime.datetime.utcnow(),
        )
        db.session.add(nb3)
        db.session.flush()
        db.session.add(BillSummary(bill_id=nb3.id, summary="Solar summary 3", summary_type="extractive"))
        # Move weekly last_notified to 8 days ago so weekly digest fires now with all 3 bills grouped
        sub_w = UserSubscription.query.filter_by(email=weekly_u["email"]).first()
        sub_w.last_notified = datetime.datetime.utcnow() - datetime.timedelta(days=8)
        db.session.commit()

    r2 = client.post("/api/check-new-bills", headers={"X-VidhanAI-Secret": TEST_SECRET}, json={"lookback_hours": 1})
    data2 = r2.get_json()
    assert [a for a in data2["alerts"] if a["email"] == daily_u["email"]] == []
    weekly_now = [a for a in data2["alerts"] if a["email"] == weekly_u["email"]]
    assert len(weekly_now) == 1
    assert weekly_now[0]["alert_type"] == "weekly_digest"
    assert weekly_now[0]["digest_count"] == 3


def test_n8n_workflow_json_definitions_valid_and_safe():
    wf_welcome = json.loads((REPO_ROOT / "n8n-workflows" / "welcome-email-workflow.json").read_text(encoding="utf-8"))
    wf_alerts = json.loads((REPO_ROOT / "n8n-workflows" / "new-bill-alerts-workflow.json").read_text(encoding="utf-8"))

    for wf in (wf_welcome, wf_alerts):
        assert wf.get("active") is False
        raw = json.dumps(wf)
        assert "vidhanai-dev-secret" not in raw
        names = {n["name"] for n in wf["nodes"]}
        assert "Mark notification sent" in names
        assert "Mark notification failed" in names
        assert "/notifications/{{ $json.notification_id }}/sent" in raw
        assert "/notifications/{{ $json.notification_id }}/failed" in raw

    # Alerts workflow Code node handles grouped digests & single updates
    code_node = next(n for n in wf_alerts["nodes"] if n["name"] == "Build alert emails")
    js = code_node["parameters"]["jsCode"]
    assert "daily_digest" in js and "weekly_digest" in js
    assert "notification_ids" in js
