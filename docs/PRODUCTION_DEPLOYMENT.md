# VidhanAI — Production Deployment & Operations Runbook

> **Status:** Prepared for deployment (Step 8.13). **Not** publicly deployed. Scheduler (`VIDHANAI_ENABLE_SCHEDULER=0`) and n8n alert workflows remain **inactive** until explicitly approved.

---

## 1. Backend Startup (WSGI)

- **Package verified:** `gunicorn 27.0.1` is installed in `backend/.venv`.
- **Entry point:** `app:create_app()` in [app.py](../backend/app.py).
- **Linux/Container production command** (from `backend/`):
  ```bash
  gunicorn -w 2 -b 0.0.0.0:5000 --timeout 120 "app:create_app()"
  ```
  *(Use 2 workers if RAM is constrained; SentenceTransformer loads per worker.)*
- **Health checks:** `GET /health` and `GET /api/health` (`HTTP 200`, `{"status": "healthy"}`).
- **Required env vars:** Copy `backend/.env.example` → `backend/.env` and populate `SECRET_KEY`, `GROQ_API_KEY`, `VIDHANAI_N8N_SECRET`, and `VIDHANAI_CORS_ORIGINS`.

---

## 2. Frontend Production Build & SPA Routing

- From `frontend_new/`:
  ```bash
  npm ci
  npm run lint
  npm run build
  ```
- Set `VITE_API_URL=https://your-backend-domain.example/api` at build time (see `frontend_new/.env.example`), or proxy `/api/*` on the same origin.
- Configure your static host/reverse proxy (Nginx, Vercel, Netlify, Caddy) to rewrite unknown paths (`/*`) to `dist/index.html` for React Router SPA navigation.
- Enforce HTTPS in production (`withCredentials: true` + strict `VIDHANAI_CORS_ORIGINS`).

---

## 3. SQLite & ChromaDB Persistence, Backup & Restore

- **SQLite path:** `backend/instance/regulation_alert.db` (WAL mode + `PRAGMA foreign_keys=ON` enabled automatically at startup).
- **ChromaDB path:** `backend/instance/chroma_db` (collection `legal_bills`, `7,427` vectors).
- **Safe online SQLite backup (no downtime):**
  ```python
  import sqlite3
  src = sqlite3.connect("instance/regulation_alert.db")
  dst = sqlite3.connect("instance/backups/regulation_alert_backup.db")
  with dst:
      src.backup(dst)
  src.close(); dst.close()
  ```
- **ChromaDB backup:** Copy `backend/instance/chroma_db/` while no ingestion/write job is active.
- **Restore procedure:** Stop WSGI workers → copy verified backup `.db` over `instance/regulation_alert.db` (remove stale `-wal`/`-shm` files) and restore `instance/chroma_db/` → run `PRAGMA integrity_check;` and `PRAGMA foreign_key_check;` → restart workers and probe `GET /api/health`.
- **Current verified backups:** Stored in `backend/instance/backups/` (most recent: `*_pre_step8_10_20261225_215812`).

---

## 4. Security Checklist

- `SECRET_KEY` required from environment (no insecure default).
- JWT authentication + ownership checks on `/api/users/<id>*`, `/api/favorites/<id>`, `/api/subscriptions`.
- Admin-only authorization on `/api/admin/*`.
- Shared-secret header (`VIDHANAI_N8N_SECRET`) required on `/api/check-new-bills` and `/api/notifications/<id>/sent|failed`.
- Security headers attached on all responses (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store` on authenticated routes).
- Request body capped at `10 MB` (`MAX_CONTENT_LENGTH`).
- Rate limiting enabled on authentication endpoints.
- Parameterized SQLAlchemy queries throughout.
- **Action before public launch:** Rotate `SECRET_KEY` and `VIDHANAI_N8N_SECRET`, restrict `VIDHANAI_CORS_ORIGINS` to exact production HTTPS origin(s), and terminate TLS at reverse proxy.

---

## 5. n8n Email Automation (Currently Inactive)

- Keep both `VidhanAI - Welcome Email on Subscribe` and `VidhanAI - New Bill & Status Alerts` **inactive** until approved.
- Before activating:
  1. Ensure n8n runs persistently on port `5678` (or HTTPS webhook domain).
  2. Configure Gmail SMTP credentials inside n8n UI (never in JSON/git).
  3. Set matching `VIDHANAI_N8N_SECRET` header on HTTP Request callback nodes calling `POST /api/check-new-bills`, `POST /api/notifications/<id>/sent`, and `POST /api/notifications/<id>/failed`.
