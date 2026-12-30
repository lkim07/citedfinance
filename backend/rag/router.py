"""Rule-based document router: which documents should a question search?

Two steps (decision 026):
1. Document type: annual report (10-K) or proxy statement (DEF 14A)?
   - compensation / board / shareholder-meeting words -> proxy
   - financial-statement words -> 10-K
   - both -> both types (e.g. "How did CEO pay compare with net income?")
   - neither -> 10-K (most questions are about the business)
2. Year, within each chosen type (decision 021):
   - "FY2024 10-K" named explicitly -> that report
   - 10-K: a year Y -> the Y and Y+1 reports (the next 10-K repeats Y, possibly recast)
   - proxy: a year Y -> the proxy covering fiscal Y
   - no year -> the latest document of that type
   - a year with no matching document -> all documents of that type

Years are looked up per type: a 10-K and a proxy can both cover fiscal 2025,
and one dict keyed by year would silently keep only one of them.

Quarterly reports (10-Q, Phase 10-6) are added on top of the 10-K/proxy choice, never instead of it:
   - quarter words ("third quarter", "Q3", "nine months", "year to date", "latest", "10-Q") -> 10-Qs
   - a year Y that only 10-Qs cover (no FY Y 10-K yet, e.g. "in 2026" for Valero) -> 10-Qs
   - which 10-Qs: those of the named year(s), else the latest one. A fiscal year has up to three 10-Qs,
     so they are kept in a list per year, not a dict (the same trap as above).
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
from registry import load_sources  # noqa: E402

TEN_K, PROXY, TEN_Q = "10-K", "DEF 14A", "10-Q"

EXPLICIT_DOC = re.compile(r"\b(?:fy\s?)?(20\d{2})\s+10-?k\b")
YEAR = re.compile(r"\b(?:fy|fiscal(?:\s+year)?)\s?(20\d{2})\b")

PROXY_WORDS = re.compile(
    r"\b(compensat\w*|salary|salaries|bonus\w*|pay ratio|say[- ]on[- ]pay|pay versus performance|"
    r"named executive\w*|neos?|ceo pay|executive pay|equity awards? to|perquisites?|"
    r"directors?|board|nominees?|independen\w*|committees?|annual meeting|shareholder proposals?|"
    r"stockholder proposals?|beneficial(?:ly)? own\w*|ratif\w*|audit fees|auditor fees|"
    r"proxy|def 14a)\b",
    re.IGNORECASE,
)
QUARTER_WORDS = re.compile(
    r"\b(quarters?|quarterly|q[1-4]|(?:three|six|nine)[- ]months?|year[- ]to[- ]date|ytd|interim|"
    r"10-?q|trailing|ttm|so far this year)\b",
    re.IGNORECASE,
)
# 'Latest' means a quarter only when it does not say annual: "latest fiscal year" is the 10-K (the example question on screen)
LATEST_WORDS = re.compile(r"\b(latest|most recent|recent|current|now)\b", re.IGNORECASE)
ANNUAL_WORDS = re.compile(r"\b(fiscal|annual|year[- ]end|10-?k|fy\s?\d{4})\b", re.IGNORECASE)
BARE_YEAR = re.compile(r"\b(20\d{2})\b")
# Multi-year questions (beta feedback round 4): "from 2020 to 2025", "FY2020-FY2025", "fiscal 2020 through 2025", "FY2020–25".
# Bare years count here (a range is unambiguous); single bare years keep the old behavior so existing routes do not move
_Y = r"(?:fy\s?|fiscal(?:\s+year)?\s+)?"
YEAR_RANGE = re.compile(rf"\b{_Y}(20\d{{2}})\s*(?:-|–|—|to|through|until)\s*{_Y}(20\d{{2}}|\d{{2}})\b")
LAST_N_YEARS = re.compile(r"\b(?:last|past|previous)\s+(\d+|two|three|four|five|six|seven|eight|nine|ten)\s+(?:fiscal\s+)?years\b")
NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
# How many fiscal years a 10-K shows. Statements of operations and cash flows: 3 (the report's year and two before).
# Balance sheet and most MD&A tables (segment mix, etc.): 2. The router cannot tell which table a question needs, so it assumes 2
# and reaches for the third column only for a year no report shows in its last two (eval q46: a 2-year MD&A table)
SHOWN_YEARS = (2, 3)
FINANCIAL_WORDS = re.compile(
    r"\b(revenue|net income|gross (?:margin|profit)|operating (?:income|margin)|eps|earnings per share|"
    r"cash flow|tax\w*|inventor\w*|segment|capital expenditures|repurchas\w*|dividends?|10-?k)\b",
    re.IGNORECASE,
)


def load_docs(company_id: str | None = None) -> list[dict]:
    """Documents the router can pick: ready documents only, and with company_id only that company's (decision 033)."""
    return load_sources(company_id)


def doc_types(question: str) -> list[str]:
    """Step 1: which kind of document to look at."""
    proxy = bool(PROXY_WORDS.search(question))
    financial = bool(FINANCIAL_WORDS.search(question))
    if proxy and financial:
        return [TEN_K, PROXY]
    if proxy:
        return [PROXY]
    return [TEN_K]


def one_company(docs: list[dict]) -> None:
    """The router and bridge pick documents by year. If two companies' FY2025 10-Ks mix, they overwrite the same dict slot
    and one company's document silently disappears (like the proxy trap in Phase 6). So it stops when companies mix (decision 036).
    """
    companies = {d.get("company_id") for d in docs} - {None}
    if len(companies) > 1:
        raise ValueError(f"documents from several companies: {', '.join(sorted(companies))}. "
                         "Filter the registry to one company first (load_docs(company_id)).")


def year_span(q: str, latest: int) -> tuple[int, int] | None:
    """(first, last) fiscal year of a multi-year question, or None. latest: the newest report year (for "last six years")."""
    if m := YEAR_RANGE.search(q):
        first, last = int(m.group(1)), m.group(2)
        last = int(last) if len(last) == 4 else first // 100 * 100 + int(last)  # 'FY2020-25' -> 2025
        return (first, last) if first < last else None
    if m := LAST_N_YEARS.search(q):
        n = int(m.group(1)) if m.group(1).isdigit() else NUMBER_WORDS[m.group(1)]
        return latest - n + 1, latest
    return None


def covering_reports(first: int, last: int, report_years: set[int]) -> list[int]:
    """The 10-Ks to search for every year from first to last: for each year, the newest report that shows it.
    Newest because later reports carry restated numbers (the same basis as the bridge, decision 023).
    FY2022-25 reports, 2020-2025 -> FY2025 (2025, 2024), FY2024 (2023), FY2023 (2022), FY2022 (2021, and 2020 from its third column).
    A year no report shows is skipped (the answer then says it is missing, instead of the router failing)."""
    chosen = set()
    for year in range(first, last + 1):
        for shown in SHOWN_YEARS:
            if reports := [r for r in report_years if r - shown < year <= r]:
                chosen.add(max(reports))
                break
    return sorted(chosen)


def route_within_type(q: str, docs: list[dict], doc_type: str) -> list[str]:
    """Step 2: pick by year within one kind."""
    by_year = {d["fiscal_year"]: d["doc_id"] for d in docs if d["doc_type"] == doc_type}
    if not by_year:
        return []
    if doc_type == TEN_K and (span := year_span(q, max(by_year))):
        if reports := covering_reports(*span, set(by_year)):
            return sorted(by_year[r] for r in reports)
    years = [int(y) for y in YEAR.findall(q)]
    chosen = set()
    if doc_type == TEN_K:
        chosen |= {by_year[int(y)] for y in EXPLICIT_DOC.findall(q) if int(y) in by_year}
    for y in years:
        # A 10-K's following-year report also carries that year as a comparison year. A proxy covers only that year's compensation
        for report_year in ((y, y + 1) if doc_type == TEN_K else (y,)):
            if report_year in by_year:
                chosen.add(by_year[report_year])
    if chosen:
        return sorted(chosen)
    if years or (doc_type == TEN_K and EXPLICIT_DOC.findall(q)):
        return sorted(by_year.values())  # a year was mentioned but no document matches: all of that kind
    return [by_year[max(by_year)]]  # no year: the latest document of that kind


def quarterly_docs(q: str, docs: list[dict], asked: bool = False) -> list[str]:
    """Pick quarterly reports (10-Q). asked: the classifier already decided a 10-Q is needed (LLM classification).

    10-K/proxy selection stays as is and this is added on top: existing questions (the eval golden set) keep their paths.
    """
    quarters = [d for d in docs if d["doc_type"] == TEN_Q]
    if not quarters:
        return []
    annual_years = {d["fiscal_year"] for d in docs if d["doc_type"] == TEN_K}
    years = {int(y) for y in BARE_YEAR.findall(q)}
    only_quarterly_year = bool(years - annual_years) and any(d["fiscal_year"] in years for d in quarters)
    latest = bool(LATEST_WORDS.search(q)) and not ANNUAL_WORDS.search(q)
    if not (asked or QUARTER_WORDS.search(q) or latest or only_quarterly_year):
        return []
    # A fiscal year has up to three 10-Qs: pick from a list, not a dict by year
    named = [d for d in quarters if d["fiscal_year"] in years or int(d["period_end"][:4]) in years]
    if named:
        return sorted(d["doc_id"] for d in named)
    return [max(quarters, key=lambda d: d["period_end"])["doc_id"]]  # no year: the latest quarter


def route_docs(question: str, docs: list[dict], types: list[str] | None = None) -> list[str]:
    one_company(docs)
    quarterly = quarterly_docs(question.lower(), docs, asked=bool(types and TEN_Q in types))
    annual_types = [t for t in types if t != TEN_Q] if types else None
    if types == [TEN_Q]:
        # The classifier said only a 10-Q is needed. But if no 10-Q was uploaded, fall back to the default (10-K): an empty list finds nothing
        annual_types = [] if quarterly else [TEN_K]
    chosen = _route_docs(question, docs, annual_types) if annual_types != [] else []
    return sorted(set(chosen) | set(quarterly))


def _route_docs(question: str, docs: list[dict], types: list[str] | None = None) -> list[str]:
    """types: if the document type was decided outside (the LLM classifier, decision 026), use it. Otherwise rules."""
    q = question.lower()
    chosen = []
    for t in types or doc_types(question):
        chosen += route_within_type(q, docs, t)
    return sorted(set(chosen))