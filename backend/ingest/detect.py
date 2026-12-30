"""Read company, form type and fiscal year from an SEC filing's cover page (Phase 9-2, decision 034).

10-Q (Phase 10-6): "Form 10-Q", "For the quarterly period ended <date>". The cover does not say which
fiscal quarter or fiscal year it is: that depends on when the company's fiscal year ends (uploads.py).

Every 10-K starts with the same SEC cover page: "Form 10-K", "For the fiscal year ended <date>",
and the company name above "(Exact name of registrant as specified in its charter)".
Rules are enough here; the user can correct the result, and corrections are kept as feedback.

    uv run --project backend python backend/ingest/detect.py data/amat_10k_fy2025.pdf
"""

import re
import sys
from datetime import datetime

FORM_10K = re.compile(r"\bForm\s+10-K(/A)?\b", re.IGNORECASE)  # \s+ also catches a line break ("FORM\n10-K")
FORM_10Q = re.compile(r"\bForm\s+10-Q(/A)?\b", re.IGNORECASE)
QUARTER_END = re.compile(r"for the quarterly period ended\s+([A-Z][a-z]+\s+\d{1,2},\s*\d{4})", re.IGNORECASE)
PROXY = re.compile(r"\bSCHEDULE\s+14A\b", re.IGNORECASE)
FY_END = re.compile(r"for the fiscal year ended\s+([A-Z][a-z]+\s+\d{1,2},\s*\d{4})", re.IGNORECASE)
NAME_MARK = re.compile(r"\((Exact name of registrant|Name of Registrant)", re.IGNORECASE)
SUFFIXES = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "plc", "holdings", "the"}


def cover_text(pdf, pages: int = 2) -> str:
    """The cover is usually page 1, sometimes running into page 2."""
    return "\n".join(pdf[i].get_text() for i in range(min(pages, pdf.page_count)))


def parse_date(text: str) -> str:
    """'September 30, 2026' -> '2026-09-30'"""
    return datetime.strptime(re.sub(r"\s+", " ", text), "%B %d, %Y").strftime("%Y-%m-%d")


def fiscal_year_of(period_end: str, fiscal_year_end: str | None) -> int:
    """The fiscal year a quarter end belongs to. fiscal_year_end: the period end of that company's 10-K (only month-day is used, any year).

    Valero (Dec 31): 2026-09-30 -> FY2026.  Lam (end of June): 2026-09-27 -> FY2027 (the year ending June 2027).
    AMAT (end of October): 2026-07-26 -> FY2026.  Without a 10-K yet, use the calendar year (the user can correct it).
    """
    year, month, day = (int(x) for x in period_end.split("-"))
    if not fiscal_year_end:
        return year
    fe_month, fe_day = (int(x) for x in fiscal_year_end.split("-")[1:])
    # Near the fiscal year end (±7 days) the date moves a few days each year because of 52/53-week fiscal years: the same month counts as the same year
    return year if (month, day) <= (fe_month, fe_day) or month == fe_month else year + 1


def detect_cover(text: str) -> dict:
    """Values read from the cover text, and a list of items that could not be read (missing)."""
    out = {"doc_type": None, "fiscal_year": None, "period_end": None, "company_name": None}
    quarter = QUARTER_END.search(text)
    form_q = FORM_10Q.search(text)
    form = FORM_10K.search(text)
    # Check 10-Q first: 'annual report on Form 10-K' can appear near a 10-Q cover.
    # Only treat it as a 10-Q if the quarter-end sentence is there too (to tell it apart from a 10-K mentioning a 10-Q)
    if form_q and quarter:
        out["doc_type"] = "10-Q/A" if form_q.group(1) else "10-Q"
        out["period_end"] = parse_date(quarter.group(1))
        # fiscal_year is not on the cover: it needs to know when the company's fiscal year ends (uploads.py)
    elif form:
        out["doc_type"] = "10-K/A" if form.group(1) else "10-K"  # amended filings (/A) are kept distinct
    elif PROXY.search(text):
        out["doc_type"] = "DEF 14A"

    if out["doc_type"] != "10-Q" and (m := FY_END.search(text)):
        out["period_end"] = parse_date(m.group(1))
        # Fiscal year = the year of the end date. Both AMAT (end of October) and Lam (end of June) follow this rule.
        # Some retailers ending in January-February use the prior year's number: so the user can correct it
        out["fiscal_year"] = int(out["period_end"][:4])

    lines = [ln.strip() for ln in text.splitlines()]
    for i, line in enumerate(lines):
        if NAME_MARK.search(line):
            above = [ln for ln in lines[:i] if ln]  # the non-empty line right above the mark is the company name
            out["company_name"] = above[-1] if above else None
            break

    out["missing"] = [k for k, v in out.items() if v is None]
    return out


SIGNATURES = re.compile(r"^\s*(POWER OF ATTORNEY AND )?SIGNATURES?\s*$", re.IGNORECASE | re.MULTILINE)
EXHIBIT_START = re.compile(r"^\s*Exhibit\s+\d+(\.\d+)?\b", re.IGNORECASE)


def first_lines(text: str, n: int = 3) -> list[str]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and ln.strip() != "Table of Contents"]
    return lines[:n]


def exhibit_start_page(page_texts: list[str]) -> int | None:
    """The page where exhibits start (counted from 1). None if not found.

    A 10-K ends with Item 15 -> the Exhibit Index -> the signature page -> the exhibits.
    The index only says 'what is attached'; it is not an exhibit. So look for the first page after the signatures
    that starts with an exhibit number like 'Exhibit 21'. (AMAT FY2025: index p84, signatures p87, Exhibit 21 p88)
    """
    signed = None
    for i, text in enumerate(page_texts):
        if signed is None:
            if any(SIGNATURES.match(ln) for ln in first_lines(text)):
                signed = i
            continue
        if any(EXHIBIT_START.match(ln) for ln in first_lines(text, 2)):
            return i + 1
    return None


def name_key(name: str) -> str:
    """'Applied Materials, Inc.' -> 'applied materials',  'LAM RESEARCH CORPORATION' -> 'lam research'"""
    words = re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()
    return " ".join(w for w in words if w not in SUFFIXES)


# Companies whose everyday name differs from the legal name on filings (beta feedback round 2: an Alphabet 10-Q in a 'Google' folder).
# Compared after mapping to the same name key. This table reduces warnings; it is not a company list: only cases that really caused confusion go in
ALIASES = {"google": "alphabet", "facebook": "meta platforms"}


def same_company(cover_name: str | None, folder_name: str) -> bool:
    """Do the cover's company and the folder's company look the same. If it could not be read, do not judge (True)."""
    if not cover_name:
        return True
    a, b = (ALIASES.get(k, k) for k in (name_key(cover_name), name_key(folder_name)))
    return bool(a and b) and (a == b or a in b or b in a)


if __name__ == "__main__":
    import pymupdf

    for path in sys.argv[1:]:
        pdf = pymupdf.open(path)
        print(path, detect_cover(cover_text(pdf)), "exhibits from page",
              exhibit_start_page([page.get_text() for page in pdf]))