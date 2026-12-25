"""PDF download, text extraction, and deterministic content normalization.

Safeguards:
    - Uses pdfplumber (plus pdfminer fallback) verified in backend/.venv.
    - Rejects empty, non-PDF, HTML error pages, and image-only PDFs gracefully
      instead of overwriting an existing valid BillContent / BillVersion baseline.
    - Collapses formatting/whitespace/page-number jitter before hashing so
      insignificant layout differences never create false BillVersion records.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import time
import unicodedata
from typing import Any

import requests

from services.sansad_client import encode_sansad_file_url

logger = logging.getLogger(__name__)

MAX_PDF_BYTES = 25 * 1024 * 1024  # 25 MB safety limit
MIN_MEANINGFUL_TEXT_CHARS = 80

# Common header/footer noise repeated across parliamentary PDF pages.
_NOISE_LINE_PATTERNS = [
    re.compile(r"^\s*\d+\s*$"),  # standalone page number
    re.compile(r"^\s*Page\s+\d+(?:\s+of\s+\d+)?\s*$", re.IGNORECASE),
    re.compile(r"^\s*-\s*\d+\s*-\s*$"),
    re.compile(r"^\s*_{3,}\s*$"),
]


def normalize_bill_text(text: str | None) -> str:
    """Normalize bill text so whitespace/pagination jitter hashes identically.

    Preserves substantive words, section numbers, dates, and financial figures.
    """
    if not text:
        return ""

    cleaned = unicodedata.normalize("NFKC", text)
    # Remove soft hyphens / zero-width chars and rejoin line-broken hyphenations safely.
    cleaned = cleaned.replace("\u00ad", "").replace("\u200b", "")
    cleaned = re.sub(r"([A-Za-z])-\s*\n\s*([a-z])", r"\1\2", cleaned)

    kept_lines: list[str] = []
    for raw_line in cleaned.splitlines():
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        if not line:
            continue
        if any(pat.match(line) for pat in _NOISE_LINE_PATTERNS):
            continue
        kept_lines.append(line)

    canonical = "\n".join(kept_lines)
    # Normalize curly quotes & dashes to ASCII equivalents.
    canonical = (
        canonical.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    return canonical.strip()


def hash_normalized_text(text: str | None) -> str:
    """Compute SHA-256 hash over formatting-normalized bill text."""
    canonical = normalize_bill_text(text)
    if not canonical:
        return ""
    # Collapse all whitespace into single spaces specifically for hash invariance
    # against line-wrap changes in re-exported PDFs/HTML.
    compact = re.sub(r"\s+", " ", canonical).strip()
    return hashlib.sha256(compact.encode("utf-8")).hexdigest()


def extract_text_from_pdf_bytes(pdf_bytes: bytes) -> dict[str, Any]:
    """Extract readable text from in-memory PDF bytes using pdfplumber/pdfminer."""
    if not pdf_bytes or not pdf_bytes.lstrip().startswith(b"%PDF"):
        return {
            "success": False,
            "text": "",
            "normalized_text": "",
            "content_hash": "",
            "page_count": 0,
            "error": "Response is not a valid PDF header (%PDF missing)",
        }

    pages_text: list[str] = []
    page_count = 0

    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page_count = len(pdf.pages)
            for page in pdf.pages:
                extracted = page.extract_text() or ""
                if extracted.strip():
                    pages_text.append(extracted)
    except Exception as exc:
        logger.warning("pdfplumber extraction error: %s", exc)
        # Fallback to pdfminer.six if pdfplumber hits an odd object stream.
        try:
            from pdfminer.high_level import extract_text as pdfminer_extract

            miner_text = pdfminer_extract(io.BytesIO(pdf_bytes)) or ""
            if miner_text.strip():
                pages_text = [miner_text]
        except Exception as miner_exc:
            return {
                "success": False,
                "text": "",
                "normalized_text": "",
                "content_hash": "",
                "page_count": page_count,
                "error": f"PDF extraction failed: {exc}; pdfminer fallback failed: {miner_exc}",
            }

    raw_text = "\n\n".join(pages_text).strip()
    normalized = normalize_bill_text(raw_text)
    if len(normalized) < MIN_MEANINGFUL_TEXT_CHARS:
        return {
            "success": False,
            "text": raw_text,
            "normalized_text": normalized,
            "content_hash": "",
            "page_count": page_count,
            "error": (
                f"Extracted text too short ({len(normalized)} chars); "
                "PDF may be scanned/image-only or empty"
            ),
        }

    return {
        "success": True,
        "text": raw_text,
        "normalized_text": normalized,
        "content_hash": hash_normalized_text(normalized),
        "page_count": page_count,
        "error": None,
    }


def download_and_extract_pdf(
    pdf_url: str,
    *,
    session: requests.Session | None = None,
    timeout: int = 30,
    max_retries: int = 2,
    max_bytes: int = MAX_PDF_BYTES,
) -> dict[str, Any]:
    """Download a remote PDF safely and extract normalized text."""
    encoded_url = encode_sansad_file_url(pdf_url)
    if not encoded_url:
        return {
            "success": False,
            "url": pdf_url,
            "text": "",
            "normalized_text": "",
            "content_hash": "",
            "page_count": 0,
            "error": "Empty PDF URL",
        }

    http = session or requests.Session()
    last_err: str | None = None

    for attempt in range(1, max_retries + 1):
        try:
            resp = http.get(
                encoded_url,
                timeout=timeout,
                stream=True,
                headers={"User-Agent": "VidhanAI/1.0 (+Parliamentary Research Platform)"},
            )
            resp.raise_for_status()

            content_length = resp.headers.get("Content-Length")
            if content_length and int(content_length) > max_bytes:
                return {
                    "success": False,
                    "url": encoded_url,
                    "text": "",
                    "normalized_text": "",
                    "content_hash": "",
                    "page_count": 0,
                    "error": f"PDF exceeds size limit ({content_length} > {max_bytes} bytes)",
                }

            buf = io.BytesIO()
            total = 0
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    return {
                        "success": False,
                        "url": encoded_url,
                        "text": "",
                        "normalized_text": "",
                        "content_hash": "",
                        "page_count": 0,
                        "error": f"Streamed PDF exceeds {max_bytes} bytes",
                    }
                buf.write(chunk)

            extracted = extract_text_from_pdf_bytes(buf.getvalue())
            extracted["url"] = encoded_url
            extracted["bytes_downloaded"] = total
            return extracted

        except Exception as exc:
            last_err = str(exc)
            logger.warning(
                "PDF download failed (attempt %d/%d) url=%s err=%s",
                attempt,
                max_retries,
                encoded_url,
                exc,
            )
            if attempt < max_retries:
                time.sleep(1.5 * attempt)

    return {
        "success": False,
        "url": encoded_url,
        "text": "",
        "normalized_text": "",
        "content_hash": "",
        "page_count": 0,
        "error": f"Download failed: {last_err}",
    }
