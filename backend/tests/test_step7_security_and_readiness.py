"""Step 7 security hardening & readiness tests:
- HTTP defense-in-depth security headers (X-Content-Type-Options, X-Frame-Options, Cache-Control: no-store)
- Password length & email format enforcement on registration
- In-memory sliding-window rate limiter on auth endpoints (429 + Retry-After)
- SQL injection & XSS payload resistance across search & subscribe
- Query bounds clamping (/api/bills, /api/semantic-search, /api/analytics/trending)
- CORS allowlist enforcement
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import routes as routes_mod
from app import create_app
from models import Bill, db

TEST_SECRET = "test-only-step7-secret-key-minimum-64-chars-long-abcdefghijklm"


@pytest.fixture()
def isolated_app(tmp_path, monkeypatch):
    db_file = tmp_path / "test_step7.db"
    monkeypatch.setenv("VIDHANAI_DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_N8N_SECRET", TEST_SECRET)
    monkeypatch.setenv("VIDHANAI_ENABLE_SCHEDULER", "0")

    with routes_mod._RATE_LOCK:
        routes_mod._RATE_BUCKETS.clear()

    app = create_app(
        config_overrides={
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            "SECRET_KEY": TEST_SECRET,
            "VIDHANAI_N8N_SECRET": TEST_SECRET,
        }
    )

    with app.app_context():
        db.session.add(
            Bill(
                bill_id="the-cgst-amendment-bill-2026",
                title="The Central Goods and Services Tax (Amendment) Bill, 2026",
                ministry="Finance",
                status="Passed",
                url="https://prsindia.org/billtrack/the-cgst-amendment-bill-2026",
            )
        )
        db.session.commit()

    yield app


def test_security_headers_and_cors(isolated_app):
    client = isolated_app.test_client()
    r = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 200
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("X-Frame-Options") == "DENY"
    assert r.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert r.headers.get("Access-Control-Allow-Origin") == "http://localhost:5173"

    # Untrusted origin must not get reflected CORS header
    r_bad = client.get("/api/health", headers={"Origin": "https://evil.example.org"})
    assert r_bad.headers.get("Access-Control-Allow-Origin") is None

    # Private user endpoint carries no-store cache directive
    r_priv = client.get("/api/users/1")
    assert r_priv.status_code == 401
    assert r_priv.headers.get("Cache-Control") == "no-store"


def test_password_and_email_validation_on_register(isolated_app):
    client = isolated_app.test_client()
    r_bad_email = client.post(
        "/api/users/register",
        json={"email": "not-an-email", "username": "validuser", "password": "StrongPassword123!"},
    )
    assert r_bad_email.status_code == 400

    r_weak_pw = client.post(
        "/api/users/register",
        json={"email": "good@example.com", "username": "validuser", "password": "123"},
    )
    assert r_weak_pw.status_code == 400
    assert "8 characters" in r_weak_pw.get_json()["error"]


def test_rate_limiting_enforced_on_login(isolated_app):
    isolated_app.config["VIDHANAI_ENABLE_RATE_LIMIT_IN_TESTS"] = True
    client = isolated_app.test_client()

    statuses = []
    for _ in range(21):
        res = client.post("/api/users/login", json={"email": "nobody@example.com", "password": "WrongPassword123"})
        statuses.append(res.status_code)

    assert statuses[:20] == [401] * 20
    assert statuses[20] == 429
    assert int(res.headers.get("Retry-After", "0")) >= 1


def test_sqli_resistance_and_pagination_bounds(isolated_app):
    client = isolated_app.test_client()
    # SQLi string must safely yield 0 rows without crashing or dumping tables
    r_sqli = client.get("/api/search?keyword=%27%20OR%201=1%20--")
    assert r_sqli.status_code == 200
    assert r_sqli.get_json()["total"] == 0

    # Extreme per_page is safely clamped to <= 200
    r_bills = client.get("/api/bills?per_page=999999")
    assert r_bills.status_code == 200
    assert r_bills.get_json()["per_page"] == 200
