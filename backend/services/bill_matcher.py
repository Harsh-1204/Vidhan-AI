"""Multi-signal parliamentary bill matching and ambiguity detection.

Safeguards:
    - NEVER merges bills using title similarity alone.
    - Uses official (bill_number, bill_year, house), introduction_date,
      unique source URL, and normalized title together.
    - Flags ambiguous/conflicting candidates for manual review via
      BillMatchReview instead of guessing or merging unrelated bills.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any

GENERIC_PORTAL_URLS = {
    "https://sansad.in/ls/legislation/bills",
    "https://sansad.in/rs/legislation/bills",
    "https://prsindia.org/billtrack",
}


_ORDINAL_ONES = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "eleventh": 11, "twelfth": 12, "thirteenth": 13, "fourteenth": 14,
    "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
    "nineteenth": 19,
}
_ORDINAL_TENS = {
    "twentieth": 20, "thirtieth": 30, "fortieth": 40, "fiftieth": 50,
    "sixtieth": 60, "seventieth": 70, "eightieth": 80, "ninetieth": 90,
}
_CARDINAL_ONES = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}
_CARDINAL_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_ORDINAL_WORDS = set(_ORDINAL_ONES) | set(_ORDINAL_TENS) | {"hundredth"}
_NUMBER_WORDS = set(_CARDINAL_ONES) | set(_CARDINAL_TENS) | {"hundred", "and"}


def _ordinal_suffix(n: int) -> str:
    if 10 <= (n % 100) <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _parse_written_ordinal(phrase: str) -> int | None:
    """Parse an English ordinal phrase (e.g. 'one hundred and thirtieth') to an int."""
    tokens = [t for t in re.split(r"[\s-]+", phrase.lower().strip()) if t and t != "and"]
    if not tokens:
        return None
    total = 0
    current = 0
    saw_ordinal = False
    for i, tok in enumerate(tokens):
        is_last = i == len(tokens) - 1
        if tok in _CARDINAL_ONES:
            current += _CARDINAL_ONES[tok]
        elif tok in _CARDINAL_TENS:
            current += _CARDINAL_TENS[tok]
        elif tok == "hundred":
            current = (current or 1) * 100
        elif tok == "hundredth" and is_last:
            current = (current or 1) * 100
            saw_ordinal = True
        elif tok in _ORDINAL_ONES and is_last:
            current += _ORDINAL_ONES[tok]
            saw_ordinal = True
        elif tok in _ORDINAL_TENS and is_last:
            current += _ORDINAL_TENS[tok]
            saw_ordinal = True
        else:
            return None
    total += current
    if saw_ordinal and total > 0:
        return total
    return None


# Match compound written ordinal phrases ending in an ordinal word.
_WRITTEN_ORDINAL_RE = re.compile(
    r"\b((?:(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|and)"
    r"[\s-]+){0,6}(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|"
    r"tenth|eleventh|twelfth|thirteenth|fourteenth|fifteenth|sixteenth|seventeenth|"
    r"eighteenth|nineteenth|twentieth|thirtieth|fortieth|fiftieth|sixtieth|"
    r"seventieth|eightieth|ninetieth|hundredth))\b",
    re.IGNORECASE,
)


def normalize_written_ordinals(text: str) -> str:
    """Convert English written ordinals to numeric ordinals (e.g. 'one hundred and thirtieth' -> '130th')."""
    if not text:
        return ""

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(1)
        leading_and = ""
        cleaned = raw
        if re.match(r"^and[\s-]+", cleaned, re.IGNORECASE):
            leading_and = "and "
            cleaned = re.sub(r"^and[\s-]+", "", cleaned, count=1, flags=re.IGNORECASE)
        val = _parse_written_ordinal(cleaned)
        if val is None:
            return raw
        return f"{leading_and}{_ordinal_suffix(val)}"

    return _WRITTEN_ORDINAL_RE.sub(_repl, text)


def normalize_title_for_matching(title: str | None) -> str:
    """Produce a canonical title key keeping distinguishing clause words intact."""
    if not title:
        return ""
    text = unicodedata.normalize("NFKC", title)
    text = (
        text.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    # Strip editorial subtitles in square brackets (e.g. PRS "[Removal of Ministers upon Detention]").
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = text.lower().strip()
    text = text.replace("&", " and ")
    # Remove leading 'the ' only; preserve amendment/ordinal/sub-clause qualifiers.
    text = re.sub(r"^the\s+", "", text)
    # Normalize written English ordinals (e.g. 'one hundred and thirtieth' -> '130th', 'second' -> '2nd').
    text = normalize_written_ordinals(text)
    # Normalize punctuation spacing without dropping parenthetical distinctions.
    text = re.sub(r"[,\.;:]+", " ", text)
    text = re.sub(r"\(\s*", "(", text)
    text = re.sub(r"\s*\)", ")", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def strip_year_suffix(normalized_title: str) -> tuple[str, int | None]:
    """Extract trailing 4-digit year (e.g. 2026) and return base normalized title."""
    m = re.search(r"(?:^|\s)((?:19|20)\d{2})\s*$", normalized_title)
    if not m:
        return normalized_title, None
    year = int(m.group(1))
    base = normalized_title[: m.start()].strip()
    return base, year


def title_similarity(a: str, b: str) -> float:
    """Secondary similarity helper used ONLY to detect ambiguity/conflicts."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def make_canonical_bill_slug(record: dict[str, Any], existing_slugs: set[str] | None = None) -> str:
    """Generate a deterministic, collision-safe slug for new bills."""
    title = normalize_title_for_matching(record.get("title") or "")
    slug_base = re.sub(r"[^a-z0-9]+", "-", title).strip("-") or "parliamentary-bill"
    slug_base = slug_base[:150].strip("-")

    candidate = slug_base
    if existing_slugs and candidate in existing_slugs:
        house_tag = (record.get("house") or "parl").lower().replace(" ", "-")
        num_tag = re.sub(r"[^a-z0-9]+", "", str(record.get("bill_number") or "").lower())
        year_tag = str(record.get("bill_year") or "")
        suffix_parts = [p for p in (house_tag, num_tag, year_tag) if p]
        if suffix_parts:
            candidate = f"{slug_base[:120]}-{'-'.join(suffix_parts)}"
        idx = 2
        while candidate in existing_slugs:
            candidate = f"{slug_base[:120]}-{idx}"
            idx += 1
    return candidate


def _extract_local_year(bill: Any) -> int | None:
    if getattr(bill, "bill_year", None):
        return int(bill.bill_year)
    intro_dt = getattr(bill, "introduction_date", None)
    if isinstance(intro_dt, datetime):
        return intro_dt.year
    _, title_year = strip_year_suffix(normalize_title_for_matching(getattr(bill, "title", "")))
    return title_year


def _dates_compatible(dt_a: datetime | None, dt_b: datetime | None, max_days: int = 30) -> bool:
    if not dt_a or not dt_b:
        return True
    return abs((dt_a.date() - dt_b.date()).days) <= max_days


def match_external_bill(external: dict[str, Any], existing_bills: list[Any]) -> dict[str, Any]:
    """Match an external parliamentary bill record against existing SQLite Bill objects.

    Returns dict:
        {
            "status": "matched" | "ambiguous" | "new_bill",
            "bill": Bill | None,
            "match_method": str,
            "reason": str,
        }
    """
    ext_title_norm = normalize_title_for_matching(external.get("title"))
    ext_base_title, ext_title_year = strip_year_suffix(ext_title_norm)
    ext_year = external.get("bill_year") or (
        external["introduction_date"].year if external.get("introduction_date") else ext_title_year
    )
    ext_num = (str(external.get("bill_number") or "").strip().lower()) or None
    ext_house = (str(external.get("house") or "").strip().lower()) or None
    ext_url = (str(external.get("official_source_url") or external.get("url") or "").strip()) or None
    ext_intro_dt = external.get("introduction_date")

    # 1. Exact official identity match (bill_number + bill_year + house)
    if ext_num and ext_year and ext_house:
        official_hits = [
            b for b in existing_bills
            if (str(getattr(b, "bill_number", "") or "").strip().lower() == ext_num)
            and (getattr(b, "bill_year", None) == ext_year)
            and (str(getattr(b, "house", "") or "").strip().lower() == ext_house)
        ]
        if len(official_hits) == 1:
            cand = official_hits[0]
            cand_norm = normalize_title_for_matching(cand.title)
            sim = title_similarity(cand_norm, ext_title_norm)
            if cand_norm == ext_title_norm or sim >= 0.72:
                return {
                    "status": "matched",
                    "bill": cand,
                    "match_method": "official_number_year_house",
                    "reason": f"Exact (bill_number={ext_num}, bill_year={ext_year}, house={ext_house})",
                }
            return {
                "status": "ambiguous",
                "bill": cand,
                "match_method": "official_key_title_conflict",
                "reason": (
                    f"Same (bill_number={ext_num}, bill_year={ext_year}, house={ext_house}) "
                    f"but titles diverge (sim={sim:.2f}): local={cand.title!r} vs ext={external.get('title')!r}"
                ),
            }
        if len(official_hits) > 1:
            return {
                "status": "ambiguous",
                "bill": official_hits[0],
                "match_method": "multiple_official_key_hits",
                "reason": f"Multiple local bills match ({ext_num}, {ext_year}, {ext_house})",
            }

    # 2. Unique non-portal URL match (e.g. PRS URL or unique Sansad PDF URL)
    if ext_url and ext_url.rstrip("/") not in GENERIC_PORTAL_URLS:
        url_hits = [
            b for b in existing_bills
            if (getattr(b, "url", None) and b.url.strip() == ext_url)
            or (getattr(b, "official_source_url", None) and b.official_source_url.strip() == ext_url)
        ]
        if len(url_hits) == 1:
            cand = url_hits[0]
            cand_year = _extract_local_year(cand)
            if ext_year and cand_year and ext_year != cand_year:
                return {
                    "status": "ambiguous",
                    "bill": cand,
                    "match_method": "url_year_conflict",
                    "reason": f"URL matched {cand.bill_id} but year differed ({cand_year} vs {ext_year})",
                }
            return {
                "status": "matched",
                "bill": cand,
                "match_method": "unique_source_url",
                "reason": f"Exact unique source URL match ({ext_url})",
            }

    # 3. Multi-signal legacy match: exact normalized title + corroborating year & compatible house/date
    exact_title_candidates = []
    for b in existing_bills:
        cand_norm = normalize_title_for_matching(b.title)
        if cand_norm != ext_title_norm:
            continue
        cand_year = _extract_local_year(b)
        cand_house = (str(getattr(b, "house", "") or "").strip().lower()) or None
        # House must not contradict if both are populated.
        if cand_house and ext_house and cand_house != ext_house:
            return {
                "status": "ambiguous",
                "bill": b,
                "match_method": "title_house_conflict",
                "reason": f"Normalized title matches {b.bill_id} but house differs ({cand_house} vs {ext_house})",
            }
        # Year must agree if both exist.
        if cand_year and ext_year and cand_year != ext_year:
            return {
                "status": "ambiguous",
                "bill": b,
                "match_method": "title_year_conflict",
                "reason": f"Normalized title matches {b.bill_id} but year differs ({cand_year} vs {ext_year})",
            }
        # Introduction dates must not contradict by > 30 days when both exist.
        if not _dates_compatible(getattr(b, "introduction_date", None), ext_intro_dt, max_days=30):
            return {
                "status": "ambiguous",
                "bill": b,
                "match_method": "title_date_conflict",
                "reason": (
                    f"Normalized title matches {b.bill_id} but introduction_date differs "
                    f"({b.introduction_date} vs {ext_intro_dt})"
                ),
            }
        # Require at least year corroboration for title matches so we never merge by title alone.
        if cand_year and ext_year and cand_year == ext_year:
            exact_title_candidates.append(b)

    if len(exact_title_candidates) == 1:
        cand = exact_title_candidates[0]
        return {
            "status": "matched",
            "bill": cand,
            "match_method": "exact_title_and_year_corroborated",
            "reason": f"Exact normalized title + year={ext_year} + compatible date/house",
        }
    if len(exact_title_candidates) > 1:
        return {
            "status": "ambiguous",
            "bill": exact_title_candidates[0],
            "match_method": "multiple_exact_title_candidates",
            "reason": f"Multiple local bills matched exact normalized title + year={ext_year}",
        }

    # 4. Near-title ambiguity guard (never auto-merge on similarity!)
    for b in existing_bills:
        # If both bills carry distinct official parliamentary identities
        # (e.g. Bill No. 107 vs 158, Appropriation No. 2 vs 3 vs 4), they are
        # provably different bills rather than near-duplicate titles.
        cand_num = (str(getattr(b, "bill_number", "") or "").strip().lower()) or None
        cand_house = (str(getattr(b, "house", "") or "").strip().lower()) or None
        cand_off_year = getattr(b, "bill_year", None)
        if ext_num and ext_year and ext_house and cand_num and cand_off_year and cand_house:
            if (cand_num, cand_off_year, cand_house) != (ext_num, ext_year, ext_house):
                continue

        cand_norm = normalize_title_for_matching(b.title)
        cand_base, cand_title_year = strip_year_suffix(cand_norm)
        cand_year = _extract_local_year(b) or cand_title_year
        if not ext_base_title or not cand_base:
            continue
        sim = title_similarity(cand_base, ext_base_title)
        if sim >= 0.86 and (not ext_year or not cand_year or ext_year == cand_year):
            return {
                "status": "ambiguous",
                "bill": b,
                "match_method": "near_title_ambiguous",
                "reason": (
                    f"High base-title similarity ({sim:.2f}) in year={ext_year}: "
                    f"local={b.title!r} vs ext={external.get('title')!r}; flagged rather than auto-merged"
                ),
            }

    return {
        "status": "new_bill",
        "bill": None,
        "match_method": "no_match",
        "reason": "No conflicting or matching local bill found",
    }
