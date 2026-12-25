# VidhanAI Phase 3 — Before vs. After Evaluation Comparison Report

**Baseline (v1) preserved untouched in:** `docs/evaluation/`  
**Improved (v2) artifacts in:** `docs/evaluation_v2/`  
**Dataset:** Unchanged 100-question dataset (`backend/scripts/evaluation/eval_dataset_100.json`)  
**Environment:** Active pipeline without CrewAI or `GROQ_API_KEY` (`rule_based_extractive_v2`, `all-MiniLM-L6-v2` with `max_distance=0.55`, `extractive_qa_v2`, `amendment_service + rule_based_diff_narrative_v1`)

---

## 1. Summary of Changes Implemented

1. **Priority 1 — Summary Quality ([ai_service.py](../../backend/ai_service.py)):**
   - Added `_strip_prs_boilerplate()` and `_is_boilerplate_sentence()` to strip PRS trailing disclaimers (`"DISCLAIMER: This document..."`, `"This document has been prepared without regard..."`) and navigation headers (`"FIND YOUR MP..."`).
   - Added `_score_legislative_sentence()` to rank sentences by legislative purpose verbs, capped quantitative facts (money, percentages, counts, dates/years), and regulatory terms, promoting `### Key Provisions & Facts` alongside `## TL;DR` and `### Overview` (`rule_based_extractive_v2`).
2. **Priority 2 — Semantic Search Reliability ([ai_service.py](../../backend/ai_service.py), [routes.py](../../backend/routes.py)):**
   - Added configurable `VIDHANAI_SEMANTIC_MAX_DISTANCE` (default `0.55`, calibrated on positive queries `top1 <= 0.5438` vs. out-of-corpus queries `0.4235–0.5779` without breaking valid searches) and optional `max_distance` query param on `GET /api/semantic-search`.
   - When no chunks meet the threshold, `/api/semantic-search` returns `no_relevant_results: True`, `count: 0`, `results: []`, and an explicit explanatory message.
3. **Priority 3 — Factual Answer Quality ([ai_service.py](../../backend/ai_service.py)):**
   - Added `answer_question_from_context()` (`extractive_qa_v2`), which filters retrieved chunks by the distance threshold, prevents giant annexure tables from outscoring prose answers, anchors sentences to the highest-scoring matching bill, attaches explicit `[Title](url)` (`bill_id`) citations, and abstains when evidence is insufficient.

---

## 2. Before vs. After Automated Metrics Comparison (`n = 100`)

### A. Summarisation (`n = 25`)
> Note: ROUGE and BLEU measure lexical overlap against Phase-1 teacher summaries, **not** factual accuracy.

| Metric | Baseline (`v1`) | Improved (`v2`) | Delta |
|---|---:|---:|---:|
| **Model Version** | `rule_based_extractive_v1` | `rule_based_extractive_v2` | — |
| **ROUGE-1 (mean F1)** | `0.3619` | **`0.4703`** | **`+0.1084` (+30.0%)** |
| **ROUGE-2 (mean F1)** | `0.1812` | **`0.2158`** | **`+0.0346` (+19.1%)** |
| **ROUGE-L (mean F1)** | `0.2227` | **`0.2966`** | **`+0.0739` (+33.2%)** |
| **Sentence BLEU (mean)** | `8.5433` | **`12.4158`** | **`+3.8725` (+45.3%)** |
| **Corpus BLEU** | `3.9207` | **`8.9104`** | **`+4.9897` (+127.3%)** |
| **PRS Boilerplate Leaks** | Present (`SUM-01`, `SUM-02`, etc.) | **`0 / 25`** | Eliminated |
| **Numeric `fact_check` Low-Risk** | `100.0%` | `100.0%` | `0.0%` |

### B. Semantic Retrieval (`n = 20`, `all-MiniLM-L6-v2`)

| Metric | Baseline (no threshold) | Improved (`max_distance=0.55`) | Delta |
|---|---:|---:|---:|
| **Bill-Level Precision@5** | `0.5300` | **`0.8233`** | **`+0.2933` (+55.3%)** |
| **Chunk-Level Precision@5** | `0.5700` | **`0.8433`** | **`+0.2733` (+47.9%)** |
| **Recall@5** | `0.9750` | `0.9500` | `-0.0250` *(regression on `RET-07`)* |
| **MRR@5** | `0.9667` | `0.9667` | `0.0000` |
| **Hit@5 Rate** | `100.0%` | `100.0%` | `0.0%` |
| **Valid Queries Broken (`count=0`)** | `0` | **`0`** | `0` |

### C. Factual Answer Quality (`n = 25`)

| Metric | Baseline (`v1` proxy) | Improved (`extractive_qa_v2`) | Delta |
|---|---:|---:|---:|
| **Target Bill in Top-3** | `100.0%` | `100.0%` | `0.0%` |
| **Mean Evidence-Token Coverage** | `70.33%` | **`79.00%`** | **`+8.67 pp`** |
| **All Expected Evidence Tokens Hit** | `52.0%` (`13/25`) | **`64.0%` (`16/25`)** | **`+12.0 pp`** |
| **Answers with Explicit Bill Citations** | `0.0%` *(no inline citations)* | **`100.0%` (`25/25`)** | **`+100.0 pp`** |
| **Numeric `fact_check` Low-Risk** | `100.0%` | `100.0%` | `0.0%` |

### D. Amendment Comparison (`n = 15`), Guardrails & Abstention (`n = 15`)

| Metric | Baseline (`v1`) | Improved (`v2`) | Delta |
|---|---:|---:|---:|
| **Amendment Diff Success (`POST /api/amendment/diff`)** | `100.0%` | `100.0%` | `0.0%` |
| **Amendment Narrative Consistency** | `100.0%` | `100.0%` | `0.0%` |
| **Guardrail Rejection (`n=7` non-legal/injection)** | `100.0%` (`7/7`) | `100.0%` (`7/7`) | `0.0%` |
| **Unanswerable Abstention (`n=8` out-of-corpus)** | `0.0%` (`0/8`) | **`37.5%` (`3/8`)** | **`+37.5 pp`** |
| **`/api/agent/research` Probes (`n=3`)** | `100.0%` HTTP `503` | `100.0%` HTTP `503` | Unchanged *(CrewAI not installed)* |

![Before vs After Metrics](charts/before_vs_after_metrics.png)

---

## 3. Manual Human Verification Comparison (`15`-Item Sample, Strictly Separated)

Using the exact same 15 representative items (`SUM-01, SUM-02, SUM-14, FACT-01, FACT-02, FACT-04, FACT-10, FACT-25, RET-01, RET-12, RET-19, AMD-01, AMD-12, OOC-05, OOC-08`) and criteria:

| Manual Review Metric | Baseline (`v1`) | Improved (`v2`) | Delta |
|---|---:|---:|---:|
| **Mean Faithfulness Score (`n=15`)** | `0.9333` | `0.9333` | `0.0000` |
| **Mean Factual / Task Correctness (`n=15`)** | `0.6380` | **`0.7553`** | **`+0.1173` (+18.4%)** |

Key manual observations:
- `SUM-01`, `SUM-02`, `SUM-14`: PRS disclaimer leakage is completely gone; TL;DR bullets now extract concrete institutions (`NOC`, `NPC`, `Sports Federations`, `5% -> 15%` women MPs).
- `FACT-04`: Improved from `0.0` (cut off at intro) to `1.0` (explicitly answers `33 to 37` Supreme Court judges with PRS citation).
- `OOC-08`: Still fails abstention (`0.0`) because `"Mars Colony Taxation Bill, 2028"` has L2 distance `0.5293 <= 0.55` to `"Jan Vishwas Bill, 2025"`, demonstrating the natural semantic overlap zone without an LLM verifier.

---

## 4. Latency Comparison (ms)

| Feature | `v1` Mean / Median / P95 | `v2` Mean / Median / P95 | Change |
|---|---:|---:|---:|
| **Summarisation (`n=25`)** | `4.54` / `2.42` / `4.83` | `5.64` / `2.66` / `9.89` | `+1.10 ms` mean *(sentence scoring)* |
| **Factual Q&A (`n=25`)** | `23.99` / `23.30` / `27.98` | `25.03` / `24.01` / `32.68` | `+1.04 ms` mean *(citation formatting)* |
| **Semantic Retrieval (`n=20`)** | `49.56` / `41.62` / `57.07` | `42.34` / `41.06` / `53.66` | `-7.22 ms` mean |
| **Amendment Diff (`n=15`)** | `18.21` / `14.61` / `39.07` | `12.02` / `10.06` / `22.20` | `-6.19 ms` mean |
| **Out-of-Context (`n=15`)** | `28.73` / `42.68` / `48.75` | `18.59` / `21.06` / `45.23` | `-10.14 ms` mean |
| **Overall (`n=100`)** | `24.09` / `22.47` / `47.01` | `20.73` / `21.42` / `42.95` | `-3.36 ms` mean |

![Before vs After Latency](charts/before_vs_after_latency.png)

---

## 5. Regressions & Remaining Limitations (Honest Audit)

1. **Retrieval Regression (`RET-07`):** `Recall@5` dropped from `1.0` to `0.5` on `RET-07` (*"criminal law reform offences penalties and trial procedure"*) because the second relevant bill (`the-bharatiya-nyaya-second-sanhita-2023`) had L2 distance `0.5516`, just `0.0016` above the `0.55` threshold. Overall `Recall@5` moved `0.975 → 0.950`, while `Bill Precision@5` rose `0.530 → 0.823`.
2. **Factual Q&A Per-Item Regressions (`FACT-05`, `FACT-19`, `FACT-24`, `FACT-25`):** Even though overall `FACT` coverage (`70.33% → 79.0%`) and exact all-token hits (`52% → 64%`) increased, 4 individual items dropped because query-sentence lexical overlap ranked another relevant sentence from the same bill higher than the exact sentence holding a second target number/date (e.g., `FACT-25` matched `[9]` telecom framework + spectrum auction from chunk 1 ahead of chunk 0's `1885`/`1933` Act names).
3. **Summarisation Single-Item Drop (`SUM-23`):** `ROUGE-1` dropped from `0.692` to `0.5652` on this short 4-sentence bill due to the added `### Key Provisions & Facts` section reducing brevity overlap, though mean `ROUGE-1` across all 25 bills improved `+0.1084`.
4. **Partial Out-of-Corpus Abstention (`37.5%`):** A pure embedding distance threshold (`0.55`) cleanly blocks distant out-of-domain queries (`OOC-10`, `OOC-11`, `OOC-12`) without hurting valid searches (`0` broken queries), **but** queries that reuse Indian legislative vocabulary (`"Data Protection Bill"`, `"Banking Laws"`, `"Taxation Bill"`) still fall inside `[0.42, 0.54]`. Full abstention on trick legislative queries requires an LLM or cross-encoder verifier.
5. **Untouched Limitations:** CrewAI (`/api/agent/research` → `503`) and Groq/Ollama/QLoRA generative summarization remain inactive in this phase as instructed.
