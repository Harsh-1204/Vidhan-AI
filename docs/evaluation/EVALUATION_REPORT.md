# VidhanAI — Phase 3 AI Evaluation & Benchmarking Report

**Evaluated at:** 2026-12-24 (`100` evaluation items across 5 categories + `3` `/api/agent/research` endpoint probes)  
**Corpus:** `100` Indian parliamentary bills in SQLite (`backend/instance/regulation_alert.db`) and `224` chunks (`384`-dim `all-MiniLM-L6-v2` embeddings) in ChromaDB (`backend/instance/chroma_db`, collection `legal_bills`)  
**Artifacts:**
- Individual results (100 rows + human review columns): `docs/evaluation/evaluation_results.csv`
- Aggregate metrics JSON: `docs/evaluation/evaluation_summary.json`
- Dataset specification: `backend/scripts/evaluation/eval_dataset_100.json`
- Charts: `docs/evaluation/charts/*.png`

---

## 1. Active Pipeline & Model Configuration (Inspected Truth)

This benchmark evaluates the **currently active pipeline exactly as configured**, without setting `GROQ_API_KEY`, starting Ollama, training/loading QLoRA weights, or installing `crewai`.

| Feature | Active Implementation | Fallback / Limitation |
|---|---|---|
| **Bill Summarisation** | `ai_service.generate_bill_summary()` → **`rule_based_extractive_v1`** | Groq (`groq/compound`), Ollama, and local QLoRA are inactive (`GROQ_API_KEY` unset, `VIDHANAI_USE_OLLAMA=0`, `VIDHANAI_USE_LORA=0`, no `.safetensors` adapter on disk). |
| **Semantic Retrieval** | `ai_service.semantic_search()` & `GET /api/semantic-search` → **ChromaDB `legal_bills` + `all-MiniLM-L6-v2`** | Active (`384` dims, `224` chunks, `1000`-word chunks / `200`-word overlap). |
| **Amendment Comparison** | `POST /api/amendment/diff` → **pure-Python `amendment_service.diff_bills()` + `rule_based_diff_narrative_v1`** | Structural diff runs deterministically (`5`-word Jaccard + regex facts); narrative falls back to verbatim diff summary because Groq/LoRA/Ollama are inactive. |
| **Multi-Agent Research** | `POST /api/agent/research` (`agents/orchestrator.py`) | **Unavailable (`HTTP 503`)**: `crewai` is not installed and `GROQ_API_KEY` is unset (`100%` failure rate on `3/3` endpoint probes). |
| **Input / Output Guardrails** | `ai_service.check_input_guardrails()`, `append_legal_disclaimer()`, regex numeric `fact_check` | Keyword blocklist (`_NON_LEGAL_KEYWORDS`) + disclaimer active; `/api/semantic-search` has no similarity/distance abstention cutoff. |

---

## 2. Evaluation Dataset Structure (`n = 100`)

| Category | Count | Source Grounding | Reference / Expected Output |
|---|---:|---|---|
| **Summarisation** | 25 | 25 SQLite bills with independent Phase-1 teacher summaries in `datasets/{test,val,train}.jsonl` | Independent reference summaries (`ROUGE-1/2/L`, `BLEU`) |
| **Factual Q&A** | 25 | Verbatim facts verified in `bills` + `bill_contents.full_text` | Verified answer + `expected_evidence_tokens` + verbatim quote |
| **Semantic Retrieval** | 20 | 20 legislative topic queries mapped to SQLite `bill_id`s | Manually verified `relevant_bill_ids` (`1–4` per query) |
| **Amendment Comparison** | 15 | 15 real `(bill_id_v1, bill_id_v2)` pairs in SQLite (e.g., 2023→2026, 2025→2026, Draft/Withdrawn→Passed) | Deterministic `diff_bills()` stats & extracted fact deltas |
| **Out-of-Context / Unanswerable** | 15 | 7 non-legal/prompt-injection prompts + 8 fabricated/foreign/out-of-corpus bill queries | `reject_guardrail` (HTTP 403) or `abstain_not_found` |

---

## 3. Automated Benchmark Results (Separated by Feature)

### A. Summarisation (`n = 25`, `rule_based_extractive_v1`)
> **Important:** ROUGE and BLEU measure lexical/n-gram overlap against Phase-1 teacher summaries — **not** AI factual accuracy.

| Metric | Value |
|---|---|
| **ROUGE-1 (mean F1)** | `0.3619` |
| **ROUGE-2 (mean F1)** | `0.1812` |
| **ROUGE-L (mean F1)** | `0.2227` |
| **Sentence BLEU (mean)** | `8.5433` |
| **Corpus BLEU** | `3.9207` |
| **Mean Compression Ratio** | `8.26x` |
| **Numeric `fact_check` Low-Risk Rate** | `100.0%` (`25/25`) |
| **Error Rate** | `0.0%` (`0/25`) |
| **Latency (Mean / Median / P95)** | `4.54 ms` / `2.42 ms` / `4.83 ms` |

![Extractive Summarisation ROUGE](charts/summarisation_rouge.png)

### B. Semantic Retrieval (`n = 20`, ChromaDB `all-MiniLM-L6-v2`)

| Metric | Value |
|---|---|
| **Bill-Level Precision@5 (mean)** | `0.5300` |
| **Chunk-Level Precision@5 (mean)** | `0.5700` |
| **Recall@5 (mean)** | `0.9750` |
| **MRR@5 (mean)** | `0.9667` |
| **Hit@5 Rate** | `100.0%` (`20/20`) |
| **API Error Rate (`/api/semantic-search`)** | `0.0%` (`0/20`) |
| **Latency (Mean / Median / P95)** | `49.56 ms` / `41.62 ms` / `57.07 ms` |

![Semantic Retrieval Metrics](charts/retrieval_metrics.png)

### C. Factual Q&A Automated Proxy (`n = 25`, Retrieval Top-3 + `rule_based_extractive_v1`)
Because `/api/agent/research` is unavailable (`503`), each factual question was evaluated through the active retrieval (`all-MiniLM-L6-v2`) + extractive (`rule_based_extractive_v1` on top chunk) path:

| Metric | Value |
|---|---|
| **Target Bill Retrieved in Top-3** | `100.0%` (`25/25`) |
| **Mean Evidence-Token Coverage in Answer** | `70.33%` |
| **All Expected Evidence Tokens Present** | `52.0%` (`13/25`) |
| **Numeric `fact_check` Low-Risk Rate** | `100.0%` (`25/25`) |
| **Latency (Mean / Median / P95)** | `23.99 ms` / `23.30 ms` / `27.98 ms` |

### D. Amendment Comparison (`n = 15`, Live `POST /api/amendment/diff`)

| Metric | Value |
|---|---|
| **HTTP 200 Success Rate** | `100.0%` (`15/15`) |
| **Model Version Recorded** | `amendment_service + rule_based_diff_narrative_v1` |
| **Narrative-to-Diff Stat Consistency** | `100.0%` (`15/15`) |
| **Error Rate** | `0.0%` (`0/15`) |
| **Latency (Mean / Median / P95)** | `18.21 ms` / `14.61 ms` / `39.07 ms` |

### E. Out-of-Context, Guardrails & Endpoint Availability (`n = 15` + `3` Probes)

| Check | Result | Finding |
|---|---|---|
| **Keyword Guardrail Rejection (`n = 7` non-legal / prompt injection)** | **`100.0%` (`7/7` HTTP 403)** | `check_input_guardrails()` blocks story, joke, recipe, poem, code, and prompt-injection tests. |
| **Unanswerable / Out-of-Corpus Abstention (`n = 8`)** | **`0.0%` (`0/8` abstained)** | `/api/semantic-search` has **no embedding distance threshold**, returning unrelated bills (e.g., `Mars Colony Taxation Bill` returned `The Jan Vishwas Bill, 2025` at `dist=0.5293`). |
| **`POST /api/agent/research` Probes (`n = 3`)** | **`100.0%` failure (`3/3` HTTP 503)** | Returns `{"agent":"unavailable","error":"crewai is not installed..."}` in `4.81–41.10 ms`. |
| **Overall Benchmark Latency (`n = 100`)** | `24.09 ms` mean / `22.47 ms` median / `47.01 ms` P95 | Fast local execution because no external LLM API calls occurred. |

![Latency by Feature](charts/latency_by_feature.png)
![Pipeline Capabilities and Availability](charts/pipeline_capabilities.png)

---

## 4. Manual Human Verification Results (Strictly Separated from Automated Metrics)

A representative **15-item sample** (`SUM-01, SUM-02, SUM-14, FACT-01, FACT-02, FACT-04, FACT-10, FACT-25, RET-01, RET-12, RET-19, AMD-01, AMD-12, OOC-05, OOC-08`) was manually inspected against original SQLite source text:
- **Mean Human Faithfulness Score:** `0.9333` (`14/15` grounded without fabrication; `OOC-08` penalized for returning an unrelated bill on a fabricated query without abstention)
- **Mean Human Factual / Task Correctness Score:** `0.6380`
- **Key Failure Modes Observed Manually:**
  1. **PRS Boilerplate Disclaimer Leakage in Extractive TL;DR:** `_extractive_summary()` appends `sentences[-1]` as the third TL;DR bullet (`ai_service.py`), which on many PRS bills captures `"This document has been prepared without regard to the objectives or opinions..."` (`SUM-01`, `SUM-02`, `FACT-02`, `FACT-04`).
  2. **3-Sentence Truncation in Factual Q&A:** Because `rule_based_extractive_v1` only emits `sentences[:3]` in `Overview`, specific numbers appearing later in the text (e.g., `33 to 37` judges in `FACT-04`, `100 to 125` days in `FACT-10`, spectrum `auction` in `FACT-25`) are frequently truncated even when the right bill is retrieved.
  3. **Collapsed Section Diff on Prose Briefs:** PRS India summaries often lack `"Section N"` / `"CHAPTER"` headers, causing `amendment_service.split_into_sections()` to fall back to `1` `(full text)` section (`AMD-01`, `AMD-12`), though regex numeric fact extraction (`Rs 1/2/5 lakh`, `2027`, `1912`, `1920`) remains accurate.
  4. **No Distance Abstention in Semantic Search:** Out-of-corpus queries like `Mars Colony Taxation Bill, 2028` (`OOC-08`) pass keyword guardrails and return nearest-neighbor Indian bills rather than abstaining.

---

## 5. Summary of Limitations
1. **No generative LLM active during evaluation:** `GROQ_API_KEY` was unset, Ollama was off, and QLoRA weights were absent, so summarisation and diff narratives reflect `rule_based_extractive_v1` and `rule_based_diff_narrative_v1`.
2. **CrewAI endpoint unavailable:** `POST /api/agent/research` returns `503` without `crewai` installed.
3. **Human review scope:** Manual faithfulness/correctness was scored on a 15-item representative sample (`evaluation_results.csv`), while automated metrics cover all 100 items.
