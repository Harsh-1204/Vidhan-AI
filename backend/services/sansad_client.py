"""Official Sansad (Digital Sansad) parliamentary bills API client.

Uses the verified unified endpoints discovered on sansad.in/ls and sansad.in/rs:
    - GET https://sansad.in/api_rs/legislation/getBills
    - GET https://sansad.in/api_rs/legislation/getMinistryName
    - GET https://sansad.in/api_rs/legislation/getBillCategories
    - GET https://sansad.in/api_rs/legislation/getBillTypes
    - GET https://sansad.in/api_rs/legislation/getBillStatus
    - GET https://sansad.in/api_ls/business/getAllLoksabhaAndSession

Safeguards derived from live API verification:
    1. Date-range filters MUST be DD/MM/YYYY pairs; ISO YYYY-MM-DD pairs cause
       HTTP 500 or empty responses on Sansad.
    2. Record fields contain mixed date formats (YYYY-MM-DD HH:MM:SS.0 vs DD/MM/YYYY),
       trailing whitespace, mixed-case ministries, and nullable statuses.
    3. Document URLs under /getFile/... frequently contain unencoded spaces and
       occasionally omit the .pdf suffix (e.g. corrigenda).
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import requests

logger = logging.getLogger(__name__)

SANSAD_BILLS_URL = "https://sansad.in/api_rs/legislation/getBills"
SANSAD_META_ENDPOINTS = {
    "ministries": "https://sansad.in/api_rs/legislation/getMinistryName",
    "categories": "https://sansad.in/api_rs/legislation/getBillCategories",
    "types": "https://sansad.in/api_rs/legislation/getBillTypes",
    "statuses": "https://sansad.in/api_rs/legislation/getBillStatus",
    "ls_sessions": "https://sansad.in/api_ls/business/getAllLoksabhaAndSession?locale=en",
}

OFFICIAL_PORTAL_URLS = {
    "Lok Sabha": "https://sansad.in/ls/legislation/bills",
    "Rajya Sabha": "https://sansad.in/rs/legislation/bills",
}

# Ordered parliamentary document stages from earliest to latest.
DOCUMENT_STAGE_FIELDS = [
    ("introduced", "billIntroducedFile", False),
    ("passed_ls", "billPassedInLSFile", True),
    ("passed_rs", "billPassedInRSFile", True),
    ("passed_both", "billPassedInBothHousesFile", True),
    ("corrigenda", "errataFile", True),
    ("assented", "billGazettedFile", True),
]


def encode_sansad_file_url(url: str | None) -> str | None:
    """Percent-encode unescaped path spaces/characters in Sansad getFile URLs."""
    if not url or not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    encoded_path = quote(parts.path, safe="/:%-_.~")
    return urlunsplit((parts.scheme, parts.netloc, encoded_path, parts.query, parts.fragment))


def parse_sansad_date(value: str | None) -> datetime | None:
    """Parse mixed Sansad date strings safely without guessing."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%d/%m/%Y",
        "%d-%m-%Y",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def clean_bill_title(raw_title: str | None) -> str:
    """Normalize display spacing and strip appended bilingual Hindi duplicates if present."""
    if not raw_title or not isinstance(raw_title, str):
        return ""
    text = re.sub(r"\s+", " ", raw_title).strip()
    # Some Sansad records append Hindi text after an ASCII English title or vice-versa.
    ascii_part = re.sub(r"[\u0900-\u097F]+", " ", text)
    ascii_part = re.sub(r"\s+", " ", ascii_part).strip(" -|/,")
    if ascii_part and len(ascii_part) >= 8:
        return ascii_part
    return text


def format_sansad_date_filter(dt: datetime | str) -> str:
    """Format a date strictly as DD/MM/YYYY required by getBills."""
    if isinstance(dt, datetime):
        return dt.strftime("%d/%m/%Y")
    text = str(dt).strip()
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text):
        return text
    parsed = parse_sansad_date(text)
    if parsed is None:
        raise ValueError(f"Unsupported date format for Sansad filter: {dt!r}")
    return parsed.strftime("%d/%m/%Y")


def is_english_document_url(url: str | None) -> bool:
    """Detect Hindi-only Sansad file URLs so English text isn't corrupted."""
    if not url:
        return False
    lowered = url.lower()
    decoded = unquote(lowered)
    if "/hindi/" in decoded or "/h%20errata" in lowered or "/h errata" in decoded:
        return False
    if re.search(r"(?:^|[/_\-\s.%])hindi(?:[/_\-\s%.]|$)", decoded):
        return False
    if re.search(r"(?:^|/)h(?:[ _-])?errata", decoded):
        return False
    return True


def normalize_sansad_record(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert one 25-field Sansad API record into VidhanAI's normalized schema."""
    house = (raw.get("billIntroducedInHouse") or "").strip() or None
    bill_number = str(raw.get("billNumber") or "").strip() or None
    bill_year_raw = raw.get("billYear")
    try:
        bill_year = int(bill_year_raw) if bill_year_raw is not None else None
    except (TypeError, ValueError):
        bill_year = None

    title = clean_bill_title(raw.get("billName"))
    ministry = re.sub(r"\s+", " ", str(raw.get("ministryName") or "")).strip() or None
    status = str(raw.get("status") or "").strip() or None
    bill_type = str(raw.get("billType") or "").strip() or None
    bill_category = str(raw.get("billCategory") or "").strip() or None
    introduced_by = re.sub(r"\s+", " ", str(raw.get("billIntroducedBy") or "")).strip() or None
    act_no = str(raw.get("actNo") or "").strip() or None
    act_year = str(raw.get("actYear") or "").strip() or None
    act_number = f"{act_no} of {act_year}" if act_no and act_year else act_no

    intro_date = parse_sansad_date(raw.get("billIntroducedDate"))
    passed_ls_date = parse_sansad_date(raw.get("billPassedInLSDate"))
    passed_rs_date = parse_sansad_date(raw.get("billPassedInRSDate"))
    assented_date = parse_sansad_date(raw.get("billAssentedDate"))

    stages: list[dict[str, Any]] = []
    for stage_key, field_name, is_official_amendment in DOCUMENT_STAGE_FIELDS:
        raw_file = raw.get(field_name)
        encoded = encode_sansad_file_url(raw_file)
        if not encoded:
            continue
        stages.append({
            "stage": stage_key,
            "field": field_name,
            "pdf_url": encoded,
            "is_official_amendment": is_official_amendment,
            "is_english": is_english_document_url(encoded),
        })

    # Prefer latest available English substantive statutory stage over corrigenda/errata.
    english_stages = [s for s in stages if s["is_english"]]
    statutory_stages = [s for s in english_stages if s.get("stage") != "corrigenda"]
    latest_stage = (
        statutory_stages[-1]
        if statutory_stages
        else (english_stages[-1] if english_stages else (stages[-1] if stages else None))
    )
    primary_pdf_url = latest_stage["pdf_url"] if latest_stage else None

    official_portal = OFFICIAL_PORTAL_URLS.get(house or "", "https://sansad.in/ls/legislation/bills")

    return {
        "source_name": "Sansad",
        "bill_number": bill_number,
        "bill_year": bill_year,
        "house": house,
        "title": title,
        "raw_title": raw.get("billName"),
        "ministry": ministry,
        "status": status,
        "bill_type": bill_type,
        "bill_category": bill_category,
        "introduced_by": introduced_by,
        "introduction_date": intro_date,
        "passed_ls_date": passed_ls_date,
        "passed_rs_date": passed_rs_date,
        "assented_date": assented_date,
        "act_number": act_number,
        "official_source_url": primary_pdf_url or official_portal,
        "portal_url": official_portal,
        "primary_pdf_url": primary_pdf_url,
        "latest_stage": latest_stage["stage"] if latest_stage else None,
        "document_stages": stages,
        "committee_report_url": encode_sansad_file_url(raw.get("reportFile")),
        "synopsis_url": encode_sansad_file_url(raw.get("billSynopsisFile")),
        "raw_payload": raw,
    }


class SansadClient:
    """Resilient HTTP client for official Digital Sansad legislation APIs."""

    def __init__(
        self,
        timeout: int = 25,
        max_retries: int = 3,
        min_delay_sec: float = 0.8,
        backoff_sec: float = 1.5,
    ):
        self.timeout = timeout
        self.max_retries = max_retries
        self.min_delay_sec = min_delay_sec
        self.backoff_sec = backoff_sec
        self._last_request_ts = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "VidhanAI/1.0 (+Parliamentary Research Platform)",
            "Accept": "application/json, text/plain, */*",
        })

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self.min_delay_sec:
            time.sleep(self.min_delay_sec - elapsed)
        self._last_request_ts = time.monotonic()

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle()
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                resp.raise_for_status()
                return resp.json()
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                logger.warning(
                    "Sansad request failed (attempt %d/%d) url=%s err=%s",
                    attempt,
                    self.max_retries,
                    url,
                    exc,
                )
                if attempt < self.max_retries:
                    time.sleep(self.backoff_sec * (2 ** (attempt - 1)))
        raise RuntimeError(f"Sansad API failed after {self.max_retries} attempts: {last_exc}") from last_exc

    def fetch_metadata_lookups(self) -> dict[str, Any]:
        """Fetch verified official lookup lists (ministries, categories, types, statuses)."""
        results: dict[str, Any] = {}
        for key, url in SANSAD_META_ENDPOINTS.items():
            results[key] = self._get_json(url)
        return results

    def fetch_bills(
        self,
        *,
        house: str = "",
        bill_year: int | None = None,
        bill_name: str | None = None,
        ministry_name: str | None = None,
        bill_type: str | None = None,
        bill_category: str | None = None,
        bill_status: str | None = None,
        intro_date_from: datetime | str | None = None,
        intro_date_to: datetime | str | None = None,
        page: int = 1,
        size: int = 25,
        locale: str = "en",
        sort_on: str = "billIntroducedDate",
        sort_by: str = "desc",
    ) -> dict[str, Any]:
        """Query Sansad getBills endpoint with validated parameters."""
        if (intro_date_from and not intro_date_to) or (intro_date_to and not intro_date_from):
            raise ValueError("Sansad getBills requires BOTH intro_date_from and intro_date_to together.")

        params: dict[str, Any] = {
            "house": house,
            "page": max(1, int(page)),
            "size": min(100, max(1, int(size))),
            "locale": locale,
            "sortOn": sort_on,
            "sortBy": sort_by,
        }
        if bill_year is not None:
            params["billYear"] = int(bill_year)
        if bill_name:
            params["billName"] = bill_name.strip()
        if ministry_name:
            params["ministryName"] = ministry_name.strip()
        if bill_type:
            params["billType"] = bill_type.strip()
        if bill_category:
            params["billCategory"] = bill_category.strip()
        if bill_status:
            params["billStatus"] = bill_status.strip()
        if intro_date_from and intro_date_to:
            params["introductionDateFrom"] = format_sansad_date_filter(intro_date_from)
            params["introductionDateTo"] = format_sansad_date_filter(intro_date_to)

        payload = self._get_json(SANSAD_BILLS_URL, params=params)
        metadata = payload.get("_metadata") or {}
        raw_records = payload.get("records") or []
        normalized = deduplicate_sansad_records([normalize_sansad_record(rec) for rec in raw_records])
        return {
            "metadata": metadata,
            "records": normalized,
        }


def deduplicate_sansad_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge duplicate rows that Sansad API sometimes returns for the same bill."""
    merged_by_key: dict[tuple, dict[str, Any]] = {}
    order: list[tuple] = []

    for rec in records:
        key = (
            (rec.get("bill_number") or "").strip().lower(),
            rec.get("bill_year"),
            (rec.get("house") or "").strip().lower(),
            (rec.get("title") or "").strip().lower(),
        )
        if key not in merged_by_key:
            merged_by_key[key] = rec
            order.append(key)
            continue

        existing = merged_by_key[key]
        # Prefer richer metadata and merge unique document stages.
        for field in (
            "ministry", "status", "bill_type", "bill_category", "introduced_by",
            "introduction_date", "passed_ls_date", "passed_rs_date",
            "assented_date", "act_number", "committee_report_url", "synopsis_url",
        ):
            if not existing.get(field) and rec.get(field):
                existing[field] = rec[field]

        seen_stage_urls = {s["pdf_url"] for s in existing.get("document_stages", [])}
        for stage in rec.get("document_stages", []):
            if stage["pdf_url"] not in seen_stage_urls:
                existing.setdefault("document_stages", []).append(stage)
                seen_stage_urls.add(stage["pdf_url"])

        stages = existing.get("document_stages", [])
        english_stages = [s for s in stages if s.get("is_english")]
        statutory_stages = [s for s in english_stages if s.get("stage") != "corrigenda"]
        latest = (
            statutory_stages[-1]
            if statutory_stages
            else (english_stages[-1] if english_stages else (stages[-1] if stages else None))
        )
        if latest:
            existing["latest_stage"] = latest["stage"]
            existing["primary_pdf_url"] = latest["pdf_url"]
            existing["official_source_url"] = latest["pdf_url"]

    return [merged_by_key[k] for k in order]
