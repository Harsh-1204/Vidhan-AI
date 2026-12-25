# 🏛️ VidhanAI — AI-Powered Indian Parliamentary Intelligence Platform

> **Official Parliamentary Data (Sansad + PRS India) · Groq `openai/gpt-oss-120b` · CrewAI Multi-Agent Orchestration · ChromaDB Semantic RAG · Versioned Amendment Intelligence · n8n Gmail SMTP Automation**

[![Python](https://img.shields.io/badge/Python-3.13+-blue.svg)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.0-green.svg)](https://flask.palletsprojects.com/)
[![React](https://img.shields.io/badge/React-19-61dafb.svg)](https://react.dev/)
[![CrewAI](https://img.shields.io/badge/CrewAI-1.15.54-purple.svg)](https://crewai.com)

---

## 📋 System Overview

**VidhanAI** helps citizens, researchers, journalists, and professionals discover, understand, compare, and track Indian parliamentary legislation backed by verified statutory texts (`sansad.in`) and legislative tracking (`prsindia.org`).

### Core Implemented Capabilities

1. **Bill Explorer, Multi-Keyword Search & Semantic RAG (`/explore`):** Paginated browsing across all indexed parliamentary bills (`108` bills, `108` full-text records), dynamic normalized ministry/status filters, detail views with original PDF links, AI summaries, reading-time tracking, favorites, and Google News RSS coverage.
2. **AI Article, URL & PDF Summarizer (`/summarize`):** `POST /api/summarize` accepts pasted text, SSRF-validated public HTTP/HTTPS/NAT64 article or PDF URLs, and `.pdf` file uploads. Uses chunk-based **Map-Reduce** summarization (`>14,500` chars) to avoid context truncation and outputs 6 structured sections + legal disclaimer.
3. **Ask VidhanAI Multi-Agent Research (`/research`):** Grounded RAG + CrewAI orchestration (`POST /api/agent/research`) backed by `1,963` ChromaDB vectors (`all-MiniLM-L6-v2`, 384-dim, distance threshold `0.55`), displaying agent execution traces, model/mode badges, latency, token usage, evidence citations, and non-parliamentary abstention guardrails.
4. **Versioned Amendment Intelligence (`/amendments`):** Deterministic structural section alignment (`amendment_service.py`) tracking `116` historical `BillVersion` records across statutory stages (`introduced`, `passed_ls`, `assented`, `corrigenda`), separating document stages and flagging low-comparability documents.
5. **Subscriptions, Alerts & n8n Email Automation (`/alerts`):** Multi-bill and topic/ministry tracking with `instant`, grouped `daily_digest`, and grouped `weekly_digest` delivery rules; historical notification log (`welcome`, `new_bill`, `status_update`, `amendment_update`, digests) preserving delivery timestamps, errors, retry counts, and idempotency keys via Gmail SMTP (`n8n`).
6. **User Profile, Favorites, Platform Analytics & Admin Console (`/profile`, `/favorites`, `/analytics`, `/admin`):** JWT-authenticated profile editing, saved favorites, reading/search history, personal & platform analytics (normalized ministries, status breakdown, trending bills/searches, 7×24 heatmap), and admin-only ingestion status & match-review resolution (`Approve Merge`, `Keep Separate`, `Reject`).

---

## 🏗️ Architecture

Detailed component diagrams, agent flows, and database ER schemas live in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

```
                    [ React 19 + Vite 8 SPA (:5173) ]
                                   │
                     REST API + HS256 JWT (/api/*)
                                   ▼
                 [ Flask REST Gateway (:5000, Wait/Werkzeug) ]
          ┌────────────────────────┼────────────────────────┐
          ▼                        ▼                        ▼
 [ SQLite (13 Tables) ]   [ ChromaDB (1,963 vecs) ]   [ AI & Ingestion ]
  bills / contents /       legal_bills collection      Groq openai/gpt-oss-120b
  versions / reviews /     all-MiniLM-L6-v2 (384d)     CrewAI 8-tool stack
  users / favorites /      is_current versioned        Sansad API + PRS India
  subscriptions / notifs                               Map-Reduce + Extractive fallback
                                   │
                  X-VidhanAI-Secret Callback Auth
                                   ▼
                 [ n8n Automation Server (:5678) ]
                  ├─ Welcome Email Webhook (active)
                  └─ New Bill & Status Alerts (opt-in cron)
```

---

## ⚙️ Environment Configuration

Create `backend/.env` (never commit `.env` files to git):

```env
# Security (REQUIRED — minimum 32 random chars for HS256 JWT signing)
SECRET_KEY=<generate-strong-64-char-hex-secret>

# Shared secret between Flask & n8n HTTP Request nodes
VIDHANAI_N8N_SECRET=<generate-strong-secret>

# Groq Cloud LLM (primary reasoning/summarization model)
GROQ_API_KEY=<your-groq-api-key>
VIDHANAI_GROQ_MODEL=openai/gpt-oss-120b

# Optional overrides & safety flags
VIDHANAI_ENABLE_SCHEDULER=0        # Keep 0 unless enabling APScheduler background sync
VIDHANAI_HF_LOCAL_ONLY=1           # Load local SentenceTransformer cache without hub latency
VIDHANAI_SEMANTIC_MAX_DISTANCE=0.55
VIDHANAI_CORS_ORIGINS=http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173
```

---

## 🚀 Installation & Execution

### 1. Backend Setup (Isolated Virtual Environment)
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Start Flask (port `5000`, scheduler disabled by default):
```powershell
cd backend
$env:VIDHANAI_ENABLE_SCHEDULER = "0"
$env:VIDHANAI_HF_LOCAL_ONLY = "1"
.\.venv\Scripts\python.exe app.py
```

### 2. Frontend Setup
```powershell
cd frontend_new
npm install
npm run dev      # http://localhost:5173
```

### 3. n8n Email Automation (`n8n-workflows/`)
1. Configure local n8n (`http://localhost:5678`) with **SMTP account** (Gmail SMTP `smtp.gmail.com:587` STARTTLS + App Password) and **VidhanAI Shared Secret** HTTP Header Auth (`X-VidhanAI-Secret`).
2. Import [`n8n-workflows/welcome-email-workflow.json`](n8n-workflows/welcome-email-workflow.json) and [`n8n-workflows/new-bill-alerts-workflow.json`](n8n-workflows/new-bill-alerts-workflow.json).
3. Activate Welcome Email workflow in n8n UI to register `POST /webhook/vidhanai-welcome-email`. Keep New Bill & Status Alerts inactive until ready for scheduled notifications.

---

## 🔌 API Endpoints Summary

| Category | Method | Endpoint | Auth | Purpose |
|---|---|---|---|---|
| **Health** | `GET` | `/api/health`, `/api/architecture` | Public | Health check & live system inventory |
| **Bills** | `GET` | `/api/bills`, `/api/bills/<id>`, `/api/search`, `/api/semantic-search` | Public / Optional JWT | Listing, keyword/RAG search, reading tracking |
| **AI Summaries** | `GET` / `POST` | `/api/bills/<id>/summary`, `/api/summarize` | Public (rate-limited) | Cached bill summaries & Map-Reduce article/URL/PDF summarizer |
| **Research** | `POST` | `/api/agent/research` | Public (rate-limited) | Grounded RAG / CrewAI Q&A with trace & citations |
| **Amendments** | `GET` / `POST` | `/api/bills/<id>/versions`, `/versions/compare`, `/amendments`, `/amendment/diff` | Public | Version snapshots & structural diffing |
| **Auth & Profile** | `POST` / `GET` / `PUT` | `/api/users/register`, `/users/login`, `/users/<id>`, `/users/<id>/analytics`, `/history`, `/searches` | JWT Owner | Account profile, personal stats, reading/search logs |
| **Favorites** | `GET` / `POST` / `DELETE` | `/api/users/<id>/favorites`, `/api/favorites/<fid>` | JWT Owner | Persistent bookmarked bills |
| **Analytics** | `GET` | `/api/analytics/stats`, `/ministry`, `/trending`, `/heatmap` | Public | Live DB KPIs, normalized ministries, heatmap |
| **Alerts & n8n** | `GET` / `POST` | `/api/subscribe`, `/unsubscribe`, `/subscriptions`, `/check-new-bills`, `/notifications/<id>/sent\|failed\|retry` | JWT Owner / n8n Secret | Subscriptions, grouped digests, delivery tracking |
| **Admin** | `GET` / `POST` | `/api/admin/ingestion/status\|history`, `/admin/ingest`, `/admin/match-reviews/<id>/resolve` | Admin JWT | Ingestion audit & match review workflow |

---

## 🧪 Testing Instructions

### Backend (`pytest`)
All automated test suites run against isolated temporary SQLite databases:
```powershell
cd backend
$env:VIDHANAI_HF_LOCAL_ONLY = "1"
$env:HF_HUB_OFFLINE = "1"
.\.venv\Scripts\python.exe -m pytest -v
```

### Frontend (`oxlint` + `vite build`)
```powershell
cd frontend_new
npm run lint
npm run build
```

---

## ⚠️ Known Limitations
1. **Scanned Image-Only PDFs:** `POST /api/summarize` requires selectable-text PDFs (no OCR engine installed; scanned PDFs return HTTP `422`).
2. **CrewAI Native Tool-Calling with `openai/gpt-oss-120b`:** `use_llm_planner=true` occasionally hits Groq `output_parse_failed` on native tool calls and automatically recovers via `rule_based_fallback`; default `use_llm_planner=false` avoids this overhead.
3. **In-Memory Rate Limiter:** Protects auth and AI routes on single-worker deployments; multi-worker Gunicorn deployments should front with Nginx or Redis-backed rate limiting.
4. **Live Browser Verification:** Interactive visual/viewport checks require a Chromium browser session; automated tests verify APIs, security controls, lint rules, and production bundle compilation.

---

## 📝 License & Data Attribution

Licensed under the MIT License. Legislative metadata and bill texts sourced from **Sansad (`sansad.in`)** and **PRS Legislative Research (`prsindia.org`)**.

---

## Deployment (Render + Vercel)

- **Backend (Render):** Configured via [`render.yaml`](render.yaml) — Python Web Service (`standard` plan, 1 Gunicorn worker / 4 threads, `2 GB` persistent disk mounted at `/opt/render/project/src/backend/instance` for SQLite + ChromaDB, health check `/api/health`, `VIDHANAI_ENABLE_SCHEDULER=0`).
- **Frontend (Vercel):** Configured via [`vercel.json`](vercel.json) — builds `frontend_new/dist`, proxies `/api/*` to the Render backend, and rewrites client routes to `/index.html`.
- **Full operations runbook:** See [`docs/PRODUCTION_DEPLOYMENT.md`](docs/PRODUCTION_DEPLOYMENT.md) for environment variables, backup/restore procedures, and security checklist.
