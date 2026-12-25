# 🏗️ VidhanAI Architecture Specification

> **Service-Oriented Multi-Agent & Parliamentary Intelligence Architecture**

This document describes VidhanAI's implemented architecture, database structure (13 application tables), RAG pipeline, CrewAI orchestration, Sansad + PRS ingestion pipeline, n8n email automation, and security controls.

---

## 1. System Context Diagram

```mermaid
flowchart TB
    subgraph ClientLayer ["Client Layer (React 19 + Vite 8)"]
        UI["Lazy-Loaded SPA Routes\n/explore · /summarize · /research · /amendments\n/alerts · /favorites · /analytics · /profile · /admin"]
    end

    subgraph GatewayLayer ["API Gateway Layer (Flask 3)"]
        Flask["app.py + routes.py (:5000)\nHS256 JWT · Owner/Admin Guards\nX-VidhanAI-Secret · Rate Limiter · Security Headers"]
    end

    subgraph ServiceLayer ["Core Backend Services"]
        DataSvc["db_service.py\nSQLite Queries & Analytics"]
        AISvc["ai_service.py\nGroq LLM · Map-Reduce · SSRF Fetcher · RAG"]
        OrchSvc["agents/orchestrator.py\nCrewAI & Grounded Planner (8 Tools)"]
        IngestSvc["services/ingestion_service.py\nSansad API + PRS Sync"]
        VersionSvc["services/version_service.py & amendment_service.py\nSHA-256 Gating & Structural Section Diff"]
        VecSvc["services/vector_service.py\nVersion-Aware ChromaDB Indexing"]
    end

    subgraph StorageLayer ["Persistence Layer"]
        SQLite[("SQLite DB\nregulation_alert.db\n(13 Tables + WAL Mode)")]
        VectorDB[("ChromaDB PersistentClient\nlegal_bills Collection\n1,963 Vectors (all-MiniLM-L6-v2, 384-dim)")]
    end

    subgraph AutomationLayer ["n8n Automation (:5678)"]
        WelcomeWF["Welcome Email Webhook\n/webhook/vidhanai-welcome-email"]
        AlertsWF["New Bill & Status Alerts Cron\nHourly Check -> Digests / Alerts -> Callbacks"]
    end

    UI -->|Axios + Bearer JWT| Flask
    Flask --> DataSvc
    Flask --> AISvc
    Flask --> OrchSvc
    Flask --> IngestSvc
    Flask --> VersionSvc

    DataSvc --> SQLite
    IngestSvc --> SQLite
    IngestSvc --> VersionSvc
    VersionSvc --> SQLite
    AISvc --> VecSvc
    VecSvc --> VectorDB
    AISvc -.->|openai/gpt-oss-120b| GroqAPI["Groq Cloud API"]

    UI -.->|Subscribe / Retry| WelcomeWF
    WelcomeWF -->|/sent & /failed| Flask
    AlertsWF -->|/check-new-bills, /sent, /failed| Flask
```

---

## 2. Database Structure (13 Application Tables)

VidhanAI uses SQLite in WAL mode with foreign keys enabled (`regulation_alert.db`):

| Table | Purpose | Key Integrity Rules |
|---|---|---|
| `bills` | Master parliamentary bill metadata (Sansad + PRS) | Unique `bill_id` slug; `bill_number`, `bill_year`, `house`, `official_status`, `prs_status` |
| `bill_contents` | Current statutory `full_text`, `sections`, `paragraphs`, `pdf_link` | 1:1 FK to `bills.id`; corrigenda-guarded against overwriting statutory texts |
| `bill_versions` | Historical snapshots across stages (`baseline`, `introduced`, `passed_ls`, `corrigenda`) | Versioned SHA-256 `content_hash`, `comparison_reliable`, `alignment_warning`, `diff_payload` |
| `bill_summaries` | Cached AI bill summaries & sentiment scores | Unique `bill_id`, `model_version`, `guardrail_applied` |
| `users` | Registered accounts with Werkzeug password hashes | Unique case-insensitive `email`/`username`, `is_admin`, `is_active` |
| `user_favorites` | Saved user bookmarks with optional notes | Unique `(user_id, bill_id)` |
| `user_reading_history` | Per-user bill view timestamps, time spent, scroll depth | Indexed `user_id`, `bill_id`, `viewed_at` |
| `search_history` | Authenticated & anonymous keyword search logs | Indexed `keyword`, `timestamp` |
| `search_analytics` | Aggregated daily/weekly/monthly search stats | Unique `(period_start, period_type, keyword)` |
| `user_subscriptions` | Tracked bills (`specific_bills`), `keywords`, `ministries`, `email_frequency` | `instant`, `daily`, `weekly`, `last_notified`, `is_active` |
| `bill_notifications` | Append-only historical alert & delivery audit log | Unique `idempotency_key`; tracks `notification_type`, `delivery_status`, `delivery_error`, `retry_count` |
| `ingestion_runs` | Audit log and stale-lock coordination for ingestion | Status, counts, timestamps, errors JSON |
| `bill_match_reviews` | Queue of ambiguous external bill matches | Resolved via admin console (`approved_merge`, `created_new`, `ignored`) |

---

## 3. AI, RAG & CrewAI Pipeline

- **Embeddings & Vector Store (`vector_service.py`):** Local `all-MiniLM-L6-v2` (384 dimensions) via `SentenceTransformerEmbeddingFunction` stored in ChromaDB `legal_bills` (`1,963` vectors). Version-aware chunking (`1000` words, `200`-word overlap) tags active chunks with `is_current=True` and historical chunks with `is_current=False`. Collection counts (`get_vector_count()`) bypass model loading for fast dashboard reads.
- **Distance Calibration (`ai_service.py`):** `semantic_search` defaults to `VIDHANAI_SEMANTIC_MAX_DISTANCE=0.55`, returning structured `no_relevant_results=True` when evidence falls outside threshold.
- **Summarization (`ai_service.py`):**
  - Bill & article summarization uses `groq/openai/gpt-oss-120b` with a single-pass path (`<= 14,500` chars) and **Map-Reduce** chunking (`12,000`-char windows, `400`-char overlap, up to 10 chunks) for long documents.
  - Deterministic extractive fallbacks (`rule_based_extractive_v2` / `rule_based_article_extractive_v1`) run automatically when Groq is unavailable.
  - Public URL summarization enforces scheme checks, DNS private/loopback blocking, and RFC 6052 NAT64 unwrapping.
- **Multi-Agent Orchestration (`agents/orchestrator.py` & `agents/__init__.py`):**
  - `get_tool_inventory()` exposes **8** tools (`bill_lookup`, `semantic_search`, `summarize_bill`, `check_input_safe`, `fact_check`, `amendment_diff`, `citation_finder`, `fetch_bill_news`).
  - Default `use_llm_planner=false` runs the grounded deterministic pipeline + Groq synthesis without initializing CrewAI credential storage.
  - `use_llm_planner=true` dispatches `CrewAI` (`1.15.54`) with automatic fallback to `rule_based_fallback` on Groq request-size or tool-calling parse errors.

---

## 4. n8n Email Automation & Delivery Lifecycle

1. **Welcome Workflow (`welcome-email-workflow.json`):** Webhook (`POST /webhook/vidhanai-welcome-email`) builds HTML summary cards, sends via Gmail SMTP (`SMTP account`), and on acceptance executes `POST /api/notifications/<id>/sent`; SMTP errors route via `Prepare Welcome Failure` to `POST /api/notifications/<id>/failed`.
2. **Scheduled Alerts Workflow (`new-bill-alerts-workflow.json` + `alerts_email_code.js`):** Polls `POST /api/check-new-bills` with `X-VidhanAI-Secret`. Backend preserves welcome history by inserting separate `status_update`, `amendment_update`, and `new_bill` rows, enforces daily (`YYYY-MM-DD`) and weekly (`YYYY-Www`) period idempotency, and groups queued alerts into `daily_digest` / `weekly_digest` payloads carrying `notification_ids`.

---

## 5. Security Controls

- **Startup Secret Validation:** `app.py` refuses insecure defaults and requires `SECRET_KEY >= 32` characters.
- **JWT & Authorization:** `HS256` tokens (7-day expiry, issuer `vidhanai`). Owner-checked user/favorite/history/retry routes (`401`/`403`); admin-checked ingestion & match-review routes; shared-secret header (`X-VidhanAI-Secret`) on n8n cron & callbacks; Axios 401 interceptor auto-clears expired sessions.
- **Password & Abuse Protections:** Registration validates email syntax, username length (`3..80`), and minimum 8-character password; in-memory sliding-window rate limiter guards auth (`20/min`) and AI endpoints (`30/min`); defense-in-depth HTTP headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control: no-store`).
