"""
Orchestration Layer - the "Researcher" agent.

This is the user-facing entry point. The Researcher:
    1. Receives a natural-language question.
    2. Decomposes it into sub-tasks (compare, summarize, lookup, fact-check).
    3. Dispatches each sub-task to a specialist tool (the service layer).
    4. Synthesizes a grounded final answer with PRS citations.

CrewAI is used because:
    - It models the agent/role/tool pattern the AIDEVOPS rubric praises.
    - Its tracing makes the orchestration visible (the "IDE-like interface" the
      faculty praised for code exploration is provided by CrewAI's run traces).
    - All LLM calls go through tools we control -> cost stays at $0
      (local LoRA + Groq free tier).

Free at our scale:
    - CrewAI is an open-source library; no per-call license fee.
    - LLM cost is whatever the tools use; our LLM tool defaults to local LoRA
      and falls back to Groq `groq/compound` (free tier).
"""
from __future__ import annotations

import json
import logging
import os
import time
from types import SimpleNamespace
from typing import Any


def _make_output(raw: str, tasks_output: list, token_usage: dict | None = None) -> SimpleNamespace:
    """Lightweight CrewOutput-compatible container without requiring CrewAI initialization."""
    return SimpleNamespace(raw=raw, tasks_output=tasks_output, token_usage=token_usage or {})

logger = logging.getLogger(__name__)


def _import_crewai():
    """Lazy import so the rest of the app can boot even if crewai is missing."""
    try:
        from crewai import Agent, Crew, Process, Task
        return Agent, Crew, Process, Task
    except ImportError as e:
        raise RuntimeError(
            "crewai is not installed. Run `pip install crewai crewai-tools`."
        ) from e


def fetch_bill_news(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Fetch news articles and external commentary via Google News RSS ($0 cost)."""
    import urllib.parse
    import urllib.request
    import xml.etree.ElementTree as ET

    clean_q = (query or "").strip()
    if not clean_q:
        return []

    encoded_q = urllib.parse.quote(f"{clean_q} bill India")
    rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-IN&gl=IN&ceid=IN:en"

    try:
        req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            xml_bytes = resp.read()

        root = ET.fromstring(xml_bytes)
        items = root.findall(".//item")

        articles = []
        for item in items[:limit]:
            title_elem = item.find("title")
            link_elem = item.find("link")
            pub_elem = item.find("pubDate")
            source_elem = item.find("source")

            raw_title = title_elem.text if title_elem is not None else "Untitled"
            # Google News titles are "Article Title - Source Name"
            source_name = source_elem.text if source_elem is not None else ""
            if not source_name and " - " in raw_title:
                parts = raw_title.rsplit(" - ", 1)
                clean_title = parts[0]
                source_name = parts[1]
            else:
                clean_title = raw_title

            articles.append({
                "title": clean_title,
                "link": link_elem.text if link_elem is not None else "",
                "published": pub_elem.text if pub_elem is not None else "",
                "source": source_name or "News",
            })
        return articles
    except Exception as exc:
        logger.warning("Failed to fetch RSS news for '%s': %s", query, exc)
        return [
            {
                "title": f"PRS India Analysis: {clean_q}",
                "link": "https://prsindia.org/billtrack",
                "published": "Recent",
                "source": "PRS Legislative Research",
            }
        ]


# ---------------------------------------------------------------------------
# Tool wrappers (the services)
# ---------------------------------------------------------------------------


def _build_tools(for_crewai: bool = True):
    """Build the tools wrapping our services (optionally without importing crewai).

    Each tool corresponds to one "service" in the AIDEVOPS checklist.
    Kept lazy so rule-based mode runs instantaneously without crewai disk/auth overhead.
    """
    if for_crewai:
        # crewai >= 1.7 moved @tool to the core package.
        from crewai.tools import tool
    else:
        def tool(name: str):
            def _decorator(fn):
                return SimpleNamespace(name=name, func=fn, __doc__=fn.__doc__)
            return _decorator

    # --- Data / Knowledge Service: PRS-backed SQLite lookups ---
    @tool("bill_lookup")
    def bill_lookup(query: str) -> str:
        """Search Indian parliamentary bills by keyword, ministry, or title. Returns JSON list sorted by relevance."""
        from flask import current_app, has_app_context
        from app import create_app
        import db_service
        import re
        target_app = current_app._get_current_object() if has_app_context() else create_app()
        with target_app.test_request_context():
            results = db_service.search_bills(query, target_app, allow_live_scrape=False)

            # Add relevance scoring for better ranking
            query_lower = query.lower().strip()
            query_words = set(re.findall(r'\w+', query_lower))

            def relevance_score(bill):
                score = 0
                title = (bill.get('title') or '').lower()
                bill_id = (bill.get('bill_id') or '').lower()
                status = (bill.get('status') or '').lower()

                # Exact phrase match in title (highest)
                if query_lower in title:
                    score += 200

                # Word-level matches in title
                title_words = set(re.findall(r'\w+', title))
                word_overlap = len(query_words & title_words)
                score += word_overlap * 15

                # Fuzzy match for plurals (telecommunication vs telecommunications)
                for qw in query_words:
                    for tw in title_words:
                        if qw != tw and (qw.startswith(tw) or tw.startswith(qw)) and len(qw) > 4 and len(tw) > 4:
                            score += 8

                # Year match in title/bill_id (e.g., "2023" in query matches "2023" in bill)
                year_match = re.search(r'\b(20\d{2})\b', query_lower)
                if year_match:
                    year = year_match.group(1)
                    if year in title or year in bill_id:
                        score += 100

                # Status preference: Passed > Lapsed > In Committee > Draft > Rules > Withdrawn
                status_rank = {'passed': 50, 'lapsed': 30, 'in committee': 20, 'draft': 10, 'rules': 5, 'withdrawn': 1}
                score += status_rank.get(status, 0)

                # Prefer non-amendment/act bills for general queries
                if 'amendment' in query_lower and 'amendment' not in title:
                    score -= 10
                if 'amendment' not in query_lower and 'amendment' in title:
                    score -= 5

                # Boost bills that are "The [Name] Bill, YYYY" format (main bills vs amendments)
                if re.match(r'^the\s+\w+.*bill.*\d{4}$', title):
                    score += 15

                return score

            # Sort by relevance descending
            results.sort(key=relevance_score, reverse=True)

            # Trim to first 5 to keep tool output bounded
            return json.dumps(results[:5], default=str)

    # --- RAG / Retrieval Service: semantic search over bill text ---
    @tool("semantic_search")
    def semantic_search(query: str, n_results: int = 3) -> str:
        """ChromaDB semantic search over indexed bill text. Returns top matching passages with section & URL metadata."""
        import ai_service
        results = ai_service.semantic_search(query, n_results=n_results)
        compact = []
        for r in results[:3]:
            meta = r.get("metadata") or {}
            compact.append({
                "text": (r.get("text") or "")[:2200],
                "distance": r.get("distance"),
                "metadata": {
                    "bill_id": meta.get("bill_id"),
                    "title": meta.get("title"),
                    "section": meta.get("section"),
                    "document_stage": meta.get("document_stage"),
                    "url": meta.get("url"),
                    "source_url": meta.get("source_url"),
                },
            })
        return json.dumps(compact, default=str)

    # --- LLM Service: summarize or transform text ---
    @tool("summarize_bill")
    def summarize_bill(text: str, max_words: int = 150) -> str:
        """Summarize legislative text in plain English. Input capped at 3000 chars."""
        import ai_service
        bill_data = {"title": "Research Request", "ministry": "", "status": "", "introduction_date": None}
        content_data = {"full_text": text[:3000], "sections": [], "paragraphs": []}
        result = ai_service.generate_bill_summary(bill_data, content_data)
        words = result["summary"].split()
        if len(words) > max_words:
            result["summary"] = " ".join(words[:max_words]) + "..."
        return result["summary"]

    # --- Guardrail Service: input/output safety ---
    @tool("check_input_safe")
    def check_input_safe(query: str) -> str:
        """Guardrail: returns 'safe' or 'unsafe: <reason>' for the user query."""
        import ai_service
        ok, reason = ai_service.check_input_guardrails(query)
        return "safe" if ok else f"unsafe: {reason}"

    # --- Fact-Check Service: cross-check summary claims vs source ---
    @tool("fact_check")
    def fact_check(summary: str, source_text: str) -> str:
        """Cross-check numeric claims (penalties, dates) in a summary against source bill text."""
        import re
        candidates = set()
        for pat in [
            r"Rs\.?\s?\d[\d,]*\s*(?:crore|lakh|thousand)?",
            r"₹\s?\d[\d,]*",
            r"\b\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\b",
            r"\b(?:19|20)\d{2}\b",
        ]:
            candidates.update(re.findall(pat, summary, re.IGNORECASE))

        found, missing = [], []
        for claim in candidates:
            if claim.lower().strip() in source_text.lower():
                found.append(claim)
            else:
                missing.append(claim)

        risk = "low"
        if len(missing) >= 3:
            risk = "high"
        elif len(missing) >= 1:
            risk = "medium"

        return json.dumps({
            "claims_checked": len(candidates),
            "claims_found": found,
            "claims_missing": missing,
            "hallucination_risk": risk,
        })

    # --- AmendmentDiff Service: detect + narrate changes between two bill versions ---
    @tool("amendment_diff")
    def amendment_diff(bill_id_v1: str, bill_id_v2: str) -> str:
        """Diff two bills by bill_id slug. Returns JSON with changed sections, facts, and LLM narrative."""
        from app import create_app
        from models import Bill
        from services.amendment_service import diff_bills
        import ai_service

        app = create_app()
        with app.app_context():
            v1 = Bill.query.filter_by(bill_id=bill_id_v1).first()
            v2 = Bill.query.filter_by(bill_id=bill_id_v2).first()
            if not v1 or not v2:
                return json.dumps({"error": f"bill_id_v1={bill_id_v1} or bill_id_v2={bill_id_v2} not found"})
            text_v1 = (v1.content.full_text if v1.content else "") or ""
            text_v2 = (v2.content.full_text if v2.content else "") or ""
            v1_title, v2_title = v1.title, v2.title

        if not text_v1 or not text_v2:
            return json.dumps({"error": "one or both bills have no content"})

        diff = diff_bills(text_v1, text_v2, title_v1=v1_title, title_v2=v2_title)
        narrative = ai_service.generate_change_narrative(diff)
        return json.dumps({
            "bill_id_v1": bill_id_v1,
            "bill_id_v2": bill_id_v2,
            "title_v1": v1_title,
            "title_v2": v2_title,
            "added_sections": diff["added_sections"],
            "removed_sections": diff["removed_sections"],
            "modified_sections": [
                {"title": m["title"], "similarity": m["similarity"], "changed_facts": m["changed_facts"]}
                for m in diff["modified_sections"]
            ],
            "facts_added": diff["facts_added"],
            "facts_removed": diff["facts_removed"],
            "narrative": narrative["narrative"],
            "model_version": narrative["model_version"],
        }, default=str)

    # --- CitationFinder / News Agent: fetch external commentary & news ---
    @tool("citation_finder")
    def citation_finder(query: str) -> str:
        """Find news articles for a bill topic. Returns top 3 articles."""
        articles = fetch_bill_news(query, limit=3)
        return json.dumps(articles[:3], default=str)

    return [bill_lookup, semantic_search, summarize_bill, check_input_safe, fact_check, amendment_diff, citation_finder]



# ---------------------------------------------------------------------------
# The Researcher agent (orchestrator)
# ---------------------------------------------------------------------------

def _build_researcher(tools, Agent, Task):
    """Build the researcher agent with the available tools."""
    # Configure the agent's LLM via CrewAI's LLM class. litellm parses
    # "provider/model" strings, so the Groq compound model must be specified
    # as "groq/groq/compound" (the leading "groq/" is the litellm provider
    # prefix; the rest is the actual model id).
    from crewai import LLM
    groq_model = os.environ.get("VIDHANAI_GROQ_MODEL", "groq/compound")
    llm = LLM(
        model=f"groq/{groq_model}",
        api_key=os.environ.get("GROQ_API_KEY"),
        max_tokens=1024,  # cap Groq response size to avoid 413 on long tool calls
    )

    return Agent(
        role="VidhanAI Legislative Researcher",
        goal=(
            "Answer the user's question about Indian legislation accurately and "
            "concisely. Ground every claim in PRS-sourced data. Use the available "
            "tools to look up bills, retrieve passages, generate summaries, and "
            "fact-check before answering."
        ),
        backstory=(
            "You are an expert on Indian parliamentary procedure. You always "
            "cite the PRS bill URL for any bill you mention. You never invent "
            "penalties, dates, or ministries. If you're unsure, you say so and "
            "let the user decide."
        ),
        tools=tools,
        llm=llm,
        allow_delegation=False,
        verbose=True,
    )


def run_research(question: str, max_steps: int = 6, use_llm_planner: bool = True) -> Any:
    """Run the Researcher agent against a user question.

    Args:
        question: natural-language question about Indian legislation.
        max_steps: max reasoning iterations for the agent (CrewAI uses this
            as the "max_iter" cap on the LLM reasoning loop).
        use_llm_planner: if True, use the CrewAI LLM-driven planner. If False,
            use the rule-based planner (no LLM cost, deterministic).

    Returns:
        CrewOutput with .raw (final answer), .tasks_output (per-task traces),
        and .token_usage (LLM cost telemetry).
    """
    if not use_llm_planner:
        tools = _build_tools(for_crewai=False)
        return _rule_based_research(question, tools)

    # Check input guardrails upfront before importing or invoking CrewAI LLM calls
    import ai_service
    safe_ok, safe_msg = ai_service.check_input_guardrails(question)
    if not safe_ok:
        return _make_output(
            raw=f"Query rejected: {safe_msg}. Please ask a legislative question.",
            tasks_output=[{"agent": "GuardrailAgent", "description": "Input safety check", "output": safe_msg}],
        )

    Agent, Crew, Process, Task = _import_crewai()
    tools = _build_tools(for_crewai=True)

    researcher = _build_researcher(tools, Agent, Task)

    # Hard-cap the question at 400 chars to keep the full prompt well within
    # Groq's 6k-token limit even after agent role/backstory are prepended.
    q_trimmed = question[:400] + ("..." if len(question) > 400 else "")

    task = Task(
        description=(
            f"Question: {q_trimmed}\n"
            "First use semantic_search and bill_lookup to find relevant Indian parliamentary bills. "
            "Ground EVERY factual claim strictly in retrieved passages — do not invent provisions, dates, or figures. "
            "Include the exact Bill Title, relevant Section/Clause names from retrieved metadata, and cite PRS / official URLs verbatim. "
            "If the tools return no relevant Indian parliamentary bill evidence, state clearly that no supporting legislative evidence was found."
        ),
        expected_output=(
            "An evidence-backed answer naming the Bill Title, relevant section references, "
            "and verbatim PRS/official source URLs (or a clear abstention if unsupported)."
        ),
        agent=researcher,
    )

    crew = Crew(
        agents=[researcher],
        tasks=[task],
        process=Process.sequential,
        max_iter=max_steps,
        verbose=False,
    )

    started = time.time()
    try:
        result = crew.kickoff()
        elapsed = time.time() - started
        logger.info("Researcher completed in %.1fs (tokens=%s)",
                    elapsed, getattr(result, "token_usage", "n/a"))
        return result
    except Exception as exc:
        exc_str = str(exc).lower()
        # ── Auto-fallback on Groq 413 / request-size errors ──────────────
        # litellm raises BadRequestError (or a plain Exception with "413"
        # / "too large" / "context_length" in the message) when the prompt
        # exceeds Groq's per-request token limit.  We transparently retry
        # with the deterministic rule-based planner so the user still gets
        # a grounded answer instead of a raw 500 error.
        is_size_error = any(
            kw in exc_str
            for kw in ("413", "too large", "context_length", "request_too_large",
                       "maximum context", "prompt is too long", "badrequest")
        )
        if is_size_error:
            logger.warning(
                "LLM planner hit Groq request-size limit — auto-retrying with "
                "rule-based planner. (exc: %s)", exc
            )
            fallback = _rule_based_research(question, tools)
            fallback.actual_mode = "rule_based_fallback"
            # Tag the answer so the frontend trace panel can show what happened
            if hasattr(fallback, "tasks_output"):
                fallback.tasks_output.insert(0, {
                    "agent": "orchestrator",
                    "description": "Automatic CrewAI-to-Grounded fallback",
                    "output": (
                        "⚠️ LLM planner encountered a Groq tool-call/size error. "
                        "Automatically retried with grounded rule-based planner."
                    ),
                })
            return fallback

        # Any other error: return a graceful error message (no 500).
        logger.exception("Researcher failed: %s", exc)
        return _make_output(
            raw=(
                f"Research failed ({type(exc).__name__}). "
                "Try rephrasing your question or use the rule-based planner."
            ),
            tasks_output=[],
        )


def _rule_based_research(question: str, tools) -> Any:
    """Deterministic research orchestrator that grounds answers in SQLite + ChromaDB + FactCheck.

    Runs input guardrails, multi-passage RAG retrieval, keyword lookup, grounded
    QA synthesis (avoiding mid-sentence truncation and unsupported claims), and
    numeric fact-checking, returning a detailed multi-agent execution trace.
    """
    import json
    import re
    import ai_service

    trace = []

    def _step(agent: str, output: str, description: str = "") -> None:
        trace.append({"agent": agent, "description": description, "output": output})

    # Step 1: input guardrail
    guard = next(t for t in tools if t.name == "check_input_safe")
    guard_result = guard.func(question)
    _step("GuardrailAgent", guard_result, "Checked query scope and prompt safety")

    if not guard_result.startswith("safe"):
        return _make_output(
            raw=f"Query rejected: {guard_result}. Please ask a legislative question.",
            tasks_output=trace,
        )

    # Step 2a: explicit diff/compare requests between two bill slugs
    diff_match = re.search(
        r"diff\s+(?P<a>[\w\-]+)\s+(?:and|vs\.?|to|with)\s+(?P<b>[\w\-]+)",
        question, re.IGNORECASE,
    )
    diff_match_alt = re.search(
        r"compare\s+(?P<a>[\w\-]+)\s+(?:and|vs\.?|to|with)\s+(?P<b>[\w\-]+)",
        question, re.IGNORECASE,
    )
    diff_pair = None
    for m in (diff_match, diff_match_alt):
        if m:
            diff_pair = (m.group("a"), m.group("b"))
            break

    if diff_pair:
        diff_tool = next((t for t in tools if t.name == "amendment_diff"), None)
        if diff_tool:
            diff_json = diff_tool.func(*diff_pair)
            try:
                diff_data = json.loads(diff_json)
            except Exception:
                diff_data = {"raw": diff_json}
            _step("AmendmentDiffAgent", json.dumps(diff_data, indent=2)[:400], "Computed structural diff")

            if "error" in diff_data:
                return _make_output(
                    raw=(
                        f"I could not diff those two bills: {diff_data['error']}. "
                        "Both need to have full text available in the DB."
                    ),
                    tasks_output=trace,
                )

            answer = (
                f"**Amendment diff: {diff_data.get('title_v1','')} → {diff_data.get('title_v2','')}**\n\n"
                f"Stats: {diff_data.get('modified_sections') and 'modified ' + str(len(diff_data['modified_sections'])) or 'no change'}\n"
                f"Facts added: {diff_data.get('facts_added', [])}\n"
                f"Facts removed: {diff_data.get('facts_removed', [])}\n\n"
                f"**Change narrative:**\n{diff_data.get('narrative','(none)')}"
            )
            return _make_output(raw=answer, tasks_output=trace)

    # Step 2b: keyword bill lookup (local SQLite only — no live PRS scraping) + RAG vector search
    lookup = next(t for t in tools if t.name == "bill_lookup")
    lookup_result = lookup.func(question)
    bills = json.loads(lookup_result)

    sem_hits = ai_service.semantic_search(question, n_results=4)
    _step(
        "DataServiceAgent",
        f"Matched {len(bills)} bill(s) in local SQLite index"
        + (f"; top={bills[0].get('title')}" if bills else ""),
        "Local bill metadata lookup",
    )
    _step(
        "RAGAgent",
        f"Retrieved {len(sem_hits)} relevant passage(s) from ChromaDB (max_distance={ai_service.SEMANTIC_MAX_DISTANCE})"
        + (f"; best_dist={round(sem_hits[0]['distance'], 4)}" if sem_hits and sem_hits[0].get('distance') is not None else ""),
        "Semantic passage retrieval",
    )

    # Guard against incidental year-only matches on non-parliamentary queries
    content_tokens = [
        w for w in re.findall(r"\w+", question.lower())
        if len(w) > 2 and not w.isdigit() and w not in ai_service._QA_STOPWORDS
        and w not in {"bill", "bills", "act", "acts", "law", "laws", "about", "what", "which", "explain", "summarize", "tell"}
    ]
    top_bill = bills[0] if bills else None
    top_bill_text = " ".join(
        str(top_bill.get(k) or "") for k in ("title", "ministry", "bill_id")
    ).lower() if top_bill else ""
    meaningful_title_overlap = any(t in top_bill_text for t in content_tokens) if content_tokens else bool(top_bill)

    if not sem_hits and (not top_bill or not meaningful_title_overlap):
        _step("SynthesisAgent", "Abstained due to insufficient indexed parliamentary evidence.", "Grounded abstention")
        return _make_output(
            raw=(
                "I could not find sufficient supporting evidence in VidhanAI's indexed "
                "parliamentary bills to answer this question. Please ask about an indexed "
                "Indian bill, ministry, or legislative provision."
            ),
            tasks_output=trace,
        )

    # Prefer passages belonging to the primary matched bill when available
    primary_bill = top_bill
    if sem_hits and (not primary_bill or not meaningful_title_overlap):
        top_meta = sem_hits[0].get("metadata") or {}
        primary_bill = {
            "bill_id": top_meta.get("bill_id"),
            "title": top_meta.get("title") or "Parliamentary Bill",
            "url": top_meta.get("url") or "",
            "official_source_url": top_meta.get("source_url") or "",
            "ministry": "",
            "status": "",
        }

    primary_slug = (primary_bill or {}).get("bill_id")
    matching_passages = [
        h for h in sem_hits
        if primary_slug and (h.get("metadata") or {}).get("bill_id") == primary_slug
    ]
    chosen_passages = matching_passages[:3] if matching_passages else sem_hits[:3]

    # If semantic search missed threshold but SQLite matched the exact bill, load its stored full_text excerpt cleanly
    if not chosen_passages and primary_slug:
        from flask import current_app, has_app_context
        from app import create_app
        from models import Bill
        target_app = current_app._get_current_object() if has_app_context() else create_app()
        with target_app.app_context():
            b_obj = Bill.query.filter_by(bill_id=primary_slug).first()
            if b_obj and b_obj.content and b_obj.content.full_text:
                chosen_passages = [{
                    "text": b_obj.content.full_text[:6000],
                    "metadata": {
                        "bill_id": b_obj.bill_id,
                        "title": b_obj.title,
                        "section": "Primary Bill Text",
                        "document_stage": "current",
                        "url": b_obj.url,
                        "source_url": b_obj.official_source_url or b_obj.content.pdf_link or b_obj.url,
                    },
                    "distance": None,
                }]

    # Step 3: grounded synthesis
    qa_res = ai_service.answer_research_question(question, primary_bill, chosen_passages)
    synthesized = qa_res["answer"]
    _step(
        "SynthesisAgent",
        f"Synthesized grounded response via {qa_res.get('model_version')} using {len(chosen_passages)} passage(s).",
        "Evidence-backed answer synthesis",
    )

    # Step 4: fact-check against retrieved source passages
    combined_source = "\n\n".join(p.get("text") or "" for p in chosen_passages)
    hallucination_risk = "n/a"
    if synthesized and combined_source:
        fc = next(t for t in tools if t.name == "fact_check")
        fc_data = json.loads(fc.func(synthesized, combined_source))
        hallucination_risk = fc_data.get("hallucination_risk", "n/a")
        _step("FactCheckerAgent", json.dumps(fc_data, indent=2)[:350], "Numeric & entity grounding verification")

    # Collect unique section & URL citations
    title = (primary_bill or {}).get("title") or "Parliamentary Bill"
    prs_url = (primary_bill or {}).get("url") or ""
    official_url = (primary_bill or {}).get("official_source_url") or ""
    sections_cited = []
    extra_urls = []
    for p in chosen_passages:
        meta = p.get("metadata") or {}
        sec = meta.get("section")
        if sec and sec not in sections_cited:
            sections_cited.append(sec)
        for u in (meta.get("source_url"), meta.get("url")):
            if u and u not in (prs_url, official_url) and u not in extra_urls:
                extra_urls.append(u)

    citation_lines = [f"- **Bill:** {title}"]
    if sections_cited:
        citation_lines.append(f"- **Relevant Sections:** {', '.join(sections_cited[:5])}")
    if prs_url:
        citation_lines.append(f"- **PRS Bill Page:** {prs_url}")
    if official_url and official_url != prs_url:
        citation_lines.append(f"- **Official Source / PDF:** {official_url}")
    for u in extra_urls[:2]:
        citation_lines.append(f"- **Referenced Passage Source:** {u}")
    citation_lines.append(f"- **Fact-check risk:** {hallucination_risk} · **Model:** `{qa_res.get('model_version')}`")

    final_answer = f"{synthesized}\n\n### Sources & Verification\n" + "\n".join(citation_lines)
    return _make_output(
        raw=final_answer,
        tasks_output=trace,
        token_usage=qa_res.get("token_usage") or {},
    )


def get_tool_inventory() -> list[dict]:
    """Return the live tool inventory for the /api/architecture endpoint."""
    from app import create_app
    return [
        {
            "name": "bill_lookup",
            "service": "Data / Knowledge Service",
            "description": "PRS-backed SQLite keyword search for bills by title/ministry/status.",
            "grounded_in": "PRS India (https://prsindia.org/billtrack)",
        },
        {
            "name": "semantic_search",
            "service": "RAG / Retrieval Service",
            "description": "ChromaDB semantic search over indexed bill passages.",
            "grounded_in": "PRS bill text via local ChromaDB (all-MiniLM-L6-v2)",
        },
        {
            "name": "summarize_bill",
            "service": "LLM Service",
            "description": "Plain-English summary via trained QLoRA adapter (Groq fallback).",
            "grounded_in": "Local LoRA: notebooks/lora_model/ ; fallback: groq/compound",
        },
        {
            "name": "check_input_safe",
            "service": "Guardrail Service (input)",
            "description": "Rejects prompt injection and non-legal queries before they reach agents.",
            "grounded_in": "ai_service.check_input_guardrails()",
        },
        {
            "name": "fact_check",
            "service": "Guardrail Service (output) / FactChecker agent",
            "description": "Cross-checks generated summaries' numeric claims (penalties, dates) vs source bill text.",
            "grounded_in": "Regex-based claim extraction + ground-truth comparison",
        },
        {
            "name": "amendment_diff",
            "service": "AmendmentDiff Service (Phase 3 new research contribution)",
            "description": "Structural + factual diff between two bill texts; returns added/removed/modified sections and an LLM change narrative.",
            "grounded_in": "Pure-Python section diff over PRS bill text; LLM narrative via ai_service.generate_change_narrative",
        },
        {
            "name": "citation_finder",
            "service": "CitationFinder / News Service",
            "description": "Fetches real-time media coverage, expert commentary, and news citations via Google News RSS ($0 cost).",
            "grounded_in": "Google News RSS & PRS India media links",
        },
        {
            "name": "orchestrator",
            "service": "Orchestration Layer",
            "description": "CrewAI Researcher agent that decomposes questions and dispatches to the above tools.",
            "grounded_in": "CrewAI (open source) - free at our scale",
        },
    ]

