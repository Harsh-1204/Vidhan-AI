"""Comprehensive security & authentication regression suite (Step 1).

Runs strictly against an isolated temporary SQLite database; never touches
production regulation_alert.db or ChromaDB.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path

import jwt
import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import create_app
from models import Bill, BillNotification, User, UserFavorite, UserReadingHistory, UserSubscription, db

TEST_SECRET = "test-only-super-secure-jwt-signing-key-64-chars-minimum-abcdefgh"
TEST_N8N_SECRET = "test-only-n8n-shared-secret-token-64-chars-minimum-1234567890"


@pytest.fixture()
def isolated_app(tmp_path, monkeypatch):
    """Create an isolated Flask app backed by a temporary SQLite DB."""
    db_file = tmp_path / "test_security.db"
    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_N8N_SECRET", TEST_N8N_SECRET)
    monkeypatch.setenv("VIDHANAI_ENABLE_SCHEDULER", "0")

    app = create_app(
        config_overrides={
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            "SECRET_KEY": TEST_SECRET,
            "VIDHANAI_N8N_SECRET": TEST_N8N_SECRET,
        }
    )

    with app.app_context():
        bill = Bill(
            bill_id="sample-security-bill-2026",
            title="Sample Security Test Bill, 2026",
            ministry="Law and Justice",
            status="Pending",
            url="https://prsindia.org/billtrack/sample-security-bill-2026",
        )
        db.session.add(bill)
        db.session.commit()

    yield app


@pytest.fixture()
def client(isolated_app):
    return isolated_app.test_client()


def _register_and_login(client, email: str, username: str, password: str = "StrongPass123!"):
    reg = client.post(
        "/api/users/register",
        json={"email": email, "username": username, "password": password},
    )
    assert reg.status_code == 201, reg.get_data(as_text=True)
    reg_data = reg.get_json()
    assert reg_data["success"] is True
    assert reg_data["token"]

    login = client.post(
        "/api/users/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.get_data(as_text=True)
    login_data = login.get_json()
    return login_data["user"], login_data["token"]


def test_secret_key_required_and_default_rejected(tmp_path, monkeypatch):
    """create_app must fail closed when SECRET_KEY is missing, short, or default."""
    db_file = tmp_path / "secret_check.db"
    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("VIDHANAI_ENABLE_SCHEDULER", "0")

    for bad in ("", "short", "vidhanai-dev-secret-change-me"):
        monkeypatch.setenv("SECRET_KEY", bad)
        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            create_app(config_overrides={"SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}"})


def test_jwt_issue_claims_and_tamper_rejection(client, isolated_app):
    """Verify issued tokens are valid HS256 JWTs and tampered/expired tokens return 401."""
    user, token = _register_and_login(client, "alice@example.com", "alice")

    # Standard 3-segment JWT signed with HS256
    assert token.count(".") == 2
    decoded = jwt.decode(
        token,
        TEST_SECRET,
        algorithms=["HS256"],
        issuer="vidhanai",
        options={"require": ["sub", "email", "exp", "iat", "iss"]},
    )
    assert decoded["sub"] == str(user["id"])
    assert decoded["email"] == "alice@example.com"
    assert decoded["is_admin"] is False

    # Case-insensitive duplicate email/username registration must fail cleanly
    dup = client.post(
        "/api/users/register",
        json={"email": "ALICE@example.com", "username": "alice2", "password": "StrongPass123!"},
    )
    assert dup.status_code == 400

    # Wrong signature -> 401
    bad_sig_token = jwt.encode(
        {
            "iss": "vidhanai",
            "sub": str(user["id"]),
            "user_id": user["id"],
            "email": "alice@example.com",
            "iat": datetime.datetime.utcnow(),
            "exp": datetime.datetime.utcnow() + datetime.timedelta(hours=1),
        },
        "wrong-secret-key-0000000000000000000000000000",
        algorithm="HS256",
    )
    assert client.get(f"/api/users/{user['id']}", headers={"Authorization": f"Bearer {bad_sig_token}"}).status_code == 401

    # Expired token -> 401
    expired_token = jwt.encode(
        {
            "iss": "vidhanai",
            "sub": str(user["id"]),
            "user_id": user["id"],
            "email": "alice@example.com",
            "iat": datetime.datetime.utcnow() - datetime.timedelta(days=10),
            "exp": datetime.datetime.utcnow() - datetime.timedelta(days=1),
        },
        TEST_SECRET,
        algorithm="HS256",
    )
    assert client.get(f"/api/users/{user['id']}", headers={"Authorization": f"Bearer {expired_token}"}).status_code == 401

    # Malformed token -> 401
    assert client.get(f"/api/users/{user['id']}", headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401


def test_user_endpoints_require_auth_and_ownership(client, isolated_app):
    """Every /api/users/<id>* endpoint enforces 401 unauth and 403 cross-user."""
    alice, alice_tok = _register_and_login(client, "alice@example.com", "alice")
    bob, bob_tok = _register_and_login(client, "bob@example.com", "bob")
    aid = alice["id"]

    with isolated_app.app_context():
        bill = Bill.query.first()
        bill_pk = bill.id
        db.session.add(UserReadingHistory(user_id=aid, bill_id=bill_pk, source="search"))
        db.session.commit()

    endpoints = [
        ("GET", f"/api/users/{aid}", None),
        ("GET", f"/api/users/{aid}/analytics", None),
        ("GET", f"/api/users/{aid}/favorites", None),
        ("POST", f"/api/users/{aid}/favorites", {"bill_id": bill_pk}),
        ("GET", f"/api/users/{aid}/history", None),
        ("PUT", f"/api/users/{aid}/history/{bill_pk}", {"time_spent_seconds": 30}),
        ("GET", f"/api/users/{aid}/searches", None),
    ]

    # Unauthenticated -> 401
    for method, path, body in endpoints:
        resp = client.open(path, method=method, json=body)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"

    # Cross-user (Bob -> Alice) -> 403
    bob_headers = {"Authorization": f"Bearer {bob_tok}"}
    for method, path, body in endpoints:
        resp = client.open(path, method=method, json=body, headers=bob_headers)
        assert resp.status_code == 403, f"Cross-user {method} {path} returned {resp.status_code}"

    # Even Admin cannot access another user's private user endpoints -> 403
    with isolated_app.app_context():
        bob_obj = User.query.get(bob["id"])
        bob_obj.is_admin = True
        db.session.commit()
    assert client.get(f"/api/users/{aid}", headers=bob_headers).status_code == 403

    # Owner (Alice) -> 200 / 201
    alice_headers = {"Authorization": f"Bearer {alice_tok}"}
    assert client.get(f"/api/users/{aid}", headers=alice_headers).status_code == 200
    assert client.get(f"/api/users/{aid}/analytics", headers=alice_headers).status_code == 200
    add_fav = client.post(f"/api/users/{aid}/favorites", json={"bill_id": bill_pk}, headers=alice_headers)
    assert add_fav.status_code == 201
    fav_id = add_fav.get_json()["favorite_id"]
    assert client.get(f"/api/users/{aid}/favorites", headers=alice_headers).status_code == 200
    assert client.get(f"/api/users/{aid}/history", headers=alice_headers).status_code == 200
    assert client.put(f"/api/users/{aid}/history/{bill_pk}", json={"time_spent_seconds": 45}, headers=alice_headers).status_code == 200
    assert client.get(f"/api/users/{aid}/searches", headers=alice_headers).status_code == 200

    # DELETE /api/favorites/<favorite_id> checks 401, 403, and 200 owner
    assert client.delete(f"/api/favorites/{fav_id}").status_code == 401
    assert client.delete(f"/api/favorites/{fav_id}", headers=bob_headers).status_code == 403
    assert client.delete(f"/api/favorites/{fav_id}", headers=alice_headers).status_code == 200
    assert client.delete(f"/api/favorites/{fav_id}", headers=alice_headers).status_code == 404


def test_user_id_spoofing_blocked_on_search_and_bill_view(client, isolated_app):
    """Passing ?user_id=<other> unauthenticated or as wrong user returns 401/403 while anonymous stays 200."""
    alice, _ = _register_and_login(client, "alice@example.com", "alice")
    _, bob_tok = _register_and_login(client, "bob@example.com", "bob")

    with isolated_app.app_context():
        bill_pk = Bill.query.first().id

    # Anonymous browse/search still public
    assert client.get(f"/api/bills/{bill_pk}").status_code == 200
    assert client.get("/api/search?keyword=Security").status_code == 200

    # Spoofed user_id unauthenticated -> 401
    assert client.get(f"/api/bills/{bill_pk}?user_id={alice['id']}").status_code == 401
    assert client.get(f"/api/search?keyword=Security&user_id={alice['id']}").status_code == 401

    # Spoofed user_id cross-user -> 403
    bob_headers = {"Authorization": f"Bearer {bob_tok}"}
    assert client.get(f"/api/bills/{bill_pk}?user_id={alice['id']}", headers=bob_headers).status_code == 403
    assert client.get(f"/api/search?keyword=Security&user_id={alice['id']}", headers=bob_headers).status_code == 403


def test_n8n_shared_secret_protects_check_new_bills_and_notifications_sent(client, isolated_app):
    """Shared-secret auth protects /check-new-bills and /notifications/<id>/sent cleanly."""
    alice, alice_tok = _register_and_login(client, "alice@example.com", "alice")
    bob, bob_tok = _register_and_login(client, "bob@example.com", "bob")

    with isolated_app.app_context():
        bill = Bill.query.first()
        sub = UserSubscription(email="alice@example.com", specific_bills=[bill.id], is_active=True)
        db.session.add(sub)
        db.session.flush()
        notif1 = BillNotification(subscription_id=sub.id, bill_id=bill.id, email_sent=False)
        db.session.add(notif1)
        db.session.commit()
        nid1 = notif1.id

    # /api/check-new-bills
    assert client.post("/api/check-new-bills", json={"lookback_hours": 1}).status_code == 401
    assert client.post(
        "/api/check-new-bills",
        json={"lookback_hours": 1},
        headers={"Authorization": f"Bearer {alice_tok}"},
    ).status_code == 403
    assert client.post(
        "/api/check-new-bills",
        json={"lookback_hours": 1},
        headers={"X-VidhanAI-Secret": "wrong-secret"},
    ).status_code == 403
    ok_n8n = client.post(
        "/api/check-new-bills",
        json={"lookback_hours": 1},
        headers={"X-VidhanAI-Secret": TEST_N8N_SECRET},
    )
    assert ok_n8n.status_code == 200
    assert ok_n8n.get_json()["success"] is True

    # /api/notifications/<id>/sent
    assert client.post(f"/api/notifications/{nid1}/sent", json={}).status_code == 401
    assert client.post(
        f"/api/notifications/{nid1}/sent",
        json={},
        headers={"X-VidhanAI-Secret": "wrong-secret"},
    ).status_code == 403
    assert client.post(
        f"/api/notifications/{nid1}/sent",
        json={},
        headers={"Authorization": f"Bearer {bob_tok}"},
    ).status_code == 403

    # Owning user fallback works (frontend fallback if n8n callback failed)
    owner_ok = client.post(
        f"/api/notifications/{nid1}/sent",
        json={"delivery_confirmed": True},
        headers={"Authorization": f"Bearer {alice_tok}"},
    )
    assert owner_ok.status_code == 200
    assert owner_ok.get_json()["notification"]["email_sent"] is True

    # n8n shared secret also succeeds & stays idempotent
    n8n_cb = client.post(
        f"/api/notifications/{nid1}/sent",
        json={"delivery_confirmed": True},
        headers={"X-VidhanAI-Secret": TEST_N8N_SECRET},
    )
    assert n8n_cb.status_code == 200
    assert n8n_cb.get_json()["already_sent"] is True
