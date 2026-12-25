"""
VidhanAI amendment-diff service.

Phase 3 / Step 3 - "Delta-aware legislative summarization" (the proposal's
stated new research contribution).

What this does:
    Given two bill texts (v1, v2), it returns a structured diff:
        - added sections: present in v2, absent in v1
        - removed sections: present in v1, absent in v2
        - modified sections: same heading in both, materially different content
        - changed facts: penalty/dates/amounts that moved (regex-based)

The structural diff is pure-Python (no LLM cost, deterministic, reproducible).
The *narrative* around the diff is delegated to the existing LLM Service
(via ai_service.generate_change_narrative).
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any


# ---------------------------------------------------------------------------
# Document classification & legislative preprocessing
# ---------------------------------------------------------------------------

APPENDIX_HEADER_PATTERNS = [
    ("STATEMENT OF OBJECTS AND REASONS", re.compile(r"^\s*STATEMENT\s+OF\s+OBJECTS\s+AND\s+REASONS\b", re.IGNORECASE)),
    ("NOTES ON CLAUSES", re.compile(r"^\s*NOTES\s+ON\s+CLAUSES\b", re.IGNORECASE)),
    ("FINANCIAL MEMORANDUM", re.compile(r"^\s*FINANCIAL\s+MEMORANDUM\b", re.IGNORECASE)),
    ("MEMORANDUM REGARDING DELEGATED LEGISLATION", re.compile(r"^\s*MEMORANDUM\s+REGARDING\s+DELEGATED\s+LEGISLATION\b", re.IGNORECASE)),
    ("ANNEXURE", re.compile(r"^\s*ANNEXURE\b", re.IGNORECASE)),
]

_QUANTITATIVE_PREV_TOKENS = {
    "rs", "rs.", "inr", "rupees", "section", "sections", "clause", "clauses",
    "sub-section", "article", "chapter", "schedule", "item", "paragraph",
    "of", "by", "than", "to", "within", "for", "up", "exceed", "below",
    "above", "under", "least", "day", "days", "month", "months", "year", "years",
    "per", "cent", "percent",
}


def classify_legislative_document(text: str | None, document_stage: str | None = None) -> str:
    """Classify text into 'corrigenda_errata', 'prs_summary', or 'statutory_bill'."""
    stage = (document_stage or "").strip().lower()
    raw = (text or "").strip()
    if stage == "corrigenda":
        return "corrigenda_errata"
    if len(raw) < 2200 and re.search(r"\b(?:CORRIGEND[AU]|ERRATA|In\s+page\s+\d+,?\s+line\s+\d+)\b", raw, re.IGNORECASE):
        return "corrigenda_errata"
    if stage == "baseline" or ("prs legislative research" in raw.lower() and "be it enacted by parliament" not in raw.lower()):
        return "prs_summary"
    if re.search(r"BE\s+it\s+enacted\s+by\s+Parliament", raw, re.IGNORECASE):
        return "statutory_bill"
    # Heuristic fallback for synthetic test texts or partial extracts containing Section/Clause headers.
    if re.search(r"^\s*(?:Section\s+\d+|CHAPTER\s+[IVXLC]+|\d+\.\s+[A-Z])", raw, re.MULTILINE):
        return "statutory_bill"
    return "prs_summary"


def _strip_margin_line_numbers(line: str) -> str:
    """Remove PDF margin line numbers (multiples of 5 up to 45) without touching legal values."""
    s = line.strip()
    if not s or re.fullmatch(r"\d{1,3}", s):
        return ""
    # Strip margin Act citation tags at start of line, e.g. '12 of 2017. '
    s = re.sub(r"^\d{1,3}\s+of\s+\d{4}\.\s*", "", s)
    # Strip leading margin line number (5, 10, ..., 45) when followed by clause text
    s = re.sub(r"^(?:5|10|15|20|25|30|35|40|45)\s+(?=[(“\"'\(\[]?[A-Za-z0-9])", "", s)
    # Strip leading left-margin side-note prefix glued before clause number ('Amendment 4. In section...')
    s = re.sub(
        r"^(?:Amendment|Substitution|Insertion|Omission|Modification|Validation|Special)\s+(?=\d{1,3}\.\s)",
        "",
        s,
    )
    # Strip trailing margin line number (5, 10, ..., 45) unless preceded by legal quantity/reference cue
    m = re.match(r"^(.*\S)\s+(5|10|15|20|25|30|35|40|45)$", s)
    if m:
        body_part = m.group(1)
        prev_word = re.findall(r"[A-Za-z0-9.-]+", body_part.lower())
        last_tok = prev_word[-1] if prev_word else ""
        if last_tok not in _QUANTITATIVE_PREV_TOKENS:
            s = body_part
    # Rejoin missing space after clause / sub-clause markers (e.g. '6.In' -> '6. In', '(b)sub-clause' -> '(b) sub-clause')
    s = re.sub(r"^(\d{1,3}\.)([A-Za-z(“\"'])", r"\1 \2", s)
    s = re.sub(r"^(\([a-zA-Z0-9]+\))([A-Za-z“\"'])", r"\1 \2", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def normalize_currency_text(text: str | None) -> str:
    """Fix PDF currency kerning ('R s . 50 , 00,000' -> 'Rs. 50,00,000') without merging columns."""
    if not text:
        return ""
    out = re.sub(r"(?<![A-Za-z])R\s+s\s*\.", "Rs.", text)
    out = re.sub(r"((?<![A-Za-z])(?:Rs\.?|INR)|₹)\s*\n\s*(\d)", r"\1 \2", out, flags=re.IGNORECASE)
    # Collapse spaces ONLY around commas within a formatted currency number (never swallow adjacent column digits)
    def _compact_num(m: re.Match[str]) -> str:
        prefix = "Rs." if m.group(1).lower().startswith(("rs", "inr")) or m.group(1) == "₹" else m.group(1)
        num = re.sub(r"\s*,\s*", ",", m.group(2).strip())
        return f"{prefix} {num}"
    out = re.sub(
        r"((?<![A-Za-z])(?:Rs\.?|INR)|₹)\s*((?:\d+\s*,\s*)+\d+|\d+(?:\.\d+)?)",
        _compact_num,
        out,
        flags=re.IGNORECASE,
    )
    return out


def _normalize_fact_string(raw_match: str) -> str:
    """Canonicalize extracted financial/date facts (₹ / INR / Rs. and commas unified)."""
    s = normalize_currency_text(raw_match)
    s = re.sub(r"\s+", " ", s).strip(" ,.;:")
    # Strip Indian/Western thousands commas inside currency numbers so Rs. 50,00,000 == ₹ 5000000
    s = re.sub(r"(?<=\d),(?=\d)", "", s)
    return s


def prepare_legislative_text_for_comparison(
    text: str | None,
    document_stage: str | None = None,
) -> dict[str, Any]:
    """Normalize PDF/extract quirks and strip non-operative front/back matter."""
    raw = unicodedata.normalize("NFKC", text or "")
    raw = (
        raw.replace("\u00ad", "")
        .replace("\u200b", "")
        .replace("\u00a0", " ")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    raw = normalize_currency_text(raw)

    doc_kind = classify_legislative_document(raw, document_stage=document_stage)
    lines = raw.splitlines()
    stripped_front = False
    stripped_appendices: list[str] = []

    if doc_kind == "statutory_bill":
        # Trim cover page / preamble up to 'BE it enacted by Parliament...'
        start_idx = 0
        for i, ln in enumerate(lines):
            if re.search(r"BE\s+it\s+enacted\s+by\s+Parliament", ln, re.IGNORECASE):
                start_idx = i + 1
                stripped_front = True
                break

        # Trim trailing non-operative memoranda, Statement of Objects & Reasons, Annexures, and chamber signature block.
        end_idx = len(lines)
        for i in range(start_idx, len(lines)):
            ln_s = lines[i].strip()
            matched_app = next((name for name, pat in APPENDIX_HEADER_PATTERNS if pat.match(ln_s)), None)
            if matched_app:
                for name, pat in APPENDIX_HEADER_PATTERNS:
                    for j in range(i, len(lines)):
                        if pat.match(lines[j].strip()) and name not in stripped_appendices:
                            stripped_appendices.append(name)
                end_idx = i
                break
            if ln_s in ("LOK SABHA", "RAJYA SABHA"):
                tail_preview = " ".join(x.strip() for x in lines[i : i + 10])
                if "BILL" in tail_preview and (
                    "minister" in tail_preview.lower()
                    or "as passed" in tail_preview.lower()
                    or "as introduced" in tail_preview.lower()
                ):
                    stripped_appendices.append("CHAMBER_CLOSING_BLOCK")
                    end_idx = i
                    break

        lines = lines[start_idx:end_idx]

    cleaned_lines: list[str] = []
    for ln in lines:
        cleaned = _strip_margin_line_numbers(ln)
        if cleaned:
            cleaned_lines.append(cleaned)

    return {
        "doc_kind": doc_kind,
        "text": "\n".join(cleaned_lines),
        "stripped_front": stripped_front,
        "stripped_appendices": stripped_appendices,
        "char_count": len("\n".join(cleaned_lines)),
    }


def _canonical_token_stream(text: str) -> str:
    """Normalize punctuation/currency/commas/case/whitespace jitter to test substantive equality."""
    t = unicodedata.normalize("NFKC", text or "")
    t = normalize_currency_text(t).lower()
    # Normalize Indian/English numeric comma grouping ('50,00,000' -> '5000000') and currency words
    t = re.sub(r"(?<=\d),(?=\d)", "", t)
    t = t.replace("₹", " rs ").replace("inr", " rs ")
    t = re.sub(r"\brs\.?\s*", "rs ", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ---------------------------------------------------------------------------
# Section & Clause parsing
# ---------------------------------------------------------------------------

_SCHEDULE_HEADING_RE = re.compile(
    r"^\s*(?:THE\s+)?(?:FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH)\s+SCHEDULE\s*(?:$|\(|\[|-|:)"
    r"|^\s*SCHEDULE\s+[IVXLC0-9]+\b"
)

_TABLE_START_RE = re.compile(r"^\s*(?:TABLE|Sl\.\s*No\.|S\.\s*No\.)\b", re.IGNORECASE)

_TABLE_EXIT_RE = re.compile(
    r"^\s*(?:\([a-z0-9]+\)\s+|Provided\s+(?:that|further)|Explanation\.?|"
    r"CHAPTER\s+[IVXLC]+|PART\s+[IVXLC0-9-]+|"
    r"\d{1,3}\.\s*(?:\(\d+\)|In\s+(?:the\s+|section|Chapter|Schedule)|For\s+section|After\s+section|Notwithstanding))"
)

_TABULAR_ROW_RE = re.compile(
    r"(?:(?:Rs\.?|₹|INR)\s*[\d,]+(?:\s*(?:crore|lakh))?\.?$|\b(?:per\s*cent|percent|%|Nil)\.?$|\s-\s*$)",
    re.IGNORECASE,
)

_TABULAR_CLAUSE_PREFIX_RE = re.compile(
    r"^\s*\d{1,3}\.\s+(?:Table\s+\d+|Sl\.\s*No\.|Every\s+(?:individual|domestic|company|firm|co-operative)|"
    r"Association\s+of|Any\s+other\s+assessee|Assessee\s+whose|Persons?\s+specified\s+against|"
    r"Short-term|Long-term|Total\s+income|Tantalum|\d{2,3}[A-Z]{2,}\b)"
)

SECTION_HEADER_PATTERNS = [
    # Case-sensitive 'Section' prevents wrapped inline 'section 15...' from falsely splitting a clause
    re.compile(r"^\s*Section\s+\d+[A-Z]?\.?"),
    re.compile(r"^\s*CHAPTER\s+[IVXLC]+"),
    _SCHEDULE_HEADING_RE,
    re.compile(r"^\s*Article\s+\d+[A-Z]?\.?"),
    # Top-level Parliamentary Bill clauses: '1. (1) ...', '2. In section ...', '36. Notwithstanding ...'
    re.compile(
        r"^\s*\d{1,3}\.\s*(?:\(\d+\)|In\s+(?:the\s+|section|Chapter|Schedule)|"
        r"For\s+(?:section|the)|After\s+(?:section|sub-section)|"
        r"Substitution\s+of|Amendment\s+of|Insertion\s+of|Omission\s+of|"
        r"Notwithstanding|Every|Where|Subject\s+to|[A-Z])"
    ),
]


def _extract_clause_key(header_line: str, schedule_ctx: str | None = None) -> tuple[str | None, str]:
    """Return canonical alignment key (e.g. 'clause:6') and clean display label."""
    ln = _strip_margin_line_numbers(header_line)
    # Remove trailing marginal side-note prefixes at the end of wrapped clause header lines
    clean_display = re.sub(
        r"\s+(?:Amendment\s+of|Substitution\s+of|Insertion\s+of|Omission\s+of|Short\s+title\s+and|Special|provision\s+in|commencement\.?)\s*$",
        "",
        ln,
        flags=re.IGNORECASE,
    ).strip()

    m_sec = re.match(r"^(?:Section|Article)\s+(\d+[A-Z]?)\b", ln)
    if m_sec:
        key = f"section:{m_sec.group(1).lower()}"
        return (f"{schedule_ctx}:{key}" if schedule_ctx else key), clean_display[:120]

    m_chap = re.match(r"^CHAPTER\s+([IVXLC]+)\b", ln)
    if m_chap:
        key = f"chapter:{m_chap.group(1).upper()}"
        return (f"{schedule_ctx}:{key}" if schedule_ctx else key), clean_display[:120]

    if _SCHEDULE_HEADING_RE.match(ln):
        sched_id = re.sub(r"[^A-Z0-9]+", "_", ln.upper()).strip("_")[:40]
        return f"schedule:{sched_id}", clean_display[:120]

    m_clause = re.match(r"^(\d{1,3})\.\s*", ln)
    if m_clause:
        num = m_clause.group(1)
        if schedule_ctx:
            # Schedule-numbered items never collide with top-level Bill Clauses 1..N
            return f"{schedule_ctx}:item:{num}", f"{schedule_ctx.upper()} Item {num}: {clean_display[:80]}"
        m_target = re.search(r"\bsection\s+(\d+[A-Z]?)\b", ln, re.IGNORECASE)
        if m_target:
            return f"clause:{num}:sec{m_target.group(1).lower()}", f"Clause {num} (section {m_target.group(1)})"
        return f"clause:{num}", f"Clause {num}: {clean_display[:90]}"

    return None, (clean_display or ln)[:120]


def _is_section_header(line: str, *, in_table: bool = False) -> bool:
    line = _strip_margin_line_numbers(line)
    if not line:
        return False
    # Ignore bare Act citations or short numbered marginal notes
    if re.match(r"^\d+\.\s+$", line):
        return False
    # Suppress table row numbers inside TABLE / Sl. No. blocks unless a major structural boundary starts
    if _TABULAR_CLAUSE_PREFIX_RE.match(line):
        return False
    if re.match(r"^\d{1,3}\.\s", line) and _TABULAR_ROW_RE.search(line):
        return False
    if in_table and re.match(r"^\d{1,3}\.\s", line) and not re.match(
        r"^\d{1,3}\.\s*(?:\(\d+\)|In\s+(?:the\s+|section|Chapter|Schedule)|For\s+section|After\s+section|Notwithstanding)",
        line,
    ):
        return False
    return any(p.match(line) for p in SECTION_HEADER_PATTERNS)


def split_into_sections(text: str) -> list[dict[str, str]]:
    """Split bill text into aligned clause/section dicts, guarding Schedule tables."""
    if not text:
        return []

    lines = text.splitlines()
    sections: list[dict[str, str]] = []
    current_title = ""
    current_key: str | None = None
    current_lines: list[str] = []
    in_table = False
    schedule_ctx: str | None = None

    def _flush():
        if current_lines or current_title:
            content = "\n".join(current_lines).strip()
            if not content and not current_title:
                return
            sections.append({
                "title": (current_title.strip() or "(preamble)"),
                "content": content,
                "clause_key": current_key or "",
            })

    for line in lines:
        stripped = _strip_margin_line_numbers(line)
        if _SCHEDULE_HEADING_RE.match(stripped):
            schedule_ctx = re.sub(r"[^a-z0-9]+", "", stripped.lower())[:24] or "sched"
            in_table = False
        elif _TABLE_START_RE.match(stripped):
            in_table = True
        elif in_table and _TABLE_EXIT_RE.match(stripped):
            in_table = False

        if _is_section_header(line, in_table=in_table):
            _flush()
            sched_for_key = None if _SCHEDULE_HEADING_RE.match(stripped) else schedule_ctx
            key, display_title = _extract_clause_key(line, schedule_ctx=sched_for_key)
            current_key = key
            current_title = display_title or line.strip()
            current_lines = [line.strip()]
        else:
            current_lines.append(line)
    _flush()

    if not sections:
        sections = [{"title": "(full text)", "content": text.strip(), "clause_key": ""}]
    elif len(sections) == 1 and not sections[0]["title"]:
        sections[0]["title"] = "(full text)"

    return sections


# ---------------------------------------------------------------------------
# Section similarity (for "modified" detection)
# ---------------------------------------------------------------------------

def _shingles(text: str, k: int = 5) -> set[str]:
    """Return k-word shingles of ``text`` for Jaccard similarity."""
    words = re.findall(r"\w+", text.lower())
    if len(words) < k:
        return {" ".join(words)}
    return {" ".join(words[i:i + k]) for i in range(len(words) - k + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 1.0


MODIFIED_THRESHOLD = 0.6


# ---------------------------------------------------------------------------
# Context-aware fact extraction (thresholds, monetary limits, effective dates)
# ---------------------------------------------------------------------------

# Statutory currency digits + Indian statutory word-based rupee figures
FINANCIAL_PATTERNS = [
    re.compile(r"(?:(?<![A-Za-z])(?:Rs\.?|INR)|₹)\s*\d[\d,]*(?:\.\d+)?\s*(?:crore|lakh|thousand|hundred|million)?", re.IGNORECASE),
    re.compile(
        r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|twenty-five|thirty|fifty|hundred)\s+"
        r"(?:hundred\s+)?(?:crore|lakh|thousand)\s+rupees\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:per\s*cent|percent|%)\b", re.IGNORECASE),
    re.compile(r"\b(?:five|six|ten|twelve|eighteen|twenty|twenty-eight)\s+per\s+cent\.?", re.IGNORECASE),
]

# Contextual deadlines & effective dates only (NEVER match bare citation years like 1973, 1974, 2017, 2024)
DATE_DEADLINE_PATTERNS = [
    re.compile(
        r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:January|February|March|April|May|June|"
        r"July|August|September|October|November|December),?\s+\d{4}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:on\s+or\s+before|not\s+later\s+than|come\s+into\s+force\s+on|with\s+effect\s+from)\s+[^.;\n]{4,60}",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwithin\s+(?:a\s+period\s+of\s+)?(?:\d+|fifteen|thirty|sixty|ninety)\s+(?:days|months|years)\b",
        re.IGNORECASE,
    ),
]

FACT_PATTERNS = FINANCIAL_PATTERNS + DATE_DEADLINE_PATTERNS + [
    re.compile(
        r"\bimprisonment\s+(?:for\s+a\s+term\s+)?(?:of\s+)?(?:up\s+to\s+|not\s+less\s+than\s+|which\s+may\s+extend\s+to\s+)?"
        r"(?:\d+|one|two|three|five|six|seven|ten)\s+(?:years?|months?)",
        re.IGNORECASE,
    ),
]

ELIGIBILITY_KEYWORDS = re.compile(
    r"\b(?:eligib(?:le|ility)|qualif(?:ied|ication)|disqualif(?:ied|ication)|"
    r"criteria|entitled\s+to|subject\s+to\s+the\s+condition)\b",
    re.IGNORECASE,
)
DEFINITION_KEYWORDS = re.compile(
    r"(?:\bshall\s+mean\b|\bmeans\b|\bincludes\b|\bunless\s+the\s+context\s+otherwise\s+requires\b|\"[^\"]{2,60}\"\s+means)",
    re.IGNORECASE,
)
APPLICABILITY_KEYWORDS = re.compile(
    r"\b(?:shall\s+apply|applies\s+to|applicable\s+to|extends\s+to|exempt(?:ed|ion)|nothing\s+in\s+this\s+act)\b",
    re.IGNORECASE,
)
PENALTY_KEYWORDS = re.compile(
    r"\b(?:imprisonment|punishable\s+with|penalty|fine\s+which\s+may\s+extend)\b",
    re.IGNORECASE,
)


def extract_facts(text: str) -> set[str]:
    """Return the set of normalized penalty/date/amount claims present in ``text``."""
    facts: set[str] = set()
    flat = re.sub(r"\s+", " ", text or "").strip()
    for pat in FACT_PATTERNS:
        for m in pat.findall(flat):
            cleaned = _normalize_fact_string(m)
            if cleaned:
                facts.add(cleaned)
    return facts


def _extract_matching_sentences(text: str, pattern: re.Pattern[str]) -> list[str]:
    if not text:
        return []
    sentences = re.split(r"(?<=[.;\n])\s+", text)
    hits: list[str] = []
    for sent in sentences:
        clean = re.sub(r"\s+", " ", sent).strip()
        if len(clean) >= 12 and pattern.search(clean):
            hits.append(clean[:320])
    return hits


def extract_categorized_facts(text: str) -> dict[str, list[str]]:
    """Extract legislative provisions grouped by financial, deadline, eligibility, definition, and applicability."""
    if not text:
        return {
            "financial_amounts": [],
            "dates_deadlines": [],
            "eligibility_conditions": [],
            "definitions": [],
            "applicability": [],
            "penalties": [],
        }

    flat = re.sub(r"\s+", " ", text).strip()
    fin = sorted({_normalize_fact_string(m) for p in FINANCIAL_PATTERNS for m in p.findall(flat) if _normalize_fact_string(m)})
    dates = sorted({_normalize_fact_string(m) for p in DATE_DEADLINE_PATTERNS for m in p.findall(flat) if _normalize_fact_string(m)})
    elig = sorted(set(_extract_matching_sentences(text, ELIGIBILITY_KEYWORDS)))
    defs = sorted(set(_extract_matching_sentences(text, DEFINITION_KEYWORDS)))
    appl = sorted(set(_extract_matching_sentences(text, APPLICABILITY_KEYWORDS)))
    pens = sorted(set(_extract_matching_sentences(text, PENALTY_KEYWORDS)))
    return {
        "financial_amounts": fin,
        "dates_deadlines": dates,
        "eligibility_conditions": elig,
        "definitions": defs,
        "applicability": appl,
        "penalties": pens,
    }


# ---------------------------------------------------------------------------
# Main diff entry point
# ---------------------------------------------------------------------------

def _align_sections(
    s1: list[dict[str, str]],
    s2: list[dict[str, str]],
) -> tuple[list[tuple[dict[str, str], dict[str, str]]], list[dict[str, str]], list[dict[str, str]], float]:
    """Align clauses by canonical clause_key first, then fallback title/sequence matching."""
    used_v1: set[int] = set()
    used_v2: set[int] = set()
    pairs: list[tuple[dict[str, str], dict[str, str]]] = []

    # 1. Exact canonical clause_key pass (e.g. 'clause:6:sec18', 'schedule:II')
    v1_by_key: dict[str, list[int]] = {}
    for idx, sec in enumerate(s1):
        ck = (sec.get("clause_key") or "").strip()
        if ck:
            v1_by_key.setdefault(ck, []).append(idx)

    for j, sec2 in enumerate(s2):
        ck = (sec2.get("clause_key") or "").strip()
        if ck and ck in v1_by_key:
            for idx in v1_by_key[ck]:
                if idx not in used_v1:
                    used_v1.add(idx)
                    used_v2.add(j)
                    pairs.append((s1[idx], sec2))
                    break

    # 2. Target-section key fallback ('...:sec245ma') aligns clauses renumbered after insertions
    def _target_sec(ck: str) -> str | None:
        m = re.search(r":(sec\d+[a-z]?)$", ck or "")
        return m.group(1) if m else None

    v1_by_tsec: dict[str, list[int]] = {}
    for idx, sec in enumerate(s1):
        if idx in used_v1:
            continue
        ts = _target_sec(sec.get("clause_key") or "")
        if ts:
            v1_by_tsec.setdefault(ts, []).append(idx)

    for j, sec2 in enumerate(s2):
        if j in used_v2:
            continue
        ts = _target_sec(sec2.get("clause_key") or "")
        if ts and ts in v1_by_tsec:
            for idx in v1_by_tsec[ts]:
                if idx not in used_v1:
                    used_v1.add(idx)
                    used_v2.add(j)
                    pairs.append((s1[idx], sec2))
                    break

    # 3. Exact base clause number fallback ('clause:6' prefix even if margin note wrapped differently)
    def _base_clause_num(ck: str) -> str | None:
        m = re.match(r"^(clause:\d+)\b", ck or "")
        return m.group(1) if m else None

    v1_by_num: dict[str, list[int]] = {}
    for idx, sec in enumerate(s1):
        if idx in used_v1:
            continue
        bnum = _base_clause_num(sec.get("clause_key") or "")
        if bnum:
            v1_by_num.setdefault(bnum, []).append(idx)

    for j, sec2 in enumerate(s2):
        if j in used_v2:
            continue
        bnum = _base_clause_num(sec2.get("clause_key") or "")
        if bnum and bnum in v1_by_num:
            for idx in v1_by_num[bnum]:
                if idx not in used_v1:
                    used_v1.add(idx)
                    used_v2.add(j)
                    pairs.append((s1[idx], sec2))
                    break

    # 3. Title / content similarity match for remaining sections (e.g. unnumbered or renumbered)
    for j, sec2 in enumerate(s2):
        if j in used_v2:
            continue
        t2 = sec2.get("title", "").lower().strip()
        sh2 = _shingles(_canonical_token_stream(sec2.get("content", "")))
        best_idx = None
        best_score = 0.0
        for idx, sec1 in enumerate(s1):
            if idx in used_v1:
                continue
            t1 = sec1.get("title", "").lower().strip()
            if t1 and t1 == t2:
                best_idx = idx
                best_score = 1.0
                break
            sim_title = difflib.SequenceMatcher(None, t1, t2).ratio() if (t1 and t2) else 0.0
            sh1 = _shingles(_canonical_token_stream(sec1.get("content", "")))
            sim_body = _jaccard(sh1, sh2)
            combined = max(sim_body, 0.5 * sim_title + 0.5 * sim_body)
            if combined >= 0.55 and combined > best_score:
                best_score = combined
                best_idx = idx
        if best_idx is not None:
            used_v1.add(best_idx)
            used_v2.add(j)
            pairs.append((s1[best_idx], sec2))

    removed = [s1[i] for i in range(len(s1)) if i not in used_v1]
    added = [s2[j] for j in range(len(s2)) if j not in used_v2]

    denom = max(len(s1), len(s2), 1)
    alignment_ratio = len(pairs) / denom
    return pairs, added, removed, alignment_ratio


def diff_bills(
    text_v1: str,
    text_v2: str,
    title_v1: str = "v1",
    title_v2: str = "v2",
    *,
    stage_v1: str | None = None,
    stage_v2: str | None = None,
) -> dict[str, Any]:
    """Compute a normalized, clause-aligned structural + factual diff between two bill texts."""
    prep1 = prepare_legislative_text_for_comparison(text_v1 or "", document_stage=stage_v1)
    prep2 = prepare_legislative_text_for_comparison(text_v2 or "", document_stage=stage_v2)

    kind1, kind2 = prep1["doc_kind"], prep2["doc_kind"]
    alignment_warning: str | None = None
    comparison_reliable = True

    if kind1 == "corrigenda_errata" or kind2 == "corrigenda_errata":
        comparison_reliable = False
        which = "v1" if kind1 == "corrigenda_errata" else "v2"
        alignment_warning = (
            f"{which} is a Parliamentary Corrigenda/Errata notice listing targeted line-level "
            "corrections rather than a consolidated full Bill text. Section-by-section removal "
            "or modification metrics are suppressed to prevent false deletions."
        )
    elif kind1 != kind2 and {"prs_summary", "statutory_bill"} == {kind1, kind2}:
        comparison_reliable = False
        alignment_warning = (
            "One document is a concise PRS narrative summary while the other is a full statutory Bill PDF. "
            "Structural clause-by-clause comparison is unavailable across non-comparable formats."
        )

    s1 = split_into_sections(prep1["text"])
    s2 = split_into_sections(prep2["text"])

    if not comparison_reliable:
        return {
            "title_v1": title_v1,
            "title_v2": title_v2,
            "doc_kind_v1": kind1,
            "doc_kind_v2": kind2,
            "comparison_reliable": False,
            "alignment_warning": alignment_warning,
            "stripped_appendices_v1": prep1["stripped_appendices"],
            "stripped_appendices_v2": prep2["stripped_appendices"],
            "formatting_only_clauses": 0,
            "added_sections": [],
            "removed_sections": [],
            "modified_sections": [],
            "all_changed_facts": [],
            "facts_added": [],
            "facts_removed": [],
            "prepared_text_v1": prep1["text"],
            "prepared_text_v2": prep2["text"],
            "stats": {
                "v1_sections": len(s1),
                "v2_sections": len(s2),
                "added": 0,
                "removed": 0,
                "modified": 0,
                "facts_added": 0,
                "facts_removed": 0,
            },
        }

    pairs, added, removed, alignment_ratio = _align_sections(s1, s2)

    # Misalignment guard: if both multi-clause documents share almost no alignable clauses, warn instead of reporting mass deletion
    if max(len(s1), len(s2)) >= 5 and alignment_ratio < 0.35:
        alignment_warning = (
            f"Only {int(alignment_ratio * 100)}% of clauses aligned reliably between versions "
            f"({len(s1)} vs {len(s2)} parsed sections). Clause-level deletion/addition assertions were withheld due to low structural alignment."
        )
        return {
            "title_v1": title_v1,
            "title_v2": title_v2,
            "doc_kind_v1": kind1,
            "doc_kind_v2": kind2,
            "comparison_reliable": False,
            "alignment_warning": alignment_warning,
            "stripped_appendices_v1": prep1["stripped_appendices"],
            "stripped_appendices_v2": prep2["stripped_appendices"],
            "formatting_only_clauses": 0,
            "added_sections": [],
            "removed_sections": [],
            "modified_sections": [],
            "all_changed_facts": [],
            "facts_added": [],
            "facts_removed": [],
            "prepared_text_v1": prep1["text"],
            "prepared_text_v2": prep2["text"],
            "stats": {
                "v1_sections": len(s1),
                "v2_sections": len(s2),
                "added": 0,
                "removed": 0,
                "modified": 0,
                "facts_added": 0,
                "facts_removed": 0,
            },
        }

    modified: list[dict[str, Any]] = []
    formatting_only_clauses = 0

    for sec1, sec2 in pairs:
        tok1 = _canonical_token_stream(sec1["content"])
        tok2 = _canonical_token_stream(sec2["content"])
        if tok1 == tok2:
            if sec1["content"].strip() != sec2["content"].strip():
                formatting_only_clauses += 1
            continue

        norm1 = re.sub(r"\s+", " ", sec1["content"]).strip()
        norm2 = re.sub(r"\s+", " ", sec2["content"]).strip()
        sim = _jaccard(_shingles(tok1), _shingles(tok2))
        facts1 = extract_facts(norm1)
        facts2 = extract_facts(norm2)
        fact_delta = sorted((facts2 - facts1) | {f"-> {f}" for f in (facts1 - facts2)})

        # Check meaningful word delta beyond PDF punctuation/whitespace jitter
        w1 = tok1.split()
        w2 = tok2.split()
        word_ratio = difflib.SequenceMatcher(None, w1, w2).ratio() if (w1 or w2) else 1.0
        if sim < MODIFIED_THRESHOLD or fact_delta or word_ratio < 0.995:
            modified.append({
                "title": sec2["title"],
                "old_content": sec1["content"],
                "new_content": sec2["content"],
                "similarity": round(sim, 3),
                "changed_facts": fact_delta,
            })
        else:
            formatting_only_clauses += 1

    facts_v1 = extract_facts(prep1["text"])
    facts_v2 = extract_facts(prep2["text"])
    facts_added = sorted(facts_v2 - facts_v1)
    facts_removed = sorted(facts_v1 - facts_v2)
    all_changed_facts = facts_added + [f"(removed) {f}" for f in facts_removed]

    return {
        "title_v1": title_v1,
        "title_v2": title_v2,
        "doc_kind_v1": kind1,
        "doc_kind_v2": kind2,
        "comparison_reliable": True,
        "alignment_warning": alignment_warning,
        "stripped_appendices_v1": prep1["stripped_appendices"],
        "stripped_appendices_v2": prep2["stripped_appendices"],
        "formatting_only_clauses": formatting_only_clauses,
        "added_sections": added,
        "removed_sections": removed,
        "modified_sections": modified,
        "all_changed_facts": all_changed_facts,
        "facts_added": facts_added,
        "facts_removed": facts_removed,
        "prepared_text_v1": prep1["text"],
        "prepared_text_v2": prep2["text"],
        "stats": {
            "v1_sections": len(s1),
            "v2_sections": len(s2),
            "added": len(added),
            "removed": len(removed),
            "modified": len(modified),
            "facts_added": len(facts_added),
            "facts_removed": len(facts_removed),
        },
    }


def diff_summary_text(diff: dict[str, Any]) -> str:
    """Render a human-readable summary of a diff (no LLM needed for this view)."""
    if diff.get("comparison_reliable") is False and diff.get("alignment_warning"):
        return diff["alignment_warning"]

    stats = diff.get("stats", {})
    parts = [
        f"Compared {stats.get('v1_sections', 0)} operative clause(s) against {stats.get('v2_sections', 0)} operative clause(s).",
        f"Added: {stats.get('added', 0)} clause(s); Removed: {stats.get('removed', 0)} clause(s); Substantively modified: {stats.get('modified', 0)} clause(s).",
    ]
    if stats.get("added", 0) == 0 and stats.get("removed", 0) == 0 and stats.get("modified", 0) == 0:
        parts.append("No substantive legislative clause changes detected between the compared operative texts.")
    if diff.get("formatting_only_clauses"):
        parts.append(f"Normalized {diff['formatting_only_clauses']} clause(s) with PDF spacing/margin formatting jitter only.")
    app1 = diff.get("stripped_appendices_v1") or []
    if app1:
        parts.append("Excluded non-operative appendices present only in earlier draft: " + ", ".join(app1) + ".")
    if diff.get("facts_added"):
        parts.append("New thresholds/dates: " + "; ".join(diff["facts_added"][:8]))
    if diff.get("facts_removed"):
        parts.append("Removed thresholds/dates: " + "; ".join(diff["facts_removed"][:8]))
    return "\n".join(parts)


_CATEGORY_IMPLICATIONS = {
    "added_provision": "Introduces new statutory text or obligations not present in the earlier version.",
    "removed_provision": "Deletes prior statutory wording or obligations that existed in the earlier version.",
    "modified_section": "Alters operative wording in an existing clause, which may change compliance or enforcement scope.",
    "financial_amount": "Changes monetary thresholds, penalties, fees, or percentages, affecting financial exposure or budgets.",
    "date_deadline": "Shifts statutory timelines, compliance deadlines, or effective dates.",
    "eligibility": "Modifies who qualifies, is entitled, or is disqualified under the provision.",
    "definition": "Changes defined legal terms, altering the scope of downstream sections referencing those terms.",
    "applicability": "Adjusts who or which territories/entities are covered by or exempted from the bill.",
}


def analyze_amendments(
    text_v1: str,
    text_v2: str,
    title_v1: str = "Previous Version",
    title_v2: str = "Updated Version",
    *,
    stage_v1: str | None = None,
    stage_v2: str | None = None,
    is_official_amendment: bool = False,
    verification_status: str | None = None,
    source_evidence: dict[str, Any] | None = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Produce structured amendment/diff findings with comparability guards and evidence."""
    diff = diff_bills(
        text_v1 or "",
        text_v2 or "",
        title_v1=title_v1,
        title_v2=title_v2,
        stage_v1=stage_v1,
        stage_v2=stage_v2,
    )

    resolved_status = verification_status or (
        "official_stage" if is_official_amendment else "detected_text_change"
    )
    evidence = source_evidence or {}
    changes: list[dict[str, Any]] = []
    category_deltas: dict[str, dict[str, list[str]]] = {}

    if diff.get("comparison_reliable", True):
        cat_v1 = extract_categorized_facts(diff.get("prepared_text_v1") or "")
        cat_v2 = extract_categorized_facts(diff.get("prepared_text_v2") or "")

        for sec in diff["added_sections"]:
            changes.append({
                "change_category": "added_provision",
                "clause_reference": sec["title"],
                "previous_text": "",
                "updated_text": sec["content"][:800],
                "plain_english_explanation": f"Added provision '{sec['title']}' in {title_v2}.",
                "potential_implications": _CATEGORY_IMPLICATIONS["added_provision"],
                "source_evidence": evidence,
                "verification_status": resolved_status,
                "confidence": "high" if is_official_amendment else "medium",
            })

        for sec in diff["removed_sections"]:
            changes.append({
                "change_category": "removed_provision",
                "clause_reference": sec["title"],
                "previous_text": sec["content"][:800],
                "updated_text": "",
                "plain_english_explanation": f"Removed provision '{sec['title']}' compared to {title_v1}.",
                "potential_implications": _CATEGORY_IMPLICATIONS["removed_provision"],
                "source_evidence": evidence,
                "verification_status": resolved_status,
                "confidence": "high" if is_official_amendment else "medium",
            })

        for sec in diff["modified_sections"]:
            facts_note = (
                f" Fact deltas detected: {', '.join(sec['changed_facts'][:5])}."
                if sec.get("changed_facts")
                else ""
            )
            changes.append({
                "change_category": "modified_section",
                "clause_reference": sec["title"],
                "previous_text": sec["old_content"][:800],
                "updated_text": sec["new_content"][:800],
                "plain_english_explanation": (
                    f"Modified wording in '{sec['title']}' (text similarity {sec['similarity']}).{facts_note}"
                ),
                "potential_implications": _CATEGORY_IMPLICATIONS["modified_section"],
                "source_evidence": evidence,
                "verification_status": resolved_status,
                "confidence": "high" if (is_official_amendment or sec.get("changed_facts")) else "medium",
            })

        signal_specs = [
            ("financial_amounts", "financial_amount", "Financial amounts / rates"),
            ("dates_deadlines", "date_deadline", "Dates / deadlines"),
            ("eligibility_conditions", "eligibility", "Eligibility conditions"),
            ("definitions", "definition", "Definitions"),
            ("applicability", "applicability", "Applicability / exemptions"),
        ]
        for key, category_name, label in signal_specs:
            # Compare by canonical token stream so comma/capitalization/PDF-wrap jitter
            # does not produce spurious deltas when clauses did not substantively change.
            old_map = {_canonical_token_stream(v): v for v in cat_v1.get(key, []) if _canonical_token_stream(v)}
            new_map = {_canonical_token_stream(v): v for v in cat_v2.get(key, []) if _canonical_token_stream(v)}
            added_keys = sorted(set(new_map) - set(old_map))
            removed_keys = sorted(set(old_map) - set(new_map))
            added_vals = sorted(new_map[k] for k in added_keys)
            removed_vals = sorted(old_map[k] for k in removed_keys)
            category_deltas[category_name] = {
                "added": added_vals,
                "removed": removed_vals,
            }
            if added_vals or removed_vals:
                prev_preview = "; ".join(removed_vals[:3]) if removed_vals else "(none in previous version)"
                upd_preview = "; ".join(added_vals[:3]) if added_vals else "(removed in updated version)"
                changes.append({
                    "change_category": category_name,
                    "clause_reference": label,
                    "previous_text": prev_preview[:600],
                    "updated_text": upd_preview[:600],
                    "plain_english_explanation": (
                        f"{label} changed: {len(added_vals)} new/updated item(s) and {len(removed_vals)} removed/replaced item(s)."
                    ),
                    "potential_implications": _CATEGORY_IMPLICATIONS[category_name],
                    "source_evidence": evidence,
                    "verification_status": resolved_status,
                    "confidence": "high" if category_name in ("financial_amount", "date_deadline") else "medium",
                })

    summary_text = diff_summary_text(diff)
    narrative_result: dict[str, Any] = {
        "narrative": summary_text,
        "model_version": "rule_based_diff_narrative_v2",
    }
    if use_llm and changes and diff.get("comparison_reliable", True):
        try:
            from ai_service import generate_change_narrative

            diff_input = dict(diff)
            diff_input["diff_summary_text"] = summary_text
            llm_out = generate_change_narrative(diff_input)
            if isinstance(llm_out, dict) and llm_out.get("summary"):
                narrative_result = {
                    "narrative": llm_out["summary"],
                    "model_version": llm_out.get("model_version", "llm_narrative"),
                }
        except Exception:
            pass

    return {
        "title_v1": title_v1,
        "title_v2": title_v2,
        "comparison_reliable": bool(diff.get("comparison_reliable", True)),
        "alignment_warning": diff.get("alignment_warning"),
        "doc_kind_v1": diff.get("doc_kind_v1"),
        "doc_kind_v2": diff.get("doc_kind_v2"),
        "stripped_appendices_v1": diff.get("stripped_appendices_v1", []),
        "stripped_appendices_v2": diff.get("stripped_appendices_v2", []),
        "formatting_only_clauses": diff.get("formatting_only_clauses", 0),
        "is_official_amendment": bool(is_official_amendment),
        "verification_status": resolved_status,
        "source_evidence": evidence,
        "diff": diff,
        "category_deltas": category_deltas,
        "changes": changes,
        "summary_text": summary_text,
        "narrative": narrative_result["narrative"],
        "narrative_model": narrative_result["model_version"],
    }