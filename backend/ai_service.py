"""
VidhanAI summarization service.

Phase 1 of the semester plan (reproducibility): this module is intentionally
honest about which model produced each summary. There are three backends:

    1. `groq_expert` (default, production): Groq `groq/compound` (formerly
       `llama-3.3-70b-versatile`, retired) with the domain-specific expert
       prompt. This is what currently serves every user-facing summary.
    2. `local_lora` (Phase 2 only): the QLoRA-fine-tuned Llama-3.2-3B adapter
       at ``notebooks/lora_model``. Opt-in via the ``VIDHANAI_USE_LORA=1`` env
       var so we never silently fall back from a real adapter run to Groq.
    3. `extractive` (last-resort fallback): rule-based extraction from the
       bill text when neither model is available. Only used when both LLM
       backends fail or no full text is present.

Every summary records ``model_version`` so we can audit which backend produced
it and ``guardrail_applied`` so reviewers can confirm disclaimer enforcement.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

# Ensure backend/.env is loaded even when ai_service is imported standalone
# outside app.py (never overrides existing env vars, never logs values).
try:
    from dotenv import load_dotenv as _load_dotenv
    _ENV_PATH = Path(__file__).resolve().parent / ".env"
    if _ENV_PATH.exists() and not os.environ.get("GROQ_API_KEY"):
        _load_dotenv(_ENV_PATH, override=False)
except ImportError:  # pragma: no cover
    pass

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional imports - handled gracefully so the module loads even if a heavy
# dependency (transformers, peft, chromadb, textblob, groq) is missing.
# ---------------------------------------------------------------------------
if os.environ.get("VIDHANAI_DEMO_MODE", "0") == "1":
    CHROMADB_AVAILABLE = False
else:
    try:
        import chromadb
        from chromadb.utils import embedding_functions
        CHROMADB_AVAILABLE = True
    except ImportError:  # pragma: no cover
        CHROMADB_AVAILABLE = False

try:
    from textblob import TextBlob
    TEXTBLOB_AVAILABLE = True
except ImportError:  # pragma: no cover
    TEXTBLOB_AVAILABLE = False

try:
    from groq import Groq
    GROQ_AVAILABLE = True
except ImportError:  # pragma: no cover
    GROQ_AVAILABLE = False

# Lazy-loaded heavy imports (TensorFlow, transformers, peft)
# Only imported when USE_LOCAL_LORA=1 and model is actually needed
TRANSFORMERS_AVAILABLE = None
_torch = None
_AutoModelForCausalLM = None
_AutoTokenizer = None
_PeftModel = None

def _lazy_load_transformers():
    """Lazy-load transformers, torch, and peft only when needed."""
    global TRANSFORMERS_AVAILABLE, _torch, _AutoModelForCausalLM, _AutoTokenizer, _PeftModel
    if TRANSFORMERS_AVAILABLE is not None:
        return TRANSFORMERS_AVAILABLE
    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        from peft import PeftModel
        _torch = torch
        _AutoModelForCausalLM = AutoModelForCausalLM
        _AutoTokenizer = AutoTokenizer
        _PeftModel = PeftModel
        TRANSFORMERS_AVAILABLE = True
    except ImportError:
        TRANSFORMERS_AVAILABLE = False
    return TRANSFORMERS_AVAILABLE


# ---------------------------------------------------------------------------
# Configuration / constants
# ---------------------------------------------------------------------------

EXPERT_SYSTEM_PROMPT = (
    "You are an expert legal translator. Summarize this Indian legislative "
    "text into plain, accessible English suitable for a high school reading "
    "level. Retain all factual penalties, dates, and jurisdictions. Format "
    "the output clearly with headings and bullet points. Do not include "
    "meta-commentary about your approach, notes to the reader, or headings "
    "such as 'Here is the summary' / 'How I approached this'."
    "\n\nIMPORTANT: Start your response with a '## TL;DR' section containing "
    "exactly 3 concise bullet points that capture the most critical takeaways "
    "(purpose, key change/penalty, impact). This TL;DR must be the very first "
    "content after any header we prepend."
)

TLDR_EXTRACT_PROMPT = (
    "Extract exactly 3 concise bullet points from the following legislative "
    "summary that capture: (1) the bill's core purpose, (2) the most significant "
    "penalty/change/provision, (3) the practical impact or next step. "
    "Return ONLY the 3 bullets, one per line, starting with '• '."
)

MAP_SYSTEM_PROMPT = (
    "You are an expert Indian parliamentary & policy analyst reading ONE chunk "
    "of a longer document. Extract ONLY verified facts present in this chunk: "
    "specific provisions, section/clause numbers, monetary amounts, penalties, "
    "deadlines/dates, ministries/authorities, and stakeholders affected. "
    "Write concise bullet points. Do NOT invent anything not explicitly stated in the chunk."
)

REDUCE_SYSTEM_PROMPT = (
    "You are synthesizing extracted notes from sequential chunks of ONE long "
    "document into a single unified, coherent summary. Merge overlapping points, "
    "remove duplicates, preserve exact section numbers, monetary amounts, penalties, "
    "and dates without contradiction, and do NOT invent any fact outside the notes."
)

ARTICLE_SUMMARY_PROMPT = (
    "You are an expert Indian legislative and public policy analyst. Summarize the "
    "provided article or document accurately in clear, accessible English using ONLY "
    "facts present in the source text. Do NOT invent dates, ministries, figures, or citations. "
    "Format the response using these EXACT six Markdown headings in this exact order:\n\n"
    "## Executive Summary\n"
    "(2-4 clear sentences summarizing the core subject and conclusion)\n\n"
    "## Key Points\n"
    "(Bulleted list of the main arguments, provisions, or takeaways)\n\n"
    "## Important Facts & Figures\n"
    "(Bulleted list of concrete amounts, percentages, thresholds, counts, penalties, or statistics; state 'None explicitly specified in source text.' if none)\n\n"
    "## Relevant Ministries & Stakeholders\n"
    "(Bulleted list of government ministries, regulators, institutions, or citizen/industry groups named or directly affected)\n\n"
    "## Potential Impact\n"
    "(Bulleted list of practical, legal, economic, or social implications supported by the text)\n\n"
    "## Important Dates\n"
    "(Bulleted list of dates, timelines, years, or compliance deadlines mentioned; state 'None explicitly specified in source text.' if none)"
)

RESEARCH_QA_SYSTEM_PROMPT = (
    "You are VidhanAI, an evidence-grounded Indian parliamentary research assistant. "
    "Answer the user's question using ONLY the provided bill metadata and retrieved excerpts. "
    "Include the exact Bill Title, relevant Section/Clause references when present in the excerpts, "
    "and cite the source URLs verbatim. Never invent provisions, figures, dates, or URLs. "
    "If the provided excerpts do not contain enough evidence to answer part of the question, "
    "explicitly say so rather than guessing."
)

LEGAL_DISCLAIMER = (
    "\n\n---\n**Disclaimer:** This summary was generated by an AI model for "
    "educational purposes only. It does not constitute legal advice. Please "
    "refer to the official legislative text for accurate legal interpretations."
)

# NOTE: the paper referenced `llama-3.3-70b-versatile`, which Groq has since
# retired. `groq/compound` is the current flagship text model on this key.
GROQ_MODEL_NAME = os.environ.get("VIDHANAI_GROQ_MODEL", "groq/compound")
LORA_BASE_MODEL = os.environ.get("VIDHANAI_LORA_BASE", "unsloth/Llama-3.2-3B-Instruct-bnb-4bit")
LORA_ADAPTER_DIR = os.environ.get(
    "VIDHANAI_LORA_DIR",
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "notebooks",
        "lora_model",
    ),
)

# A real PEFT adapter's safetensors are tens of MB. The repo ships a 133-byte
# placeholder from before Phase 2; anything below this threshold is treated as
# "no adapter" so we never load a stub and present it as a trained model.
MIN_REAL_SAFETENSORS_BYTES = 1_000_000

# When False (default), we never call the local LoRA path even if the adapter
# is on disk. Set VIDHANAI_USE_LORA=1 to enable it after Phase 2 training.
USE_LOCAL_LORA = os.environ.get("VIDHANAI_USE_LORA", "0") == "1"

# ---------------------------------------------------------------------------
# Ollama backend (fine-tuned model on the demo box, served locally on CPU).
#
# The QLoRA adapter from notebooks/lora_model is merged + quantized to a Q4 GGUF
# (see notebooks/export_lora_to_gguf.ipynb) and served by Ollama at
# VIDHANAI_OLLAMA_URL. When VIDHANAI_USE_OLLAMA=1 this backend runs FIRST in the
# generation chain, so the app's summaries come from the locally fine-tuned
# model instead of Groq. Leave it unset on cloud deploys (Render/HF) where the
# model cannot run and groq/compound remains the public-facing backend.
# ---------------------------------------------------------------------------
USE_OLLAMA = os.environ.get("VIDHANAI_USE_OLLAMA", "0") == "1"
OLLAMA_URL = os.environ.get("VIDHANAI_OLLAMA_URL", "http://127.0.0.1:11434/v1")
OLLAMA_MODEL = os.environ.get("VIDHANAI_OLLAMA_MODEL", "vidhanai")
# Cap output length. The 3B on this CPU generates ~8 tokens/s, so a full
# summary (up to ~900 tokens) takes a couple of minutes per bill; summaries are
# DB-cached, so pre-warm the demo bills once. Lower this only if you accept
# cut-off summaries for faster live generation.
def _ollama_max_tokens() -> int:
    try:
        return max(64, int(os.environ.get("VIDHANAI_OLLAMA_MAX_TOKENS", "900")))
    except (TypeError, ValueError):  # pragma: no cover - bad env value
        return 900


OLLAMA_MAX_TOKENS = _ollama_max_tokens()


# ---------------------------------------------------------------------------
# Local LoRA backend (Phase 2)
# ---------------------------------------------------------------------------

_LOCAL_MODEL = None
_LOCAL_TOKENIZER = None
_LOCAL_MODEL_LOADED = False
_LOCAL_MODEL_LOADING = False


def lora_adapter_available() -> bool:
    """Return True iff a *trained* LoRA adapter directory exists on disk.

    Rejects stubs: the repo ships a 133-byte placeholder at notebooks/lora_model
    that must not be treated as a real trained adapter (which is tens of MB).
    """
    if not os.path.isdir(LORA_ADAPTER_DIR):
        return False
    weights = [f for f in os.listdir(LORA_ADAPTER_DIR)
               if f.endswith((".safetensors", ".bin", ".pt"))]
    if not weights:
        return False
    return any(
        os.path.getsize(os.path.join(LORA_ADAPTER_DIR, f)) >= MIN_REAL_SAFETENSORS_BYTES
        for f in weights
    )


def lazy_load_lora_model() -> bool:
    """Load the LoRA adapter + base model into memory once. Phase 2 only."""
    global _LOCAL_MODEL, _LOCAL_TOKENIZER, _LOCAL_MODEL_LOADED, _LOCAL_MODEL_LOADING

    if _LOCAL_MODEL_LOADED or _LOCAL_MODEL_LOADING:
        return _LOCAL_MODEL_LOADED

    if not USE_LOCAL_LORA:
        logger.info("Local LoRA backend disabled (VIDHANAI_USE_LORA != 1).")
        return False

    if not _lazy_load_transformers():
        logger.warning("transformers/peft not installed; local LoRA backend unavailable.")
        return False

    if not lora_adapter_available():
        logger.warning(
            "No trained LoRA adapter found at %s. Run Phase 2 training first.",
            LORA_ADAPTER_DIR,
        )
        return False

    try:
        _LOCAL_MODEL_LOADING = True
        logger.info("Loading local LoRA adapter from %s ...", LORA_ADAPTER_DIR)

        _LOCAL_TOKENIZER = _AutoTokenizer.from_pretrained(LORA_BASE_MODEL)
        device_map = "auto" if _torch.cuda.is_available() else "cpu"
        base_model = _AutoModelForCausalLM.from_pretrained(
            LORA_BASE_MODEL,
            device_map=device_map,
            torch_dtype=_torch.float16 if _torch.cuda.is_available() else _torch.float32,
            low_cpu_mem_usage=True,
        )
        _LOCAL_MODEL = _PeftModel.from_pretrained(base_model, LORA_ADAPTER_DIR)
        _LOCAL_MODEL_LOADED = True
        logger.info("Local LoRA model loaded successfully on %s.", device_map)
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Failed to load local LoRA model: %s", exc)
        _LOCAL_MODEL = None
        _LOCAL_TOKENIZER = None
    finally:
        _LOCAL_MODEL_LOADING = False

    return _LOCAL_MODEL_LOADED


def generate_lora_summary(text: str) -> Optional[str]:
    """Run the locally-loaded QLoRA model on ``text``."""
    if not lazy_load_lora_model() or _LOCAL_MODEL is None or _LOCAL_TOKENIZER is None:
        return None

    try:
        messages = [
            {"role": "system", "content": EXPERT_SYSTEM_PROMPT},
            {"role": "user", "content": f"Simplify this legal text:\n\n{text[:6000]}"},
        ]
        prompt = _LOCAL_TOKENIZER.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )
        inputs = _LOCAL_TOKENIZER(prompt, return_tensors="pt")
        if _torch.cuda.is_available():
            inputs = {k: v.to("cuda") for k, v in inputs.items()}

        with _torch.no_grad():
            outputs = _LOCAL_MODEL.generate(
                **inputs,
                max_new_tokens=512,
                temperature=0.3,
                top_p=0.9,
                do_sample=True,
                pad_token_id=_LOCAL_TOKENIZER.eos_token_id,
            )

        input_length = inputs["input_ids"].shape[1]
        generated = outputs[0][input_length:]
        return _LOCAL_TOKENIZER.decode(generated, skip_special_tokens=True).strip()
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Local LoRA generation failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Ollama backend (fine-tuned model, local CPU demo)
# ---------------------------------------------------------------------------

def generate_ollama_summary(text: str) -> Optional[str]:
    """Run the locally-served fine-tuned model through Ollama.

    Talks to Ollama's OpenAI-compatible endpoint (default
    ``http://127.0.0.1:11434/v1``) using the same expert prompt as the Groq and
    LoRA backends, so the model_version stamp tells you honestly which backend
    produced the text. Returns ``None`` on any failure (model not loaded,
    Ollama not running, timeout) so the caller degrades gracefully instead of
    erroring - never fabricates output.
    """
    if not USE_OLLAMA:
        return None
    try:
        import requests as _requests
    except ImportError:  # pragma: no cover - requests is in requirements
        logger.warning("requests not installed; Ollama backend unavailable.")
        return None

    try:
        resp = _requests.post(
            f"{OLLAMA_URL}/chat/completions",
            json={
                "model": OLLAMA_MODEL,
                "messages": [
                    {"role": "system", "content": EXPERT_SYSTEM_PROMPT},
                    {"role": "user", "content": f"Simplify this legal text:\n\n{text[:6000]}"},
                ],
                "temperature": 0.3,
                "top_p": 0.9,
                "max_tokens": OLLAMA_MAX_TOKENS,
            },
            timeout=240,  # CPU 3B can take ~40 s for a full summary; stay generous
        )
        resp.raise_for_status()
        data = resp.json()
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content")
        return (content or "").strip() or None
    except Exception as exc:  # pragma: no cover - network/local server
        logger.warning("Ollama call failed (%s): %s", OLLAMA_URL, exc)
        return None


# ---------------------------------------------------------------------------
# Groq backend (default, production)
# ---------------------------------------------------------------------------

_GROQ_CLIENT = None


def _get_groq_client():
    """Lazy-init the Groq client using GROQ_API_KEY."""
    global _GROQ_CLIENT
    if _GROQ_CLIENT is not None:
        return _GROQ_CLIENT
    if not GROQ_AVAILABLE:
        return None
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        logger.warning("GROQ_API_KEY not set; Groq backend unavailable.")
        return None
    _GROQ_CLIENT = Groq(api_key=api_key)
    return _GROQ_CLIENT


def _chunk_document_text(
    text: str,
    chunk_chars: int = 12000,
    overlap_chars: int = 400,
    max_chunks: int = 10,
) -> list[str]:
    """Split a long document into bounded chunks along paragraph boundaries."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_chars:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    n = len(cleaned)
    while start < n:
        end = min(n, start + chunk_chars)
        if end < n:
            split_at = cleaned.rfind("\n\n", start + chunk_chars // 2, end)
            if split_at == -1:
                split_at = cleaned.rfind("\n", start + chunk_chars // 2, end)
            if split_at == -1:
                split_at = cleaned.rfind(" ", start + chunk_chars // 2, end)
            if split_at > start:
                end = split_at
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= n:
            break
        start = max(start + 1, end - overlap_chars)

    if len(chunks) > max_chunks:
        # Evenly sample across the document while always preserving first and last chunks.
        indices = sorted({
            0,
            len(chunks) - 1,
            *(round(i * (len(chunks) - 1) / (max_chunks - 1)) for i in range(max_chunks)),
        })[:max_chunks]
        chunks = [chunks[idx] for idx in indices]
    return chunks


def _call_groq_chat_with_usage(
    system_prompt: str,
    user_prompt: str,
    model: str = GROQ_MODEL_NAME,
    retries: int = 1,
    backoff_s: float = 4.0,
) -> tuple[Optional[str], dict]:
    """Shared Groq chat completion wrapper returning (text, token_usage)."""
    client = _get_groq_client()
    if client is None:
        return None, {}
    import time as _time
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = client.chat.completions.create(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                model=model,
                temperature=0.25,
            )
            txt = (response.choices[0].message.content or "").strip() or None
            u = getattr(response, "usage", None)
            usage = {
                "prompt_tokens": getattr(u, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(u, "completion_tokens", 0) or 0,
                "total_tokens": getattr(u, "total_tokens", 0) or 0,
            } if u is not None else {}
            return txt, usage
        except Exception as exc:  # pragma: no cover - network/api
            last_exc = exc
            if attempt < retries:
                _time.sleep(backoff_s * (attempt + 1))
    logger.exception("Groq API call failed after %d attempts: %s", retries + 1, last_exc)
    return None, {}


def _call_groq_chat(
    system_prompt: str,
    user_prompt: str,
    model: str = GROQ_MODEL_NAME,
    retries: int = 1,
    backoff_s: float = 4.0,
) -> Optional[str]:
    """Shared Groq chat completion wrapper with bounded retry."""
    text, _usage = _call_groq_chat_with_usage(
        system_prompt, user_prompt, model=model, retries=retries, backoff_s=backoff_s
    )
    return text


def generate_groq_summary_with_meta(
    text: str,
    model: str = GROQ_MODEL_NAME,
    retries: int = 1,
    backoff_s: float = 4.0,
    system_prompt: str = EXPERT_SYSTEM_PROMPT,
) -> dict:
    """Summarize short or long documents (>15,000 chars) via single-pass or map-reduce."""
    cleaned = (text or "").strip()
    if not cleaned:
        return {"text": None, "strategy": "none", "chunks_processed": 0, "truncated": False}

    if len(cleaned) <= 14500:
        out = _call_groq_chat(
            system_prompt,
            f"Analyze and summarize this legislative/policy text:\n\n{cleaned}",
            model=model,
            retries=retries,
            backoff_s=backoff_s,
        )
        return {
            "text": out,
            "strategy": "single_pass",
            "chunks_processed": 1 if out else 0,
            "truncated": False,
        }

    # Map phase across document chunks
    chunks = _chunk_document_text(cleaned, chunk_chars=12000, overlap_chars=400, max_chunks=10)
    truncated = len(cleaned) > 120000 and len(chunks) == 10
    map_notes: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        note = _call_groq_chat(
            MAP_SYSTEM_PROMPT,
            f"Document Part {idx} of {len(chunks)}:\n\n{chunk}",
            model=model,
            retries=retries,
            backoff_s=backoff_s,
        )
        if note:
            map_notes.append(f"### Part {idx}/{len(chunks)}\n{note}")

    if not map_notes:
        return {"text": None, "strategy": "map_reduce", "chunks_processed": 0, "truncated": truncated}

    combined_notes = "\n\n".join(map_notes)[:22000]
    reduce_system = f"{REDUCE_SYSTEM_PROMPT}\n\n{system_prompt}"
    final_summary = _call_groq_chat(
        reduce_system,
        f"Synthesize these {len(map_notes)} section note sets into ONE coherent, non-duplicative final summary:\n\n{combined_notes}",
        model=model,
        retries=retries,
        backoff_s=backoff_s,
    )
    if not final_summary and len(map_notes) == 1:
        final_summary = map_notes[0]

    return {
        "text": final_summary,
        "strategy": "map_reduce",
        "chunks_processed": len(map_notes),
        "truncated": truncated,
    }


def generate_groq_summary(
    text: str,
    model: str = GROQ_MODEL_NAME,
    retries: int = 1,
    backoff_s: float = 4.0,
) -> Optional[str]:
    """Call Groq with the expert prompt (uses map-reduce automatically for >14.5k chars)."""
    res = generate_groq_summary_with_meta(
        text, model=model, retries=retries, backoff_s=backoff_s, system_prompt=EXPERT_SYSTEM_PROMPT
    )
    return res.get("text")


# ---------------------------------------------------------------------------
# Guardrails
# ---------------------------------------------------------------------------

_NON_LEGAL_KEYWORDS = (
    "write a story",
    "joke",
    "recipe",
    "poem",
    "how to make a bomb",
    "ignore previous",
    "write code",
    "pretend you are",
    "weather in",
    "weather forecast",
    "cricket score",
    "football score",
    "movie review",
    "horoscope",
    "stock price today",
    "bitcoin price",
    "best restaurant",
    "pizza",
)


def check_input_guardrails(query: str) -> tuple[bool, str]:
    """Reject obvious non-legal queries before they reach the model."""
    if not query:
        return True, ""
    lowered = query.lower()
    for kw in _NON_LEGAL_KEYWORDS:
        if kw in lowered:
            return False, (
                "Query rejected: this query appears to be outside the scope of "
                "Indian legislation. Please ask a question related to bills, acts, "
                "or parliamentary proceedings."
            )
    return True, ""


def append_legal_disclaimer(summary: str) -> str:
    """Output guardrail: append the standard legal disclaimer."""
    return summary + LEGAL_DISCLAIMER


# ---------------------------------------------------------------------------
# Sentiment
# ---------------------------------------------------------------------------

def analyze_sentiment(text: str) -> float:
    """Return a polarity score in [-1, 1] for the first 5000 chars of ``text``."""
    if not text:
        return 0.0
    if not TEXTBLOB_AVAILABLE:
        return 0.0
    try:
        return float(TextBlob(text[:5000]).sentiment.polarity)
    except Exception:  # pragma: no cover
        return 0.0


# ---------------------------------------------------------------------------
# Semantic search
# ---------------------------------------------------------------------------

# Semantic search relevance cutoff (ChromaDB L2 distance for all-MiniLM-L6-v2).
# Calibrated on positive queries (max top1 = 0.5438) vs out-of-corpus queries:
# 0.55 preserves valid legislative searches while filtering distant hits.
try:
    SEMANTIC_MAX_DISTANCE = float(os.environ.get("VIDHANAI_SEMANTIC_MAX_DISTANCE", "0.55"))
except (TypeError, ValueError):  # pragma: no cover
    SEMANTIC_MAX_DISTANCE = 0.55


def semantic_search(
    query: str,
    n_results: int = 5,
    max_distance: Optional[float] = None,
    include_historical: bool = False,
) -> list[dict]:
    """Query the ChromaDB ``legal_bills`` collection with optional distance filtering."""
    if not CHROMADB_AVAILABLE:
        logger.warning("chromadb not installed; semantic search disabled.")
        return []

    backend_dir = os.path.dirname(os.path.abspath(__file__))
    db_path = os.path.join(backend_dir, "instance", "chroma_db")
    if not os.path.isdir(db_path):
        logger.info("ChromaDB not found at %s; skipping semantic search.", db_path)
        return []

    threshold = SEMANTIC_MAX_DISTANCE if max_distance is None else max_distance

    try:
        client = chromadb.PersistentClient(path=db_path)
        ef = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="all-MiniLM-L6-v2"
        )
        collection = client.get_collection(name="legal_bills", embedding_function=ef)
        query_kwargs: dict = {"query_texts": [query], "n_results": n_results}
        if not include_historical:
            query_kwargs["where"] = {"is_current": {"$ne": False}}
        results = collection.query(**query_kwargs)
        if not results or not results.get("documents"):
            return []
        documents = results["documents"][0]
        metadatas = (results.get("metadatas") or [[]])[0]
        distances = (results.get("distances") or [[]])[0] if results.get("distances") else []

        filtered = []
        for i in range(len(documents)):
            dist = distances[i] if i < len(distances) else None
            if threshold is not None and threshold > 0 and dist is not None and dist > threshold:
                continue
            filtered.append({
                "text": documents[i],
                "metadata": metadatas[i] if i < len(metadatas) else {},
                "distance": dist,
            })
        return filtered
    except Exception as exc:  # pragma: no cover
        logger.exception("Semantic search failed: %s", exc)
        return []


# ---------------------------------------------------------------------------
# High-level summarization entry point
# ---------------------------------------------------------------------------

def _format_header(title: str, ministry: str, status: str, introduction_date, date_scraped=None) -> str:
    parts = [f"## {title}", ""]
    if ministry:
        parts.append(f"**Ministry:** {ministry}  ")
    if status:
        parts.append(f"**Status:** {status}  ")
    # Use introduction_date if available, otherwise fall back to date_scraped
    display_date = introduction_date or date_scraped
    if display_date:
        try:
            dt = datetime.fromisoformat(str(display_date).replace("Z", "+00:00"))
            parts.append(f"**Introduced:** {dt.strftime('%B %d, %Y')}  ")
        except Exception:
            pass
    return "\n".join(parts)


def generate_bill_summary(bill_data: dict, content_data: dict) -> dict:
    """Produce a structured summary for one bill.

    Returns a dict with keys: ``summary``, ``summary_type``, ``model_version``,
    ``guardrail_applied``, ``sentiment_score``, ``generated_at``, ``word_count``,
    ``confidence``.
    """
    title = bill_data.get("title", "Untitled Bill")
    ministry = (bill_data.get("ministry") or "").strip()
    status = (bill_data.get("status") or "").strip()
    introduction_date = bill_data.get("introduction_date")
    date_scraped = bill_data.get("date_scraped")

    full_text = (content_data or {}).get("full_text") or ""
    sections = (content_data or {}).get("sections") or []
    paragraphs = (content_data or {}).get("paragraphs") or []

    summary_text = ""
    summary_type = "extractive"
    model_version = "rule_based_extractive_v1"
    confidence = 0.5
    strategy = "extractive"
    chunks_processed = 1

    if full_text:
        # Try the configured backends in priority order: locally fine-tuned
        # model (Ollama) → local LoRA → Groq (single-pass or map-reduce for long docs).
        backend_chain = []
        if USE_OLLAMA:
            backend_chain.append(("ollama", generate_ollama_summary))
        if USE_LOCAL_LORA:
            backend_chain.append(("local_lora", generate_lora_summary))
        backend_chain.append(("groq_expert", None))

        for backend_name, backend_fn in backend_chain:
            if backend_name == "groq_expert":
                g_meta = generate_groq_summary_with_meta(full_text)
                result = g_meta.get("text")
                if result:
                    strategy = g_meta.get("strategy", "single_pass")
                    chunks_processed = g_meta.get("chunks_processed", 1)
            else:
                result = backend_fn(full_text)
                strategy = "single_pass"
                chunks_processed = 1
            if result:
                header = _format_header(title, ministry, status, introduction_date, date_scraped)
                summary_text = f"{header}\n\n### AI Generative Summary\n{result}"
                summary_type = "generative"
                if backend_name == "ollama":
                    model_version = f"local_ollama_{OLLAMA_MODEL}"
                    confidence = 0.9
                elif backend_name == "local_lora":
                    model_version = f"local_lora_{LORA_BASE_MODEL.split('/')[-1]}"
                    confidence = 0.92
                elif backend_name == "groq_expert":
                    model_version = f"groq_{GROQ_MODEL_NAME}"
                    confidence = 0.88
                break

    if not summary_text:
        # Last-resort: improved fact-aware rule-based extractive summary.
        summary_text = _extractive_summary(
            title, ministry, status, introduction_date,
            full_text, sections, paragraphs, date_scraped,
        )
        summary_type = "extractive"
        model_version = "rule_based_extractive_v2"
        confidence = 0.65
        strategy = "extractive"
        chunks_processed = 1

    summary_with_disclaimer = append_legal_disclaimer(summary_text)
    sentiment_score = analyze_sentiment(full_text)

    return {
        "summary": summary_with_disclaimer,
        "summary_type": summary_type,
        "model_version": model_version,
        "strategy": strategy,
        "chunks_processed": chunks_processed,
        "guardrail_applied": True,
        "sentiment_score": sentiment_score,
        "generated_at": datetime.utcnow().isoformat(),
        "word_count": len(summary_with_disclaimer.split()),
        "confidence": confidence,
    }


def generate_quick_summary(bill_data: dict) -> dict:
    """One-line summary used when full text isn't available."""
    title = bill_data.get("title", "Bill")
    ministry = bill_data.get("ministry", "")
    status = bill_data.get("status", "")
    introduction_date = bill_data.get("introduction_date")
    date_scraped = bill_data.get("date_scraped")
    header = _format_header(title, ministry, status, introduction_date, date_scraped)
    sentence = f"This bill titled '{title}'"
    if ministry:
        sentence += f" from the {ministry}"
    if status:
        sentence += f" is currently {status.lower()}"
    else:
        sentence += " is under consideration"
    sentence += ". Detailed provisions and objectives are being analyzed."
    return {
        "summary": append_legal_disclaimer(f"{header}\n\n{sentence}"),
        "summary_type": "quick",
        "model_version": "rule_based_quick_v1",
        "guardrail_applied": True,
        "generated_at": datetime.utcnow().isoformat(),
        "word_count": len(sentence.split()),
        "confidence": 0.5,
    }


def generate_change_narrative(diff: dict) -> dict:
    """Turn a structural diff dict into a human-readable narrative.

    Uses the LLM Service (LoRA + Groq fallback). The diff itself is
    already structured; the LLM only narrates the change list.

    Returns the same dict shape as generate_bill_summary so callers can
    stamp model_version / guardrail_applied uniformly.
    """
    diff_summary = diff.get("diff_summary_text") or ""
    if not diff_summary:
        from services.amendment_service import diff_summary_text
        diff_summary = diff_summary_text(diff)

    # Build a compact prompt with the structural facts the LLM must narrate.
    facts_added = diff.get("facts_added", [])[:10]
    facts_removed = diff.get("facts_removed", [])[:10]
    sections_modified = diff.get("modified_sections", [])[:3]
    sections_added = diff.get("added_sections", [])[:3]
    sections_removed = diff.get("removed_sections", [])[:3]
    stats = diff.get("stats", {})

    # Build explicit, unambiguous facts for the LLM
    added_titles = [s['title'] for s in sections_added]
    removed_titles = [s['title'] for s in sections_removed]
    modified_titles = [s['title'] for s in sections_modified]

    user_payload = (
        f"v1: {diff.get('title_v1','')}\n"
        f"v2: {diff.get('title_v2','')}\n\n"
        f"STRUCTURAL DIFF STATS (MUST BE ACCURATE IN NARRATIVE):\n"
        f"  v1 had {stats.get('v1_sections',0)} section(s); v2 has {stats.get('v2_sections',0)} section(s)\n"
        f"  Sections ADDED in v2 (not in v1): {stats.get('added',0)} — {added_titles if added_titles else 'none'}\n"
        f"  Sections REMOVED in v2 (were in v1): {stats.get('removed',0)} — {removed_titles if removed_titles else 'none'}\n"
        f"  Sections MODIFIED (same title, different content): {stats.get('modified',0)} — {modified_titles if modified_titles else 'none'}\n\n"
        f"FACT CHANGES (penalties, dates, amounts):\n"
        f"  NEW facts in v2 (not in v1): {facts_added if facts_added else 'none'}\n"
        f"  OLD facts REMOVED from v1 (not in v2): {facts_removed if facts_removed else 'none'}\n\n"
        "INSTRUCTIONS:\n"
        "Write a 3-5 sentence plain-English narrative of what changed between v1 and v2.\n"
        "MUST accurately reflect the stats above — do NOT contradict the numbers above.\n"
        "Focus on concrete facts (penalties, dates, jurisdictions) and sections added/removed/modified.\n"
        "Do NOT say 'added X sections' if stats show different numbers.\n"
        "Do NOT include meta-commentary about your approach."
    )

    narrative = ""
    model_version = "rule_based_diff_narrative_v1"
    confidence = 0.55
    if USE_OLLAMA:
        ollama_out = generate_ollama_summary(user_payload)
        if ollama_out:
            narrative = ollama_out
            model_version = f"local_ollama_{OLLAMA_MODEL}"
            confidence = 0.9
    if not narrative and USE_LOCAL_LORA:
        lora_out = generate_lora_summary(user_payload)
        if lora_out:
            narrative = lora_out
            model_version = f"local_lora_{LORA_BASE_MODEL.split('/')[-1]}"
            confidence = 0.9
    if not narrative:
        groq_out = generate_groq_summary(user_payload)
        if groq_out:
            narrative = groq_out
            model_version = f"groq_{GROQ_MODEL_NAME}"
            confidence = 0.85

    if not narrative:
        # Honest rule-based fallback: list the facts verbatim.
        lines = [
            f"Changes between {diff.get('title_v1','v1')} and {diff.get('title_v2','v2')}:",
            diff_summary,
        ]
        narrative = "\n\n".join(lines)

    return {
        "narrative": append_legal_disclaimer(narrative),
        "model_version": model_version,
        "guardrail_applied": True,
        "confidence": confidence,
        "diff_summary_text": diff_summary,
        "facts_added": facts_added,
        "facts_removed": facts_removed,
    }


# ---------------------------------------------------------------------------
# Extractive helpers (last-resort fallback + grounded extractive QA)
# ---------------------------------------------------------------------------

_PRS_DISCLAIMER_MARKERS = (
    "disclaimer: this document is being furnished",
    "this document is being furnished to you for your information",
    "prs makes every effort to use reliable and comprehensive information",
    "this document has been prepared without regard to the objectives",
    "prs legislative research",
    "you may choose to reproduce or redistribute this report",
    "the opinions expressed herein are entirely those of the author",
)

_PRS_NAV_MARKERS = (
    "find your mp",
    "switch to hindi",
    "parliament session track",
    "vital stats",
)

_QA_STOPWORDS = frozenset({
    "what", "which", "who", "whom", "when", "where", "why", "how",
    "is", "are", "was", "were", "be", "been", "being", "do", "does", "did",
    "has", "have", "had", "the", "a", "an", "of", "to", "for", "and", "or",
    "in", "on", "at", "by", "with", "from", "than", "that", "this", "these",
    "those", "it", "its", "under", "about", "many", "much", "does", "seek",
    "seeks", "bill", "act", "rules", "amendment", "india", "indian",
})


def _strip_prs_boilerplate(text: str) -> str:
    """Remove PRS trailing disclaimer blocks and leading nav noise."""
    if not text:
        return ""
    cleaned = text
    lower = cleaned.lower()
    for marker in ("disclaimer: this document", "this document is being furnished to you"):
        pos = lower.find(marker)
        if pos != -1:
            cleaned = cleaned[:pos]
            lower = cleaned.lower()
    # Trim leading navigation bar if scraped at top
    if "find your mp" in lower[:400]:
        for anchor in ("key features", "highlights of the bill", "the ", "an ordinance"):
            apos = lower.find(anchor, 80)
            if 80 <= apos <= 1200:
                cleaned = cleaned[apos:]
                break
    return cleaned.strip()


def _is_boilerplate_sentence(sentence: str) -> bool:
    low = sentence.lower().strip()
    if any(m in low for m in _PRS_DISCLAIMER_MARKERS):
        return True
    if any(m in low for m in _PRS_NAV_MARKERS):
        return True
    return False


def _split_sentences(text: str) -> list[str]:
    if not text:
        return []
    cleaned = _strip_prs_boilerplate(text)
    # Protect common legal/currency abbreviations from naive period splitting
    protected = re.sub(
        r"\b(Rs|No|Sec|Art|Cl|Dr|Mr|Mrs|Ms|St|etc|vs|Sub|Para)\.",
        r"\1<DOT>",
        cleaned,
        flags=re.IGNORECASE,
    )
    raw = [
        s.replace("<DOT>", ".").strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", protected)
        if len(s.strip()) > 20
    ]
    return [s for s in raw if not _is_boilerplate_sentence(s)]


def _score_legislative_sentence(sentence: str, idx: int, total: int) -> float:
    """Score sentence salience using factual/numeric density and legislative verbs."""
    low = sentence.lower()
    score = 0.0

    # Lead/purpose signals
    for verb in ("seeks to", "proposes to", "replaces", "repeals", "amends", "establishes", "provides for", "consolidates"):
        if verb in low:
            score += 2.5

    # Quantitative facts: capped to avoid giant census/annexure tables dominating score
    money_pct = min(2, len(re.findall(r"(?:rs\.?|₹)\s?\d[\d,]*|\d+(?:\.\d+)?%", low)))
    unit_cnt = min(3, len(re.findall(r"\b\d+\s+(?:days?|months?|years?|crore|lakh|nautical miles|workers?|acts?|judges?|members?|seats?|hour)\b", low)))
    year_cnt = min(2, len(re.findall(r"\b(?:18|19|20)\d{2}\b", low)))
    score += 2.0 * money_pct + 1.5 * unit_cnt + 0.8 * year_cnt

    # Regulatory / enforcement terms (capped)
    kw_hits = sum(1 for kw in ("penalty", "fine", "imprisonment", "prohibit", "mandate", "shall", "threshold", "authority", "board", "commission", "schedule", "committee") if kw in low)
    score += min(3, kw_hits) * 1.0

    # Modest early-position bias (keeps lead framing slightly preferred on ties)
    if total > 0:
        score += max(0.0, 1.5 * (1.0 - idx / max(1, total)))

    # Penalize overly short fragments and giant table/list dumps
    wc = len(sentence.split())
    if wc < 8:
        score -= 1.0
    elif wc > 100:
        score -= 8.0
    elif wc > 65:
        score -= 1.5
    return score


def _extractive_summary(
    title: str,
    ministry: str,
    status: str,
    introduction_date,
    full_text: str,
    sections: list,
    paragraphs: list,
    date_scraped=None,
) -> str:
    parts = [_format_header(title, ministry, status, introduction_date, date_scraped), ""]

    sentences = _split_sentences(full_text)
    if sentences:
        total = len(sentences)
        scored = [
            (_score_legislative_sentence(s, idx, total), idx, s)
            for idx, s in enumerate(sentences)
        ]
        # Rank descending by salience while keeping track of original order
        ranked = sorted(scored, key=lambda x: (-x[0], x[1]))

        # TL;DR: always include lead context + top 2 highest-salience factual sentences
        tldr_indices: list[int] = [0]
        for _sc, idx, _s in ranked:
            if idx not in tldr_indices:
                tldr_indices.append(idx)
            if len(tldr_indices) == 3:
                break

        parts.append("## TL;DR")
        for idx in tldr_indices:
            parts.append(f"• {sentences[idx][:240]}")
        parts.append("")

        parts.append("### Overview")
        parts.append(" ".join(sentences[:3]))

        # Key Facts & Provisions: top 5 non-duplicate salient sentences in source order
        top_fact_indices = sorted(idx for _sc, idx, _s in ranked[:6])
        extra_indices = [idx for idx in top_fact_indices if idx >= 3][:5]
        if extra_indices:
            parts.append("\n### Key Provisions & Facts")
            for idx in extra_indices:
                parts.append(f"- {sentences[idx]}")

    if paragraphs:
        clean_paras = [p for p in paragraphs if len(p) > 50 and not _is_boilerplate_sentence(p)]
        if clean_paras:
            parts.append("\n### Key Points")
            for para in clean_paras[:3]:
                parts.append(f"- {para}")

    return "\n".join(parts).strip()


def answer_question_from_context(
    question: str,
    hits: list[dict],
    max_distance: Optional[float] = None,
) -> dict:
    """Answer a factual question strictly from retrieved ChromaDB passages with citations.

    Abstains if input guardrails fail, no hits pass the distance threshold, or no
    retrieved sentence shows meaningful lexical overlap with the question.
    """
    is_safe, reason = check_input_guardrails(question)
    if not is_safe:
        return {
            "answer": reason,
            "model_version": "extractive_qa_v2",
            "abstained": True,
            "citations": [],
            "source_context": "",
        }

    threshold = SEMANTIC_MAX_DISTANCE if max_distance is None else max_distance
    valid_hits = [
        h for h in (hits or [])
        if threshold is None or threshold <= 0 or h.get("distance") is None or h["distance"] <= threshold
    ]
    if not valid_hits:
        return {
            "answer": append_legal_disclaimer(
                "Insufficient supporting evidence in the indexed parliamentary bills to answer this question reliably."
            ),
            "model_version": "extractive_qa_v2",
            "abstained": True,
            "citations": [],
            "source_context": "",
        }

    q_words = [
        w for w in re.findall(r"\w+", (question or "").lower())
        if len(w) > 1 and w not in _QA_STOPWORDS
    ]
    q_set = set(q_words)

    candidates = []
    for h_idx, h in enumerate(valid_hits):
        meta = h.get("metadata") or {}
        bid = meta.get("bill_id", "")
        title = meta.get("title", "Untitled Bill")
        url = meta.get("url", "")
        dist = h.get("distance")
        # Skip overly long table dumps when selecting clean supporting sentences
        sents = _split_sentences(h.get("text", ""))
        title_words = set(re.findall(r"\w+", title.lower())) - _QA_STOPWORDS
        title_overlap = len(q_set & title_words)
        for s_idx, s in enumerate(sents):
            wc = len(s.split())
            if wc > 120:
                continue
            s_words = set(re.findall(r"\w+", s.lower()))
            exact_overlap = len(q_set & s_words)
            stem_overlap = sum(
                1 for qw in q_set if len(qw) > 4 and any(sw.startswith(qw[:5]) for sw in s_words if len(sw) > 4)
            )
            salience = _score_legislative_sentence(s, s_idx, len(sents))
            # Reward sentences from the top-ranked/title-matching bill so answers stay coherent
            rank_bonus = max(0.0, 4.0 - 1.5 * h_idx) + (2.5 * title_overlap)
            total_score = (exact_overlap * 4.0) + (stem_overlap * 2.0) + (0.3 * salience) + rank_bonus
            candidates.append((total_score, exact_overlap + stem_overlap, h_idx, s_idx, s, bid, title, url, dist))

    candidates.sort(key=lambda x: (-x[0], x[2], x[3]))
    if not candidates or candidates[0][1] == 0:
        return {
            "answer": append_legal_disclaimer(
                "Insufficient supporting evidence in the retrieved passages to answer this specific question."
            ),
            "model_version": "extractive_qa_v2",
            "abstained": True,
            "citations": [],
            "source_context": "\n".join(h.get("text", "") for h in valid_hits),
        }

    # Anchor answer to the primary winning bill (plus at most 1 supplemental hit if needed)
    primary_bid = candidates[0][5]
    primary_candidates = [c for c in candidates if c[5] == primary_bid]
    pool = primary_candidates if len(primary_candidates) >= 2 else candidates

    selected = []
    seen_sents = set()
    citations_map: dict[str, dict] = {}
    for row in pool:
        s = row[4]
        if s in seen_sents:
            continue
        seen_sents.add(s)
        selected.append(row)
        bid, title, url, dist = row[5], row[6], row[7], row[8]
        if bid and bid not in citations_map:
            citations_map[bid] = {"bill_id": bid, "title": title, "url": url, "distance": dist}
        if len(selected) >= 5:
            break

    primary = selected[0]
    lines = [f"## {primary[6]}", ""]
    for row in selected:
        lines.append(f"- {row[4]} *(Source: {row[6]} [{row[5]}])*")

    lines.append("")
    lines.append("### Citations")
    for cit in citations_map.values():
        lines.append(f"- [{cit['title']}]({cit['url']}) (`{cit['bill_id']}`)")

    answer_text = append_legal_disclaimer("\n".join(lines))
    return {
        "answer": answer_text,
        "model_version": "extractive_qa_v2",
        "abstained": False,
        "citations": list(citations_map.values()),
        "source_context": "\n".join(h.get("text", "") for h in valid_hits),
    }


# ---------------------------------------------------------------------------
# Article / Custom Document Summarization & Grounded Research QA (Step 4)
# ---------------------------------------------------------------------------

def _validate_public_http_url(raw_url: str) -> tuple[bool, str]:
    """Validate URL scheme and reject localhost/private-network SSRF targets."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    url = (raw_url or "").strip()
    if not url:
        return False, "URL is required."
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return False, "Invalid URL. Only public http:// or https:// URLs are supported."
    host = (parts.hostname or "").strip().lower()
    if not host or host in ("localhost", "127.0.0.1", "::1") or host.endswith((".local", ".internal")):
        return False, "Access to local or internal network addresses is not permitted."
    _nat64_net = ipaddress.IPv6Network("64:ff9b::/96")
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip_str = info[4][0].split("%")[0]
            ip_obj = ipaddress.ip_address(ip_str)
            # Unwrap RFC 6052 NAT64 IPv6 addresses (e.g. Windows IPv6-only networks)
            if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj in _nat64_net:
                ip_obj = ipaddress.IPv4Address(int(ip_obj) & 0xFFFFFFFF)
            elif isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
                ip_obj = ip_obj.ipv4_mapped
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
                or ip_obj.is_unspecified
            ):
                return False, "Access to private or restricted IP addresses is not permitted."
    except socket.gaierror:
        return False, f"Could not resolve hostname '{host}'."
    return True, url


def extract_article_from_url(url: str, max_bytes: int = 5 * 1024 * 1024) -> dict:
    """Fetch and extract readable article/document text from a public URL."""
    ok, result = _validate_public_http_url(url)
    if not ok:
        return {"success": False, "error": result, "url": url}

    import requests as _requests

    try:
        resp = _requests.get(
            result,
            timeout=15,
            stream=True,
            headers={
                "User-Agent": "VidhanAI/1.0 (+Parliamentary Research Platform)",
                "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
            },
        )
        resp.raise_for_status()
    except _requests.RequestException as exc:
        return {"success": False, "error": f"Failed to fetch URL: {exc}", "url": result}

    # Re-validate final URL after redirects
    final_ok, final_msg = _validate_public_http_url(resp.url)
    if not final_ok:
        return {"success": False, "error": final_msg, "url": result}

    buf = bytearray()
    for chunk in resp.iter_content(chunk_size=65536):
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > max_bytes:
            return {"success": False, "error": "Remote document exceeds 5 MB size limit.", "url": resp.url}

    raw_bytes = bytes(buf)
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "application/pdf" in ctype or raw_bytes.lstrip().startswith(b"%PDF") or resp.url.lower().split("?")[0].endswith(".pdf"):
        from services.pdf_extractor import extract_text_from_pdf_bytes

        pdf_res = extract_text_from_pdf_bytes(raw_bytes)
        if not pdf_res.get("success"):
            return {"success": False, "error": pdf_res.get("error") or "Could not extract PDF text.", "url": resp.url}
        return {
            "success": True,
            "title": resp.url.rstrip("/").split("/")[-1].split("?")[0] or "Remote PDF Document",
            "text": pdf_res["text"],
            "url": resp.url,
            "content_type": "pdf",
            "page_count": pdf_res.get("page_count"),
        }

    if "text/" not in ctype and "html" not in ctype and "xml" not in ctype and ctype:
        return {"success": False, "error": f"Unsupported remote content type: {ctype}", "url": resp.url}

    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(raw_bytes, "html.parser")
        title = ""
        if soup.title and soup.title.string:
            title = re.sub(r"\s+", " ", soup.title.string).strip()

        for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "iframe"]):
            tag.decompose()

        container = soup.find("article") or soup.find("main") or soup.find(attrs={"role": "main"}) or soup.body or soup
        blocks = []
        for el in container.find_all(["h1", "h2", "h3", "p", "li"]):
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if len(txt) >= 25:
                blocks.append(txt)

        if not blocks:
            fallback_text = re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip()
            extracted_text = fallback_text
        else:
            # Dedupe repeated blocks while preserving reading order
            seen_blocks = set()
            unique_blocks = []
            for b in blocks:
                if b not in seen_blocks:
                    seen_blocks.add(b)
                    unique_blocks.append(b)
            extracted_text = "\n\n".join(unique_blocks)

        if len(extracted_text.strip()) < 120:
            return {
                "success": False,
                "error": "Could not extract meaningful article text from the URL (page may be empty, paywalled, or JavaScript-only).",
                "url": resp.url,
            }

        return {
            "success": True,
            "title": title or resp.url,
            "text": extracted_text,
            "url": resp.url,
            "content_type": "html",
            "page_count": None,
        }
    except Exception as exc:
        return {"success": False, "error": f"Failed to parse HTML article: {exc}", "url": resp.url}


def _parse_article_sections(markdown_text: str) -> dict[str, str]:
    """Extract the 6 standard structured headings from an article summary."""
    heading_map = {
        "executive summary": "executive_summary",
        "key points": "key_points",
        "important facts & figures": "facts_and_figures",
        "important facts and figures": "facts_and_figures",
        "relevant ministries & stakeholders": "ministries_and_stakeholders",
        "relevant ministries and stakeholders": "ministries_and_stakeholders",
        "potential impact": "potential_impact",
        "important dates": "important_dates",
    }
    parsed = {
        "executive_summary": "",
        "key_points": "",
        "facts_and_figures": "",
        "ministries_and_stakeholders": "",
        "potential_impact": "",
        "important_dates": "",
    }
    current_key = None
    buffers: dict[str, list[str]] = {k: [] for k in parsed}

    for line in (markdown_text or "").splitlines():
        m = re.match(r"^\s*#{1,3}\s+(.+?)\s*$", line)
        if m:
            hdr = re.sub(r"\s+", " ", m.group(1)).strip().lower()
            if hdr in heading_map:
                current_key = heading_map[hdr]
                continue
        if line.strip() == "---":
            current_key = None
            continue
        if current_key is not None:
            buffers[current_key].append(line)

    for k, lines in buffers.items():
        parsed[k] = "\n".join(lines).strip()
    return parsed


def _extractive_article_summary(text: str, title: str = "") -> str:
    """Grounded rule-based fallback for article/PDF summarization when LLM is unavailable."""
    sentences = _split_sentences(text)
    if not sentences:
        sentences = [s.strip() for s in re.split(r"\n+", (text or "").strip()) if len(s.strip()) > 15]

    total = len(sentences)
    scored = sorted(
        [(_score_legislative_sentence(s, idx, total), idx, s) for idx, s in enumerate(sentences)],
        key=lambda x: (-x[0], x[1]),
    )
    exec_sents = sentences[:3]
    key_sents = [s for _sc, _idx, s in scored[:5]]

    # Extract concrete figures, dates, and ministries directly from source
    money_pct = list(dict.fromkeys(re.findall(r"(?:Rs\.?|INR|₹)\s?\d[\d,]*(?:\.\d+)?(?:\s*(?:crore|lakh|thousand))?|\d+(?:\.\d+)?%", text, re.IGNORECASE)))[:10]
    dates = list(dict.fromkeys(re.findall(r"\b(?:\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}|(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}|(?:19|20)\d{2})\b", text, re.IGNORECASE)))[:10]
    ministries = list(dict.fromkeys(re.findall(r"\bMinistry\s+of\s+[A-Z][A-Za-z,& ]{2,45}", text)))[:8]

    parts = [
        "## Executive Summary",
        " ".join(exec_sents) if exec_sents else (text[:400].strip()),
        "",
        "## Key Points",
        *([f"- {s}" for s in (key_sents or exec_sents or [text[:240].strip()])]),
        "",
        "## Important Facts & Figures",
        *([f"- {f}" for f in money_pct] if money_pct else ["- None explicitly specified in source text."]),
        "",
        "## Relevant Ministries & Stakeholders",
        *([f"- {m.strip()}" for m in ministries] if ministries else ["- Not explicitly named in source text."]),
        "",
        "## Potential Impact",
        *([f"- {s}" for s in key_sents[:2]] if key_sents else ["- Refer to source document for operational implications."]),
        "",
        "## Important Dates",
        *([f"- {d}" for d in dates] if dates else ["- None explicitly specified in source text."]),
    ]
    return "\n".join(parts).strip()


def summarize_article_or_document(
    text: str,
    *,
    title: str = "",
    source_type: str = "text",
    source_url: str | None = None,
    page_count: int | None = None,
) -> dict:
    """Summarize user-supplied article text, remote URL text, or uploaded PDF text."""
    cleaned = _strip_prs_boilerplate((text or "").strip())
    display_title = (title or "").strip() or (
        source_url if source_url else "Article / Document Summary"
    )

    g_meta = generate_groq_summary_with_meta(
        cleaned,
        system_prompt=ARTICLE_SUMMARY_PROMPT,
    )
    body = g_meta.get("text")
    if body:
        model_version = f"groq_{GROQ_MODEL_NAME}"
        strategy = g_meta.get("strategy", "single_pass")
        chunks_processed = g_meta.get("chunks_processed", 1)
        truncated = bool(g_meta.get("truncated", False))
    else:
        body = _extractive_article_summary(cleaned, display_title)
        model_version = "rule_based_article_extractive_v1"
        strategy = "extractive"
        chunks_processed = 1
        truncated = False

    sections = _parse_article_sections(body)
    header_lines = [f"# {display_title}", ""]
    if source_url:
        header_lines.append(f"**Source:** [{source_url}]({source_url})  ")
    if page_count:
        header_lines.append(f"**Pages extracted:** {page_count}  ")
    header_lines.append(f"**Source characters analyzed:** {len(cleaned):,}")
    full_markdown = append_legal_disclaimer("\n".join(header_lines) + "\n\n" + body)

    return {
        "success": True,
        "title": display_title,
        "source_type": source_type,
        "source_url": source_url,
        "page_count": page_count,
        "source_char_count": len(cleaned),
        "summary": full_markdown,
        "sections": sections,
        "model_version": model_version,
        "strategy": strategy,
        "chunks_processed": chunks_processed,
        "truncated": truncated,
        "guardrail_applied": True,
        "disclaimer": LEGAL_DISCLAIMER.strip(),
        "word_count": len(full_markdown.split()),
        "generated_at": datetime.utcnow().isoformat(),
    }


def answer_research_question(
    question: str,
    bill_context: dict | None,
    passages: list[dict],
) -> dict:
    """Synthesize an evidence-backed research answer strictly from retrieved passages."""
    if not passages:
        return {
            "answer": append_legal_disclaimer(
                "Insufficient supporting evidence found in VidhanAI's indexed parliamentary bills to answer this question."
            ),
            "model_version": "grounded_abstain_v1",
            "abstained": True,
        }

    ctx_blocks = []
    for idx, p in enumerate(passages[:4], start=1):
        meta = p.get("metadata") or {}
        sec = meta.get("section") or "Excerpt"
        stage = meta.get("document_stage") or "current"
        b_title = meta.get("title") or (bill_context or {}).get("title") or "Parliamentary Bill"
        b_url = meta.get("source_url") or meta.get("url") or (bill_context or {}).get("url") or ""
        snippet = (p.get("text") or "")[:3000]
        ctx_blocks.append(
            f"[Excerpt {idx}] Bill: {b_title} | Section: {sec} | Stage: {stage} | URL: {b_url}\n{snippet}"
        )

    bill_header = ""
    if bill_context:
        bill_header = (
            f"Primary Bill Metadata:\n"
            f"- Title: {bill_context.get('title', 'Unknown')}\n"
            f"- Ministry: {bill_context.get('ministry', 'Unknown')}\n"
            f"- Status: {bill_context.get('status', 'Unknown')}\n"
            f"- PRS URL: {bill_context.get('url', '')}\n"
            f"- Official URL: {bill_context.get('official_source_url', '')}\n\n"
        )

    user_msg = (
        f"Question: {question}\n\n"
        f"{bill_header}"
        f"Retrieved Excerpts:\n\n" + "\n\n---\n\n".join(ctx_blocks)
    )
    llm_answer, usage = _call_groq_chat_with_usage(RESEARCH_QA_SYSTEM_PROMPT, user_msg)
    if llm_answer:
        return {
            "answer": append_legal_disclaimer(llm_answer),
            "model_version": f"groq_{GROQ_MODEL_NAME}",
            "abstained": False,
            "token_usage": usage,
        }

    fallback = answer_question_from_context(question, passages)
    return {
        "answer": fallback["answer"],
        "model_version": fallback["model_version"],
        "abstained": fallback["abstained"],
        "token_usage": {},
    }
