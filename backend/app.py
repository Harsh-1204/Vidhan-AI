"""
VidhanAI Flask application factory.

Run with:  python app.py   (from the backend/ directory)
Gunicorn:  gunicorn -w 4 -b 0.0.0.0:5000 app:create_app()

The factory pattern (``create_app``) is required because several setup scripts
already do ``from app import create_app`` (e.g. fetch_all_bill_data.py), so
this module's public contract is the ``create_app`` callable.

Configuration precedence (later wins):
    1. baked-in defaults below
    2. backend/config.py  (if it ever gets populated - currently empty)
    3. environment variables
    4. backend/.env  (loaded by python-dotenv if present)
"""
from __future__ import annotations

import os
from pathlib import Path

from flask import Flask, jsonify, request
from flask_cors import CORS

# Load backend/.env (GROQ_API_KEY, SECRET_KEY, DATABASE_URI, ...) if present.
# The pipeline scripts and the Flask app rely on these; silently skipping the
# load means the Groq summarizer never gets a key and silently degrades.
try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - python-dotenv is in requirements
    load_dotenv = None

_BACKEND_ENV = Path(__file__).resolve().parent / ".env"
if load_dotenv is not None and _BACKEND_ENV.exists():
    load_dotenv(_BACKEND_ENV)

try:
    import models
    from models import db
except ImportError:  # pragma: no cover - only matters if cwd is wrong
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import models  # type: ignore
    from models import db  # type: ignore


BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BACKEND_DIR / "instance" / "regulation_alert.db"


def _ensure_notification_schema(engine) -> None:
    """Idempotent additive migration for bill_notifications.

    Preserves all existing notification rows & IDs while:
      1. Replacing legacy UNIQUE(subscription_id, bill_id) with historical
         per-event rows keyed by idempotency_key (never overwriting welcome history).
      2. Adding notification_type, delivery_status, delivery_error, retry_count,
         last_attempt_at, and idempotency_key.
    """
    raw_conn = engine.raw_connection()
    try:
        cur = raw_conn.cursor()
        row = cur.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='bill_notifications'"
        ).fetchone()
        if not row or not row[0]:
            return
        ddl = row[0]
        cols = {c[1] for c in cur.execute("PRAGMA table_info(bill_notifications)").fetchall()}
        needed = {
            "notification_type",
            "delivery_status",
            "delivery_error",
            "retry_count",
            "last_attempt_at",
            "idempotency_key",
        }
        needs_rebuild = ("unique_subscription_bill" in ddl) or not needed.issubset(cols)
        if not needs_rebuild:
            return

        cur.execute("PRAGMA foreign_keys=OFF;")
        cur.execute("BEGIN;")
        cur.execute("DROP TABLE IF EXISTS bill_notifications_v2;")
        cur.execute(
            """
            CREATE TABLE bill_notifications_v2 (
                id INTEGER NOT NULL PRIMARY KEY,
                subscription_id INTEGER NOT NULL REFERENCES user_subscriptions(id),
                bill_id INTEGER NOT NULL REFERENCES bills(id),
                notification_type VARCHAR(40) DEFAULT 'welcome',
                matched_keywords JSON,
                summary_sent TEXT,
                bill_status VARCHAR(100),
                idempotency_key VARCHAR(220),
                delivery_status VARCHAR(20) DEFAULT 'pending',
                delivery_error TEXT,
                retry_count INTEGER DEFAULT 0,
                last_attempt_at DATETIME,
                email_sent BOOLEAN DEFAULT 0,
                email_sent_at DATETIME,
                email_opened BOOLEAN DEFAULT 0,
                email_clicked BOOLEAN DEFAULT 0,
                created_at DATETIME
            );
            """
        )

        # Preserve every existing row verbatim while backfilling new columns.
        notif_type_expr = "COALESCE(notification_type, 'welcome')" if "notification_type" in cols else "'welcome'"
        status_expr = (
            "COALESCE(delivery_status, CASE WHEN email_sent=1 THEN 'sent' ELSE 'pending' END)"
            if "delivery_status" in cols
            else "CASE WHEN email_sent=1 THEN 'sent' ELSE 'pending' END"
        )
        err_expr = "delivery_error" if "delivery_error" in cols else "NULL"
        retry_expr = "COALESCE(retry_count, 0)" if "retry_count" in cols else "0"
        attempt_expr = "last_attempt_at" if "last_attempt_at" in cols else "email_sent_at"
        idem_expr = (
            "COALESCE(idempotency_key, 'sub:' || subscription_id || ':bill:' || bill_id || ':id:' || id)"
            if "idempotency_key" in cols
            else "('sub:' || subscription_id || ':bill:' || bill_id || ':welcome:id:' || id)"
        )

        cur.execute(
            f"""
            INSERT INTO bill_notifications_v2 (
                id, subscription_id, bill_id, notification_type, matched_keywords,
                summary_sent, bill_status, idempotency_key, delivery_status,
                delivery_error, retry_count, last_attempt_at,
                email_sent, email_sent_at, email_opened, email_clicked, created_at
            )
            SELECT
                id, subscription_id, bill_id, {notif_type_expr}, matched_keywords,
                summary_sent, bill_status, {idem_expr}, {status_expr},
                {err_expr}, {retry_expr}, {attempt_expr},
                email_sent, email_sent_at, email_opened, email_clicked, created_at
            FROM bill_notifications;
            """
        )
        cur.execute("DROP TABLE bill_notifications;")
        cur.execute("ALTER TABLE bill_notifications_v2 RENAME TO bill_notifications;")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_bill_notifications_subscription_id ON bill_notifications (subscription_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_bill_notifications_bill_id ON bill_notifications (bill_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_bill_notifications_notification_type ON bill_notifications (notification_type);")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_bill_notifications_delivery_status ON bill_notifications (delivery_status);")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_bill_notifications_email_sent ON bill_notifications (email_sent);")
        cur.execute("CREATE INDEX IF NOT EXISTS ix_bill_notifications_created_at ON bill_notifications (created_at);")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_bill_notifications_idempotency_key ON bill_notifications (idempotency_key);")
        raw_conn.commit()
    except Exception:
        try:
            raw_conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            cur = raw_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON;")
            raw_conn.commit()
        except Exception:
            pass
        raw_conn.close()


def create_app(config_overrides: dict | None = None) -> Flask:
    """Create and configure the VidhanAI Flask application."""
    app = Flask(__name__)

    # ------------------------------------------------------------------ #
    # Configuration
    # ------------------------------------------------------------------ #
    db_path = os.environ.get("VIDHANAI_DB_PATH", str(DEFAULT_DB_PATH))
    os.makedirs(os.path.dirname(db_path), exist_ok=True)

    _insecure_secrets = {
        "",
        "vidhanai-dev-secret-change-me",
        "change-me",
        "dev-secret",
        "secret",
    }
    raw_secret = (
        (config_overrides or {}).get("SECRET_KEY")
        if (config_overrides and "SECRET_KEY" in config_overrides)
        else os.environ.get("SECRET_KEY", "")
    )
    secret_key = str(raw_secret or "").strip()
    if secret_key.lower() in _insecure_secrets or len(secret_key) < 32:
        raise RuntimeError(
            "SECRET_KEY environment variable must be set to a secure random value (minimum 32 characters)."
        )

    n8n_shared_secret = (
        (config_overrides or {}).get("VIDHANAI_N8N_SECRET")
        if (config_overrides and "VIDHANAI_N8N_SECRET" in config_overrides)
        else os.environ.get("VIDHANAI_N8N_SECRET", "")
    )

    raw_db_uri = os.environ.get("DATABASE_URI", f"sqlite:///{db_path}").strip()
    if raw_db_uri.startswith("postgres://"):
        raw_db_uri = "postgresql://" + raw_db_uri[len("postgres://"):]

    is_postgres = raw_db_uri.startswith("postgresql")
    engine_options = (
        {
            "pool_pre_ping": True,
            "pool_size": 2,
            "max_overflow": 2,
            "pool_recycle": 300,
            "pool_timeout": 30,
        }
        if is_postgres
        else {
            "pool_pre_ping": True,
            "pool_size": 10,
            "max_overflow": 20,
            "pool_recycle": 3600,
            "pool_timeout": 30,
        }
    )

    app.config.update(
        SQLALCHEMY_DATABASE_URI=raw_db_uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS=engine_options,
        SECRET_KEY=secret_key,
        VIDHANAI_N8N_SECRET=str(n8n_shared_secret or "").strip(),
        JSON_SORT_KEYS=False,
        JSONIFY_PRETTYPRINT_REGULAR=False,
    )

    if config_overrides:
        app.config.update(config_overrides)

    # ------------------------------------------------------------------ #
    # Security: Request size limits to prevent DoS
    # ------------------------------------------------------------------ #
    app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024  # 10 MB max request body

    @app.before_request
    def limit_request_size():
        """Enforce request size limits on all endpoints."""
        if request.content_length and request.content_length > app.config['MAX_CONTENT_LENGTH']:
            return jsonify({
                "error": f"Request body too large. Maximum size: {app.config['MAX_CONTENT_LENGTH'] // (1024*1024)} MB"
            }), 413

    @app.after_request
    def add_security_headers(response):
        """Attach defense-in-depth HTTP security headers."""
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        response.headers.setdefault('Permissions-Policy', 'geolocation=(), microphone=(), camera=()')
        p = request.path or ''
        if p.startswith(('/api/users/', '/api/admin/', '/api/subscriptions', '/api/notifications/')):
            response.headers.setdefault('Cache-Control', 'no-store')
        return response

    # ------------------------------------------------------------------ #
    # Extensions
    # ------------------------------------------------------------------ #
    db.init_app(app)

    # CORS so the Vite dev server (localhost:5173/3000) can call the API.
    cors_origins = os.environ.get(
        "VIDHANAI_CORS_ORIGINS",
        "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173",
    )
    CORS(app, resources={r"/api/*": {"origins": cors_origins.split(",")}},
         supports_credentials=True)

    # ------------------------------------------------------------------ #
    # Blueprint + routes
    # ------------------------------------------------------------------ #
    from routes import api  # noqa: WPS433 - late import to avoid circulars

    app.register_blueprint(api, url_prefix="/api")

    # Convenience health route at the root.
    @app.get("/")
    def index_root():
        return jsonify({
            "service": "VidhanAI",
            "status": "running",
            "api_root": "/api",
            "docs": "GET /api/health",
        })

    @app.get("/health")
    def root_health():
        return jsonify({"status": "healthy"}), 200

    # ------------------------------------------------------------------ #
    # Auto-create tables on first run if the DB file is missing.
    # ------------------------------------------------------------------ #
    with app.app_context():
        # Importing the models module registers every model class with
        # SQLAlchemy's metadata so db.create_all() will see all 11 tables.
        import models as _models  # noqa: F401
        if not Path(db_path).exists():
            print(f"[app] Database not found at {db_path}; creating schema.")
            db.create_all()
        else:
            # Ensure the schema exists even if the file is empty, but don't
            # wipe existing data - create_all() is idempotent.
            db.create_all()

        # Enable SQLite WAL mode and foreign keys for better concurrency and integrity
        if 'sqlite' in app.config['SQLALCHEMY_DATABASE_URI']:
            _ensure_notification_schema(db.engine)
            with db.engine.connect() as conn:
                conn.execute(db.text("PRAGMA journal_mode=WAL;"))
                conn.execute(db.text("PRAGMA foreign_keys=ON;"))
                conn.execute(db.text("PRAGMA synchronous=NORMAL;"))
                conn.execute(db.text("PRAGMA cache_size=-32768;"))  # 32MB cache
                conn.commit()

    # ------------------------------------------------------------------ #
    # Error handlers
    # ------------------------------------------------------------------ #
    @app.errorhandler(404)
    def not_found(_e):
        return jsonify({"success": False, "error": "Not found"}), 404

    @app.errorhandler(500)
    def server_error(e):  # pragma: no cover - defensive
        # Avoid leaking internal tracebacks; Flask logs them already.
        return jsonify({"success": False, "error": "Internal server error"}), 500

    print(f"[app] VidhanAI backend ready. DB: {db_path}")
    print(f"[app] CORS origins: {cors_origins}")

    if os.environ.get("VIDHANAI_ENABLE_SCHEDULER", "0") == "1":
        try:
            import scheduler as sched_mod
            sched_mod.init_scheduler(app)
        except Exception as sched_exc:
            print(f"[app] Scheduler init skipped due to error: {sched_exc}")

    return app


# Exposed for ``python app.py`` and ``gunicorn app:create_app``.
app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_ENV") == "development"
    # The dev auto-reloader restarts the worker on any .py change; a restart
    # landing mid-request kills the socket and the Vite proxy reports 502 on
    # /agent/research. Keep debug tracebacks but default the reloader OFF so
    # requests survive; opt back in with VIDHANAI_USE_RELOADER=1 while editing.
    use_reloader = os.environ.get("VIDHANAI_USE_RELOADER", "0") == "1"
    print(
        f"[app] Starting VidhanAI on http://127.0.0.1:{port} "
        f"(debug={debug}, reloader={use_reloader})"
    )
    app.run(host="0.0.0.0", port=port, debug=debug, use_reloader=use_reloader)
