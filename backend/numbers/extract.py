"""Financial statement table chunks -> (doc_id, statement, item, period, value) number table.

Principle: code, not the LLM, reads and calculates numbers. The numbers extracted here build 7-2's bridge (change decomposition).

Usage:
    uv run --project backend python backend/numbers/extract.py --doc amat-10k-fy2025 --doc amat-10k-fy2024

Input: table chunks in data/chunks/<doc_id>/llamaparse.jsonl (LlamaParse markdown tables)
Output: the facts table in data/numbers.db (SQLite)
Scope: income statement (income_statement), cash flow statement (cash_flow: only the rows needed)
"""

import argparse
from datetime import datetime
import json
import re
import sqlite3
from contextlib import closing
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
from paths import LABEL_MAP, NUMBERS_DB as DB_PATH  # noqa: E402 - same file as bridge.py (Phase 11-2)
from registry import chunks_path, get_doc  # noqa: E402

YEAR = re.compile(r"^(?:fy\s?)?(20\d{2})$", re.IGNORECASE)

# Income statement source label -> normalized key.
# Why separate keys: so items compare as the same even when wording varies slightly by year (or company).
# Rows under a section come in as "section: label" (Basic appears under both EPS and share count).
INCOME_STATEMENT_ITEMS = {
    "Net revenue": "net_revenue",
    "Cost of products sold": "cost_of_products_sold",
    "Gross profit": "gross_profit",
    "Operating expenses: Research, development and engineering": "rd_e",
    "Operating expenses: Marketing and selling": "marketing_selling",
    "Operating expenses: General and administrative": "general_admin",
    "Operating expenses: Restructuring charges": "restructuring",
    # The FY2024 10-K used this name for the same kind of expense (2022's (4) = reversal of a prior allowance).
    # They must share a key to compare across years. The source label stays as is in the label column.
    "Operating expenses: Severance and related charges": "restructuring",
    "Operating expenses: Total operating expenses": "total_operating_expenses",
    "Income from operations": "operating_income",
    "Interest expense": "interest_expense",
    "Interest and other income (expense), net": "other_income_net",
    "Income before income taxes": "pretax_income",
    "Provision for income taxes": "tax_provision",
    "Net income": "net_income",
    "Earnings per share: Basic": "eps_basic",
    "Earnings per share: Diluted": "eps_diluted",
    "Weighted average number of shares: Basic": "shares_basic",
    "Weighted average number of shares: Diluted": "shares_diluted",
    # --- Other companies' wording (Phase 9-3, Lam Research). The keys set for AMAT are used as common items ---
    "Revenue": "net_revenue",
    "Net sales": "net_revenue",
    "Total net revenue": "net_revenue",
    # When cost of sales has several lines, "Total" is cost of sales. The others get separate reference keys (pitfall ②)
    "Total cost of goods sold": "cost_of_products_sold",
    "Cost of goods sold": "cost_of_goods_sold_before_restructuring",
    "Restructuring charges, net - cost of goods sold": "restructuring_in_cost_of_goods_sold",
    "Cost of revenue": "cost_of_products_sold",
    "Cost of sales": "cost_of_products_sold",
    # Lam's "Gross margin" is a dollar amount (a % at AMAT). Values with % in the income statement table are filtered separately (pitfall ③)
    "Gross margin": "gross_profit",
    "Research and development": "rd_e",
    # AMAT has two lines (marketing_selling, general_admin), Lam one. A combined line maps to sg_a
    "Selling, general, and administrative": "sg_a",
    "Selling, general and administrative": "sg_a",
    "Restructuring charges, net - operating expenses": "restructuring",
    "Total operating expenses": "total_operating_expenses",
    "Operating income": "operating_income",
    "Other income (expense), net": "other_income_net",
    "Income tax expense": "tax_provision",  # some companies write it in parentheses (negative): the arithmetic check decides the sign (pitfall ④)
    "Net income per share: Basic": "eps_basic",
    "Net income per share: Diluted": "eps_diluted",
    "Number of shares used in per share calculations: Basic": "shares_basic",
    "Number of shares used in per share calculations: Diluted": "shares_diluted",
    # --- Apple (beta feedback, 2026-12). Revenue and cost are split into Products/Services lines, and "Total" is the sum.
    # Matched on the label without its section ("Net sales: Total net sales" -> "Total net sales"). The two lines are for reference and get no key
    "Total net sales": "net_revenue",
    "Total cost of sales": "cost_of_products_sold",
    "Other income/(expense), net": "other_income_net",
    "Income before provision for income taxes": "pretax_income",
    "Shares used in computing earnings per share: Basic": "shares_basic",
    "Shares used in computing earnings per share: Diluted": "shares_diluted",
    # --- Alphabet (beta feedback round 2, 2026-12). Plural Revenues; costs sit under a "Costs and expenses:" section.
    # "Total costs and expenses" includes cost of revenues, so it is not the operating expense key (total_operating_expenses): no key
    "Revenues": "net_revenue",
    "Cost of revenues": "cost_of_products_sold",
    "Sales and marketing": "marketing_selling",
    "General and administrative": "general_admin",
    "Basic net income per share": "eps_basic",  # the source says "... (Note 12)": clean_label strips the note number
    "Diluted net income per share": "eps_diluted",
    # --- Broadcom (beta feedback round 4, 2026-12). Cost of revenue is split into four lines plus a total, and the first
    # line is called "Cost of products sold": AMAT's name for its WHOLE cost of sales. Without its section it would take the
    # total key (5,892 instead of 10,372). The full labels (with section) are matched first, so they are listed here
    "Cost of revenue: Total cost of revenue": "cost_of_products_sold",
    "Cost of revenue: Cost of products sold": "cost_component",
    "Cost of revenue: Cost of subscriptions and services": "cost_component",
    "Cost of revenue: Amortization of acquisition-related intangible assets": "cost_component",
    "Cost of revenue: Restructuring charges": "cost_component",
    "Amortization of acquisition-related intangible assets": "depreciation_amortization",
    "Restructuring, impairment and disposal charges": "restructuring",
    "Income from continuing operations before income taxes": "pretax_income",
    "Provision for (benefit from) income taxes": "tax_provision",
    "Loss from discontinued operations, net of income taxes": "discontinued_operations",
    "Dividends on preferred stock": "preferred_dividends",
    "Net income attributable to common stock": "net_income_attributable",
    "Net income per share attributable to common stock: Basic": "eps_basic",
    "Net income per share attributable to common stock: Diluted": "eps_diluted",
    "Weighted-average shares used in per share calculations: Basic": "shares_basic",
    "Weighted-average shares used in per share calculations: Diluted": "shares_diluted",
    # Broadcom FY2023 on: renamed lines, and EPS split into continuing / discontinued / net per share (the last is EPS)
    "Restructuring and other charges": "restructuring",
    "Other income, net": "other_income_net",
    "Basic income per share: Net income per share": "eps_basic",
    "Diluted income per share: Net income per share": "eps_diluted",
    "Basic income per share attributable to common stock: Net income per share": "eps_basic",  # FY2024 wording
    "Diluted income per share attributable to common stock: Net income per share": "eps_diluted",
}

# A section label row ("Operating expenses:", "Cost of sales:") ends at that section's total row ("Total …").
# Income from operations after Total operating expenses, and Asset impairment loss after Total cost of sales, are outside the section
def ends_section(label: str) -> bool:
    return label.lower().startswith("total ")

# The cash flow statement has over 40 rows. Only rows used by the bridge and questions are picked; the rest are skipped silently.
# Section labels nest ("Adjustments ...:" under "Cash flows from operating activities:"),
# so match on the last label without sections. A cash flow statement never has two rows with the same name.
CASH_FLOW_ITEMS = {
    "Net income": "net_income",
    "Depreciation and amortization": "depreciation_amortization",
    "Deferred income taxes": "deferred_income_taxes",
    "(Gain) loss and impairments on investments, net": "investment_gains_losses",
    "Share-based compensation": "share_based_compensation",
    "Cash provided by operating activities": "operating_cash_flow",
    "Capital expenditures": "capital_expenditures",
    "Cash used in investing activities": "investing_cash_flow",
    "Common stock repurchases": "share_repurchases",
    "Payments of dividends to stockholders": "dividends_paid",
    "Cash used in financing activities": "financing_cash_flow",
    # Lam Research
    "Equity-based compensation expense": "share_based_compensation",
    "Net cash provided by operating activities": "operating_cash_flow",
    "Capital expenditures and intangible assets": "capital_expenditures",
    "Net cash used for investing activities": "investing_cash_flow",
    "Treasury stock purchases": "share_repurchases",
    "Dividends paid": "dividends_paid",
    "Net cash used for financing activities": "financing_cash_flow",
    # Apple
    "Share-based compensation expense": "share_based_compensation",
    "Cash generated by operating activities": "operating_cash_flow",
    "Payments for acquisition of property, plant and equipment": "capital_expenditures",
    "Cash generated by/(used in) investing activities": "investing_cash_flow",
    "Repurchases of common stock": "share_repurchases",
    "Payments for dividends and dividend equivalents": "dividends_paid",
}

# --- Common items (Phase 10-1b) ----------------------------------------------------------------
# Labels not in the dictionary are mapped by the LLM to one of these (label_map.py). The LLM reads the descriptions.
# Cost components and operating expense items were added for companies like refiners (Valero) that have no gross profit line and split costs
CANONICAL = {
    "income_statement": {
        "net_revenue": "Total revenue / net sales for the year",
        "cost_of_products_sold": "TOTAL cost of revenue / cost of sales (the total line when the cost is split)",
        "cost_component": "One component line inside a split cost of sales section (materials, other taxes, "
                          "operating expenses or depreciation reported inside cost of sales)",
        "gross_profit": "Gross profit or gross margin in DOLLARS (never a percentage)",
        "rd_e": "Research and development expense",
        "sg_a": "Selling, general and administrative expense reported as ONE line",
        "marketing_selling": "Marketing and selling expense when reported separately from G&A",
        "general_admin": "General and administrative expense when reported separately from selling",
        "restructuring": "Restructuring, severance or related charges in operating expenses",
        "impairment": "Asset or goodwill impairment loss reported as its own operating line",
        "depreciation_amortization": "Depreciation and amortization reported as its own operating line, "
                                     "outside cost of sales",
        "other_operating_expenses": "Other operating expenses (a small residual operating line)",
        "total_operating_expenses": "Total operating expenses",
        "operating_income": "Operating income / income from operations",
        "interest_expense": "Interest expense (net of capitalized interest)",
        "other_income_net": "Other income or expense, net (non-operating)",
        "pretax_income": "Income before income taxes",
        "tax_provision": "Income tax expense / provision for income taxes",
        "discontinued_operations": "Income or loss from discontinued operations, net of tax (between continuing "
                                   "operations and net income)",
        "net_income": "Net income of the whole consolidated group (before noncontrolling interests)",
        "noncontrolling_interests": "Net income attributable to noncontrolling interests (subtracted)",
        "preferred_dividends": "Dividends on preferred stock (subtracted to reach net income attributable to common stock)",
        "net_income_attributable": "Net income attributable to the company's own stockholders",
        "eps_basic": "Basic earnings per share",
        "eps_diluted": "Diluted earnings per share (assuming dilution)",
        "shares_basic": "Weighted-average basic shares outstanding",
        "shares_diluted": "Weighted-average diluted shares outstanding (assuming dilution)",
    },
    "cash_flow": {
        "net_income": "Net income (first line of operating activities)",
        "depreciation_amortization": "Depreciation and amortization (operating adjustment)",
        "share_based_compensation": "Share- or equity-based compensation (operating adjustment)",
        "operating_cash_flow": "Net cash provided by operating activities (the total)",
        "capital_expenditures": "Capital expenditures for property, plant and equipment of the company itself "
                                "(the main capex line, not of variable interest entities, not turnaround costs)",
        "investing_cash_flow": "Net cash used in / provided by investing activities (the total)",
        "share_repurchases": "Purchases of the company's own common stock (buybacks, treasury stock)",
        "dividends_paid": "Dividends paid to common stockholders",
        "financing_cash_flow": "Net cash used in / provided by financing activities (the total)",
    },
}
# Mapping to this key requires one of these words in the label. It prevents mistakes the arithmetic check cannot catch:
# swapping SG&A and other operating expense still passes the operating income check (both are subtracted)
KEY_HINTS = {
    "net_revenue": r"revenue|sales", "cost_of_products_sold": r"total cost|cost of (sales|revenue|goods|products)",
    "gross_profit": r"gross", "rd_e": r"research", "sg_a": r"selling.*administrative",
    "marketing_selling": r"marketing|selling", "general_admin": r"administrative", "restructuring": r"restructur|severance",
    "impairment": r"impairment", "depreciation_amortization": r"depreciation|amortization",
    "other_operating_expenses": r"other operating", "interest_expense": r"interest",
    "other_income_net": r"other income|other \(expense\)|other, net", "pretax_income": r"before (provision for )?income tax",
    "tax_provision": r"income tax", "noncontrolling_interests": r"noncontrolling|minority",
    "preferred_dividends": r"preferred", "discontinued_operations": r"discontinued",
    "net_income_attributable": r"attributable to (?!noncontrolling)", "eps_basic": r"per (common )?share|earnings per",
    "eps_diluted": r"dilut", "shares_basic": r"shares", "shares_diluted": r"shares.*dilut|dilut.*shares",
    "operating_cash_flow": r"operating activities", "investing_cash_flow": r"investing activities",
    "financing_cash_flow": r"financing activities", "capital_expenditures": r"capital expenditure|property",
    "share_repurchases": r"repurchase|treasury|purchases of common", "dividends_paid": r"dividend",
    "share_based_compensation": r"compensation", "net_income": r"net income",
}


def hint_ok(item: str, label: str) -> bool:
    pattern = KEY_HINTS.get(item)
    return pattern is None or re.search(pattern, label, re.IGNORECASE) is not None


PER_SHARE = {"eps_basic", "eps_diluted"}
RATIOS: set = set()  # items written in % (no ratios are read from the statements yet)
SHARES = {"shares_basic", "shares_diluted"}


def unit_of(item: str, scale: str) -> str:
    """scale: 'millions' | 'thousands' (read from "(in thousands ...)" above the table, pitfall ⑤)."""
    if item in PER_SHARE:
        return "USD_per_share"
    return f"shares_{scale}" if item in SHARES else f"USD_{scale}"


# Catches both "(in thousands, ...)" (AMAT, Lam) and "(millions of dollars, ...)" (Valero)
SCALE = re.compile(r"\(\s*(?:in\s+)?(thousands|millions|billions)", re.IGNORECASE)


def detect_scale(chunks: list[dict], default: str = "millions") -> str:
    """Look for '(in thousands' in the statement chunk's title or body, or in other chunks on the same page."""
    for c in chunks:
        for text in (c.get("heading") or "", c.get("text") or ""):
            if m := SCALE.search(text):
                return m.group(1).lower()
    return default


def parse_number(cell: str) -> float | None:
    """One table cell as a number. None if it is not a number.

    "$ 28,368" -> 28368   "(792)" -> -792   "—" -> 0   "48.7 %" -> 48.7   "" -> None
    """
    s = cell.replace("$", "").replace(",", "").replace("%", "").replace("\xa0", " ").strip()
    if s in {"—", "–", "-"}:  # a dash means "no amount" = 0
        return 0.0
    negative = s.startswith("(") and s.endswith(")")  # accounting notation: parentheses = negative
    s = s.strip("()").strip()
    try:
        value = float(s)
    except ValueError:
        return None
    return -value if negative else value


def split_row(line: str) -> list[str]:
    """'| a | b | c |' -> ['a', 'b', 'c']"""
    return [c.strip() for c in line.strip().strip("|").split("|")]


def is_table_line(line: str) -> bool:
    return line.strip().startswith("|")


def is_separator(cells: list[str]) -> bool:
    return all(set(c) <= set("-: ") for c in cells)


DATE_YEAR = re.compile(r"^[A-Z][a-z]+\.? \d{1,2}, (20\d{2})$")  # 'June 29, 2025' (Lam cash flow statement)
ANY_YEAR = re.compile(r"\b(20\d{2})\b")


def find_years(cells: list[str]) -> list[int] | None:
    """If this is a header row, return the year for each column.

    ['Fiscal Year','2025','2024','2023'] -> [2025, 2024, 2023]
    ['', 'June 29, 2025', 'June 30, 2024', 'June 25, 2023'] -> [2025, 2024, 2023]
    """
    years = [YEAR.match(c.strip()) or DATE_YEAR.match(c.strip()) for c in cells[1:]]
    if years and all(years):
        return [int(m.group(1)) for m in years]
    # 'Year Ended December 31,<br/>2025' (Valero): if a cell holds exactly one year, that is the cell's year.
    # Lam's shape, with all three years written in every cell, is not caught here; repair_header handles it
    found = [ANY_YEAR.findall(re.sub(r"<[^>]+>", " ", c)) for c in cells[1:]]
    if found and all(len(set(f)) == 1 for f in found):
        return [int(f[0]) for f in found]
    return None


def repair_header(cells: list[str]) -> tuple[list[int], list[str] | None] | None:
    """When the parser merged the header row and the first data row into one row (Lam income statement).

    '| June 29, …, 2025 2024 2023<br/>Revenue | Year Ended<br/>…<br/>$ 18,435,591 | … |'
    -> years [2025, 2024, 2023] and the recovered first row ['Revenue', '$ 18,435,591', …]

    Every cell lists all three years, so "this cell's year" is unknown. Instead, the order of the years = the order of the value columns.
    If the number of years and value columns differ, do not guess (None).
    """
    if not any("<br/>" in c for c in cells):
        return None
    heads = [c.rsplit("<br/>", 1)[0] if "<br/>" in c else c for c in cells]
    years = list(dict.fromkeys(int(y) for y in ANY_YEAR.findall(" ".join(heads))))  # keep order, drop duplicates
    if len(years) != len(cells) - 1:
        return None
    tails = [c.rsplit("<br/>", 1)[1].strip() if "<br/>" in c else "" for c in cells]
    first_row = tails if tails[0] and any(parse_number(t) is not None for t in tails[1:]) else None
    return years, first_row


FOOTNOTE = re.compile(r"\s*\((?:[a-z]|\d{1,2}|note \d{1,2})\)$", re.IGNORECASE)  # 'Revenues (a)', '... (Note 12)'


def clean_label(label: str) -> str:
    label = re.sub(r"\s+", " ", label.replace("*", "").replace("\\_", "_")).strip()
    return FOOTNOTE.sub("", label)


# Column periods (Phase 10-6): a 10-Q shows the same year twice ('3 months 2026', '9 months 2026'). The year alone cannot tell them apart
DURATION = re.compile(r"\b(three|six|nine|twelve)\s+months\b", re.IGNORECASE)
MONTH_COUNT = {"three": 3, "six": 6, "nine": 9, "twelve": 12}
COLUMN_DATE = re.compile(r"\b([A-Z][a-z]+)\.?\s+(\d{1,2}),?\s+(20\d{2})\b")


def column_info(cell: str, year: int) -> dict:
    """One header cell -> {year, months, end}. 'Nine Months Ended September 30,<br/>2026' -> (2026, 9, '2026-09-30').

    Without a period length it is one year (12) (10-K). The period end is read only when a cell holds one year: in a header like Lam's,
    where every cell lists all three years' dates, which date belongs to this column is unknown (no guessing).
    """
    text = re.sub(r"<[^>]+>", " ", cell)
    duration = DURATION.search(text)
    end = None
    if len(set(ANY_YEAR.findall(text))) == 1 and (d := COLUMN_DATE.search(text)) and int(d.group(3)) == year:
        try:
            end = datetime.strptime(f"{d.group(1)[:3]} {d.group(2)} {d.group(3)}", "%b %d %Y").strftime("%Y-%m-%d")
        except ValueError:
            end = None
    return {"year": year, "months": MONTH_COUNT[duration.group(1).lower()] if duration else 12, "end": end}


HEADER_ROWS = 3  # a header can span several rows (a 'Year Ended' row + a date row). Beyond this it is not a header


def table_years(text: str) -> list[int] | None:
    """The years read from the table header (None if there are none)."""
    columns = table_columns(text)
    return [c["year"] for c in columns] if columns else None


def table_columns(text: str) -> list[dict] | None:
    """The columns read from the table header [{year, months, end}] (None if none). Passed on to the next chunk of a split table."""
    return header(text)[0]


def fill_right(cells: list[str]) -> list[str]:
    """Fill empty header cells with the value to their left (the first cell, the label column, stays). Markdown has no merged cells."""
    out, last = list(cells[:1]), ""
    for c in cells[1:]:
        last = c if c.strip() else last
        out.append(last)
    return out


def header(text: str) -> tuple[list[dict] | None, list[list[str]]]:
    """(columns, data rows). If no header row is found, columns is None and every row is a data row."""
    lines = [cells for cells in (split_row(ln) for ln in text.splitlines() if is_table_line(ln))
             if not is_separator(cells)]
    for i, cells in enumerate(lines[:HEADER_ROWS]):
        if years := find_years(cells):
            # The period length ('Three Months') is in the year cell or the header row above it.
            # The row above fills merged cells to the right: if 'Three Months Ended March 31,' is written only in the first column and the next
            # is empty, both are three months (Alphabet 10-Q). Unfilled, the second column was read as one year (12 months)
            above = [fill_right(row) for row in lines[:i]]
            columns = []
            for j, y in enumerate(years, start=1):
                text_j = " ".join([cells[j]] + [row[j] for row in above if j < len(row)])
                info = column_info(text_j, y)
                info["end"] = column_info(cells[j], y)["end"] or info["end"]
                columns.append(info)
            return columns, lines[i + 1:]
        if fixed := repair_header(cells):  # header row and first data row merged
            years, first = fixed
            return [{"year": y, "months": 12, "end": None} for y in years], ([first] if first else []) + lines[i + 1:]
    return None, lines


def parse_table(text: str, fallback_years: list | None = None) -> list[dict]:
    """One markdown table -> [{"label", "period", "months", "period_end", "value", "percent"}, ...]

    - Find the year columns in the header rows (the first few lines). If not found, use fallback_years (the previous chunk of the same table),
      and without that an empty list (it is not a table by year).
    - A row with no values ("Operating expenses:") is a section label: it is prefixed to the labels of the rows below.
    """
    columns, data = header(text)
    if columns is None:
        if not fallback_years:
            return []
        # Columns from the previous chunk (older callers pass a list of years)
        columns = [c if isinstance(c, dict) else {"year": c, "months": 12, "end": None} for c in fallback_years]
    section = ""
    rows = []
    for cells in data:
        label, values = clean_label(cells[0]), cells[1:]
        if not label:
            continue
        numbers = [parse_number(v) for v in values]
        if all(n is None for n in numbers):  # section label row
            section = label.rstrip(":") + ":"
            continue
        full_label = f"{section} {label}" if section else label
        for col, value, raw in zip(columns, numbers, values):
            if value is not None:
                row = {"label": full_label, "period": col["year"], "value": value, "percent": "%" in raw}
                if col["months"] != 12 or col["end"]:  # the old 10-K shape (year only) stays as is
                    row.update(months=col["months"], period_end=col["end"])
                rows.append(row)
        if ends_section(label):
            section = ""
    return rows


# Signals for finding a financial statement by content. Words common to every company, independent of the label dictionary
# (counting by dictionary misses a new company's tables: Valero had only 3 labels that mapped)
SIGNATURES = {
    "income_statement": {
        "revenue": r"^(total )?(net )?(revenues?|sales)\b", "cost": r"\bcost of\b", "operating": r"operating income|income from operations",
        "tax": r"income tax", "net_income": r"^net income\b", "per_share": r"per (common )?share|earnings per",
        "shares": r"weighted.average|shares used|number of shares",
    },
    "cash_flow": {
        "operating": r"operating activities", "investing": r"investing activities", "financing": r"financing activities",
        "capex": r"capital expenditure|acquisition of property", "net_income": r"^net income\b", "returns": r"dividend|repurchase|treasury",
        "end": r"end of (the )?(year|period)|ending balance",
    },
}
# Last-line signals of a table. Seeing one means the table has ended: do not append the next page
END_SIGNATURE = {"income_statement": "shares", "cash_flow": "end"}
# All these signals are required for a candidate. An MD&A summary table has revenue and operating income but no share count
REQUIRED_SIGNATURES = {"income_statement": {"revenue", "net_income", "per_share", "shares"},
                       "cash_flow": {"operating", "capex", "net_income"}}


def find_by_content(chunks: list[dict], statement: str) -> list[dict]:
    """When the title does not find it: the tables on the page with the most statement-like words (for Lam and Valero a unit line took the title's place).

    EPS tables in the notes and MD&A summary tables also have 'Net income' and 'per share'. So signals are counted per page,
    not per table, and among pages with every required signal the one with the most wins. The arithmetic check makes the final call.
    """
    if isinstance(statement, dict):  # old call: back when a label dictionary was passed (Phase 9)
        statement = "cash_flow" if statement is CASH_FLOW_ITEMS else "income_statement"
    signatures = SIGNATURES[statement]
    by_page: dict[int, set] = {}
    row_count: dict[int, int] = {}
    for c in chunks:
        if c["type"] != "table" or c.get("section", "body") != "body":
            continue
        labels = set()
        for r in parse_table(c["text"]):  # 'Net income per share: Basic' matches whole, 'Cost of sales: Revenues' by its end
            labels |= {r["label"], r["label"].split(": ")[-1]}
        hits = {name for name, pattern in signatures.items()
                if any(re.search(pattern, lab, re.IGNORECASE) for lab in labels)}
        if hits:
            by_page.setdefault(c["page"], set()).update(hits)
            row_count[c["page"]] = row_count.get(c["page"], 0) + len(labels)

    def run_from(page: int) -> tuple[list[int], set]:
        # If the table's last line (cash flow: ending cash; income statement: share count) has not appeared yet, it continues on the next page
        # (the financing section of Lam's cash flow statement). Pages after a finished table (comprehensive income, etc.) are not appended
        pages, have = [page], set(by_page[page])
        while END_SIGNATURE[statement] not in have and pages[-1] + 1 in by_page:
            pages.append(pages[-1] + 1)
            have |= by_page[pages[-1]]
        return pages, have

    # Required signals are counted across continuation pages too: Lam's first page has neither the investing total nor financing
    runs = {p: run_from(p) for p in by_page}
    candidates = {p: r for p, r in runs.items() if REQUIRED_SIGNATURES[statement] <= r[1]}
    if not candidates:
        return []
    # With equal signal counts, the page with more rows (the main table is longer than a summary), then the earlier page
    best = max(candidates, key=lambda p: (len(candidates[p][1]), sum(row_count[q] for q in candidates[p][0]), -p))
    run = candidates[best][0]
    # All tables on those pages: later chunks of a split table have no header row (years), so they were not counted above
    return [c for c in chunks if c["page"] in run and c["type"] == "table" and c.get("section", "body") == "body"]


def find_statement_chunks(chunks: list[dict], heading: str | tuple, statement: str | None = None) -> list[dict]:
    """Table chunks whose title is heading.

    A table may be split by rows and may continue onto the next page ("— (Continued)").
    Return every chunk from the first page for as long as the pages continue without a break.
    (So only the main statement is caught, and the same title appearing much later in the notes does not mix in)
    """
    headings = (heading,) if isinstance(heading, str) else heading
    matches = [c for c in chunks
               if c["type"] == "table" and any(h.lower() in (c.get("heading") or "").lower() for h in headings)
               and c.get("section", "body") == "body"]
    if not matches and statement:
        matches = find_by_content(chunks, statement)
    if not matches:
        return []
    pages = sorted({c["page"] for c in matches})
    run = [pages[0]]
    for p in pages[1:]:
        if p != run[-1] + 1:
            break
        run.append(p)
    return [c for c in matches if c["page"] in run]


HEADINGS = {
    "income_statement": ("STATEMENTS OF OPERATIONS", "STATEMENTS OF INCOME", "STATEMENTS OF EARNINGS"),
    "cash_flow": ("STATEMENTS OF CASH FLOWS",),
}
HAND_ITEMS = {"income_statement": INCOME_STATEMENT_ITEMS, "cash_flow": CASH_FLOW_ITEMS}
# The cash flow statement nests sections, so match on the last label. The income statement uses the full label:
# Valero's 'Depreciation and amortization expense' appears twice, inside cost of sales (3,095) and outside it (63)
BY_LAST_LABEL = {"income_statement": False, "cash_flow": True}
# Keys that can have several lines in one table. Each line is stored separately as cost_component_1, _2 ... (summed in the check)
MULTI = {"cost_component"}


def col(f: dict) -> tuple[int, int]:
    """The column a number belongs to: (fiscal year, months). A 10-K is (2025, 12); a 10-Q has (2026, 3) and (2026, 9) separately."""
    return f["period"], f.get("months") or 12


def col_name(c: tuple[int, int]) -> str:
    return str(c[0]) if c[1] == 12 else f"{c[0]} ({c[1]} months)"


def read_statement(chunks: list[dict], statement: str, fiscal_year: int | None = None) -> list[dict]:
    """The rows of one statement (before keys are attached). Row = {label, period, months, value, percent, page, chunk_id, scale}.

    period = fiscal year. The header year is the calendar year of the period end, so for 10-Qs of companies whose fiscal year differs from the calendar it differs
    (Lam's September 2026 quarter = FY2027). Given fiscal_year (the document's fiscal year), the latest column is aligned to that year.
    """
    found = find_statement_chunks(chunks, HEADINGS[statement], statement)
    scale = detect_scale(found + [c for c in chunks if c["page"] in {f["page"] for f in found}])
    rows, columns = [], None
    for chunk in found:  # chunk order = table order. Later chunks of a split table inherit the previous chunk's columns
        columns = table_columns(chunk["text"]) or columns
        for row in parse_table(chunk["text"], fallback_years=columns):
            # lookup: the label used to find the key. The stored label is the source as is (with sections)
            lookup = row["label"].split(": ")[-1] if BY_LAST_LABEL[statement] else row["label"]
            rows.append({**row, "lookup": lookup, "page": chunk["page"], "chunk_id": chunk["chunk_id"], "scale": scale})
    if fiscal_year and rows:
        shift = fiscal_year - max(r["period"] for r in rows)
        for r in rows:
            r["period"] += shift
    return rows


def map_rows(rows: list[dict], doc_id: str, statement: str, items: dict[str, str],
             trusted: set[str] | frozenset = frozenset()) -> tuple[list[dict], dict[str, dict], list[str]]:
    """Attach keys to rows. (facts, rows without a key {label: {year: value}}, conflict errors).

    trusted: labels a person checked (the code's dictionary). Two labels outside the dictionary giving the same key different values is a conflict:
    if the LLM calls both 'VIE capital expenditures' and 'corporate capital expenditures' capital_expenditures, one silently disappears.
    """
    facts, lookups, unknown, components = [], [], {}, {}
    for row in rows:
        lookup = row.get("lookup", row["label"])
        item = items.get(lookup)
        if item is None and ": " in lookup and len(lookup.split(": ", 1)[1].split()) >= 2:
            # When a split chunk repeats the previous chunk's section line (Valero c0240, 10-Q c0011:
            # 'Cost of sales: Less: Net income (loss) attributable to noncontrolling interests').
            # if the label without the section is a known label, use it. Not for one word like 'Basic': which table's Basic is unknown.
            # A wrong match is caught by the checks (operating income, net income)
            item = items.get(lookup.split(": ", 1)[1])
        if item is None:
            unknown.setdefault(lookup, {})[col_name(col(row))] = row["value"]
            continue
        if row["percent"] and item not in RATIOS:  # an amount item with % attached is a different table (pitfall ③)
            continue
        if item in MULTI:
            item = f"{item}_{components.setdefault(lookup, len(components) + 1)}"
        facts.append({
            "doc_id": doc_id, "statement": statement, "item": item,
            "label": row["label"], "period": row["period"], "months": col(row)[1],
            "period_end": row.get("period_end"), "value": row["value"],
            "unit": unit_of(item, row["scale"]),
            "page": row["page"], "chunk_id": row["chunk_id"],
        })
        lookups.append(lookup)
    conflicts = []
    seen: dict[tuple, tuple] = {}
    for f, lookup in zip(facts, lookups):
        if (f["item"], col(f)) in seen:
            other, other_lookup = seen[(f["item"], col(f))]
            if other_lookup != lookup and abs(other["value"] - f["value"]) > 1.0 \
                    and not {other_lookup, lookup} <= set(trusted):
                conflicts.append(f"{doc_id} {col_name(col(f))} {f['item']}: two rows "
                                 f"('{other_lookup}' {other['value']:,.0f}, '{lookup}' {f['value']:,.0f})")
        seen[(f["item"], col(f))] = (f, lookup)
    # A split table repeating its header can show the same number twice: keep one per (item, column)
    unique = {(f["item"], col(f)): f for f in facts}
    return list(unique.values()), unknown, sorted(set(conflicts))


def extract_statement(chunks: list[dict], doc_id: str, statement: str, items: dict[str, str] | None = None,
                      fiscal_year: int | None = None) -> tuple[list[dict], dict[str, dict], list[str]]:
    hand = HAND_ITEMS[statement]
    items = items if items is not None else hand
    rows = read_statement(chunks, statement, fiscal_year)
    facts, unknown, conflicts = map_rows(rows, doc_id, statement, items, set(hand))
    if statement == "income_statement":
        facts = normalize_signs(facts)
    return facts, unknown, conflicts


def extract_income_statement(chunks: list[dict], doc_id: str, items: dict[str, str] | None = None) -> list[dict]:
    return extract_statement(chunks, doc_id, "income_statement", items)[0]


def extract_cash_flow(chunks: list[dict], doc_id: str, items: dict[str, str] | None = None) -> list[dict]:
    return extract_statement(chunks, doc_id, "cash_flow", items)[0]


# Checks that decide signs: (item, result, [(sign, item)...]). Flip this item only if flipping is the only way it adds up.
# No guessing from labels: in some years, as in 'Provision for (benefit from) income taxes', it really is negative (a benefit).
# Storage rule: taxes and interest are positive when they are expenses (AMAT's convention). Noncontrolling interests are positive when that share is a profit
SIGN_RULES = [
    ("tax_provision", "net_income", [(1, "pretax_income"), (-1, "tax_provision"), (1, "discontinued_operations")]),
    # Valero: 'Interest and debt expense' (556) -> 556
    ("interest_expense", "pretax_income", [(1, "operating_income"), (-1, "interest_expense"), (1, "other_income_net")]),
    ("noncontrolling_interests", "net_income_attributable",
     [(1, "net_income"), (-1, "noncontrolling_interests"), (-1, "preferred_dividends")]),
    # Broadcom writes preferred dividends in parentheses: stored positive (a deduction), like taxes and interest
    ("preferred_dividends", "net_income_attributable",
     [(1, "net_income"), (-1, "noncontrolling_interests"), (-1, "preferred_dividends")]),
]
# Parts a company may simply not have: their absence does not stop the sign rule (treated as 0)
SIGN_OPTIONAL = {"other_income_net", "discontinued_operations", "noncontrolling_interests", "preferred_dividends"}


def normalize_signs(facts: list[dict], tolerance: float = 1.0) -> list[dict]:
    v = {(f["item"], col(f)): f for f in facts}
    for item, total, parts in SIGN_RULES:
        for period in {p for (i, p) in v if i == item}:
            needed = [total] + [i for _, i in parts if i != item]
            if any((i, period) not in v and i not in SIGN_OPTIONAL for i in needed):
                continue

            def val(i):
                return v[(i, period)]["value"] if (i, period) in v else 0.0

            def computed():
                return sum(sign * val(i) for sign, i in parts)

            if abs(computed() - val(total)) > tolerance:
                v[(item, period)]["value"] = -v[(item, period)]["value"] + 0.0
                if abs(computed() - val(total)) > tolerance:  # if flipping does not fix it either, leave it: the check reports it
                    v[(item, period)]["value"] = -v[(item, period)]["value"] + 0.0
    return facts


def normalize_tax_sign(facts: list[dict], tolerance: float = 1.0) -> list[dict]:
    """Old name (used by tests)."""
    return normalize_signs(facts, tolerance)


# --- Checks (total = sum of items) ----------------------------------------------

OPEX = ["rd_e", "marketing_selling", "general_admin", "sg_a", "restructuring",
        "impairment", "depreciation_amortization", "other_operating_expenses"]
# (result item, [(sign, item), ...]): result = signed sum of the items
INCOME_STATEMENT_CHECKS = [
    ("gross_profit", [(1, "net_revenue"), (-1, "cost_of_products_sold")]),
    ("cost_of_products_sold", [(1, "cost_of_goods_sold_before_restructuring"),
                              (1, "restructuring_in_cost_of_goods_sold")]),
    ("cost_of_products_sold", [(1, "cost_components")]),  # Valero: the four lines inside cost of sales
    ("total_operating_expenses", [(1, i) for i in OPEX]),
    # Comes straight down from revenue so companies without a gross profit line can be checked too. Holds for AMAT and Lam as well
    ("operating_income", [(1, "net_revenue"), (-1, "cost_of_products_sold")] + [(-1, i) for i in OPEX]),
    ("pretax_income", [(1, "operating_income"), (-1, "interest_expense"), (1, "other_income_net")]),
    ("net_income", [(1, "pretax_income"), (-1, "tax_provision"), (1, "discontinued_operations")]),
    # Common stock's share: minus noncontrolling interests (Valero) and preferred dividends (Broadcom until FY2022)
    ("net_income_attributable", [(1, "net_income"), (-1, "noncontrolling_interests"), (-1, "preferred_dividends")]),
]
# A year (or company) without it may have no row at all -> treated as 0.
# Why 0 is safe: the total is checked too, so a missing row that should be there throws the total off and gets caught
OPTIONAL = set(OPEX) | {"interest_expense", "restructuring_in_cost_of_goods_sold", "noncontrolling_interests",
                        "preferred_dividends", "discontinued_operations"}
# This check is skipped when there are no component items (AMAT writes cost of sales on one line only)
SKIP_IF_NO_PARTS = {"cost_of_products_sold"}
# This check is skipped when the result line is missing (Valero has no gross profit or total operating expense line)
SKIP_IF_NO_TOTAL = {"gross_profit", "total_operating_expenses", "net_income_attributable"}


def check_cross_statement(facts: list[dict], tolerance: float = 1.0) -> list[str]:
    """Is net income the same on the income statement and the cash flow statement. If not, one of them was read wrong."""
    ni = {}
    for f in facts:
        if f["item"] == "net_income":
            ni.setdefault((f["doc_id"], col(f)), {})[f["statement"]] = f["value"]
    errors = []
    for (doc_id, c), by_stmt in sorted(ni.items()):
        if len(by_stmt) == 2 and abs(by_stmt["income_statement"] - by_stmt["cash_flow"]) > tolerance:
            errors.append(f"{doc_id} {col_name(c)} net_income: income statement {by_stmt['income_statement']:,.0f}"
                          f" vs cash flow {by_stmt['cash_flow']:,.0f}")
    return errors


def check_income_statement(facts: list[dict], tolerance: float = 1.0) -> list[str]:
    """Where the checks fail, as a list of strings. Allows up to 1 (million dollars) for rounding."""
    facts = [f for f in facts if f.get("statement", "income_statement") == "income_statement"]
    values = {(f["doc_id"], col(f), f["item"]): f["value"] for f in facts}
    errors = []
    for doc_id, period in sorted({(f["doc_id"], col(f)) for f in facts}):  # period = column (year, months)
        components = [v for (d, p, i), v in values.items() if d == doc_id and p == period
                      and i.startswith("cost_component_")]

        def has(item):
            return bool(components) if item == "cost_components" else (doc_id, period, item) in values

        def get(item):
            if item == "cost_components":
                return sum(components) if components else None
            if (doc_id, period, item) in values:
                return values[(doc_id, period, item)]
            return 0.0 if item in OPTIONAL else None

        for total, parts in INCOME_STATEMENT_CHECKS:
            if total in SKIP_IF_NO_PARTS and not any(has(i) for _, i in parts):
                continue
            if total in SKIP_IF_NO_TOTAL and not has(total):
                continue
            expected = get(total)
            part_values = [get(item) for _, item in parts]
            if expected is None or None in part_values:
                missing = [i for i in [total] + [p for _, p in parts] if get(i) is None]
                errors.append(f"{doc_id} {col_name(period)} {total}: missing {', '.join(missing)}")
                continue
            computed = sum(sign * v for (sign, _), v in zip(parts, part_values))
            # Adding many rounded numbers accumulates error: checks with many items allow a little more
            allowed = max(tolerance, tolerance * len(parts) / 2)
            if abs(computed - expected) > allowed:
                errors.append(f"{doc_id} {col_name(period)} {total}: reported {expected:,.0f} vs computed {computed:,.0f}")
    return errors


# --- Storage ---------------------------------------------------------------------

# period = fiscal year, months = the span the number covers (12 = a year, 3/6/9 = a 10-Q's quarter or year-to-date), period_end = the column's period end.
# A 10-Q shows the same year twice ('3 months 2026', '9 months 2026'): without months in the key, one silently disappears
SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    doc_id     TEXT NOT NULL,
    statement  TEXT NOT NULL,
    item       TEXT NOT NULL,
    label      TEXT NOT NULL,
    period     INTEGER NOT NULL,
    months     INTEGER NOT NULL DEFAULT 12,
    period_end TEXT,
    value      REAL NOT NULL,
    unit       TEXT NOT NULL,
    page       INTEGER NOT NULL,
    chunk_id   TEXT NOT NULL,
    PRIMARY KEY (doc_id, statement, item, period, months)
)
"""
COLUMNS = "doc_id, statement, item, label, period, months, period_end, value, unit, page, chunk_id"


def connect_facts(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """Create the table if missing, and migrate it if it has the old shape (no months).

    SQLite cannot change a PRIMARY KEY with ALTER. So create a new table, copy the old rows, and swap it in.
    Old rows are all one-year 10-K numbers, so months = 12. One transaction: if it fails midway, the old table stays.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(facts)")}
    if columns and "months" not in columns:
        with conn:
            conn.execute("ALTER TABLE facts RENAME TO facts_v1")
            conn.execute(SCHEMA)
            conn.execute(f"INSERT INTO facts ({COLUMNS}) SELECT doc_id, statement, item, label, period, 12, NULL,"
                         " value, unit, page, chunk_id FROM facts_v1")
            conn.execute("DROP TABLE facts_v1")
    conn.execute(SCHEMA)
    return conn


def save(facts: list[dict], db_path: Path = DB_PATH) -> None:
    rows = [{**f, "months": f.get("months") or 12, "period_end": f.get("period_end")} for f in facts]
    with closing(connect_facts(db_path)) as conn, conn:
        # Re-extracting the same document overwrites (INSERT OR REPLACE). Columns are named so it does not break when columns are added
        conn.executemany(
            f"INSERT OR REPLACE INTO facts ({COLUMNS}) VALUES "
            "(:doc_id, :statement, :item, :label, :period, :months, :period_end, :value, :unit, :page, :chunk_id)",
            rows,
        )


def replace_facts(doc_id: str, facts: list[dict], db_path: Path = DB_PATH) -> None:
    """For the upload pipeline: delete this document's numbers and insert them again (INSERT OR REPLACE alone leaves old rows)."""
    with closing(connect_facts(db_path)) as conn, conn:
        conn.execute("DELETE FROM facts WHERE doc_id = ?", (doc_id,))
    if facts:
        save(facts, db_path)


# Missing these items is a 'silent gap': the checks only compare numbers that are present, so a whole missing table goes unnoticed
REQUIRED = {
    "income_statement": ["net_revenue", "operating_income", "pretax_income", "tax_provision", "net_income",
                         "eps_diluted", "shares_diluted"],
    "cash_flow": ["net_income", "operating_cash_flow", "capital_expenditures", "share_repurchases"],
}


def check_coverage(facts: list[dict]) -> list[str]:
    """Are the required items present in the latest two years (the bridge and dashboard compare two years)."""
    gaps = []
    for statement, items in REQUIRED.items():
        mine = [f for f in facts if f["statement"] == statement]
        if not mine:
            gaps.append(f"{statement.replace('_', ' ')} not found")
            continue
        # The latest two years for each period length (10-K: 12 months; 10-Q: 3 and 9 months. A 10-Q cash flow statement has year-to-date only)
        columns = []
        for months in sorted({col(f)[1] for f in mine}):
            columns += sorted({col(f) for f in mine if col(f)[1] == months})[-2:]
        have = {(f["item"], col(f)) for f in mine}
        if statement == "income_statement" and not any(f["item"].startswith("shares_") for f in mine):
            # Some companies report share counts only in the notes, not on the income statement (Alphabet: Note 12). With no share count line
            # in the table at all, it is not missing but that company's table shape. If there is at least one line and diluted is missing, then it is missing
            items = [i for i in items if not i.startswith("shares_")]
        missing = [f"{i} {col_name(c)}" for i in items for c in columns if (i, c) not in have]
        if missing:
            gaps.append(f"{statement.replace('_', ' ')} missing {', '.join(missing)}")
    return gaps


# --- Labels never seen before: LLM mapping (Phase 10-1b, decision 043) ------------------------------------
# The LLM only answers 'which key is this label'. Code reads the numbers from the table, and the checks decide whether to accept.
# Accepted mappings are saved to a file: from the next document the same label is read without the LLM, and a person can open it
LABEL_MAP_PATH = LABEL_MAP
STATEMENTS = ("income_statement", "cash_flow")


def load_label_map(path: Path = LABEL_MAP_PATH) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {s: {} for s in STATEMENTS}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {s: dict(data.get(s, {})) for s in STATEMENTS}


def save_label_map(learned: dict[str, dict[str, str]], path: Path = LABEL_MAP_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {s: dict(sorted(learned.get(s, {}).items())) for s in STATEMENTS}
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def extract_all(chunks: list[dict], doc_id: str, learned: dict[str, dict[str, str]], fiscal_year: int | None = None):
    """Read both statements. The human dictionary first, then learned mappings. (facts, {statement: unknown rows}, conflicts)."""
    facts, unknown, conflicts = [], {}, []
    for statement in STATEMENTS:
        items = {**learned.get(statement, {}), **HAND_ITEMS[statement]}
        f, u, c = extract_statement(chunks, doc_id, statement, items, fiscal_year)
        facts += f
        unknown[statement] = u
        conflicts += c
    return facts, unknown, conflicts


def evaluate(facts: list[dict], conflicts: list[str] = ()) -> tuple[list[str], list[str]]:
    """(check errors, missing items)."""
    gaps = check_coverage(facts)
    if not any(f["statement"] == "income_statement" for f in facts):
        return ["income statement not found"], gaps
    return list(conflicts) + check_income_statement(facts) + check_cross_statement(facts), gaps


def screen(proposals: dict[str, dict[str, str | None]]) -> tuple[dict, list[str]]:
    """Only the LLM's suggestions that can be accepted. (accepted mappings, rejection reasons).

    - only keys in that statement's key list
    - the label must contain a word fitting the key (KEY_HINTS). Prevents swaps the checks cannot catch
    - no two labels for one key (except cost_component)
    """
    accepted, rejected = {s: {} for s in STATEMENTS}, []
    for statement, mapping in proposals.items():
        by_key: dict[str, list[str]] = {}
        for label, key in mapping.items():
            if key is None:
                continue
            if key not in CANONICAL[statement]:
                rejected.append(f"{label} -> {key}: not a {statement} key")
            elif not hint_ok(key, label):
                rejected.append(f"{label} -> {key}: label does not look like {key}")
            else:
                by_key.setdefault(key, []).append(label)
        for key, labels in by_key.items():
            if len(labels) > 1 and key not in MULTI:
                rejected += [f"{label} -> {key}: {len(labels)} labels for one key" for label in labels]
                continue
            for label in labels:
                accepted[statement][label] = key
    return accepted, rejected


def extract_document(doc_id: str, chunks: list[dict], mapper=None, label_map_path: Path = LABEL_MAP_PATH,
                     fiscal_year: int | None = None) -> tuple[list[dict], list[str], list[str]]:
    """Extract and check the income statement and cash flow statement. (numbers, check errors, missing items).

    Check errors = numbers are wrong -> not stored. Missing items = the numbers present are right -> stored with a warning.
    mapper(statement, rows, keys) -> {label: key or None}: called only when a check fails and there are unknown labels.
    LLM mappings are accepted only if they pass both the checks and the missing-item check, and only then saved to label_map.json.
    """
    learned = load_label_map(label_map_path)
    facts, unknown, conflicts = extract_all(chunks, doc_id, learned, fiscal_year)
    errors, gaps = evaluate(facts, conflicts)
    if not (errors or gaps) or mapper is None or not any(unknown.values()):
        return facts, errors, gaps

    proposals = {s: mapper(s, rows, CANONICAL[s]) for s, rows in unknown.items() if rows}
    accepted, rejected = screen(proposals)
    for r in rejected:
        print(f"  [label_map] {doc_id} rejected {r}")
    if not any(accepted.values()):
        return facts, errors, gaps
    merged = {s: {**learned.get(s, {}), **accepted[s]} for s in STATEMENTS}
    new_facts, _, new_conflicts = extract_all(chunks, doc_id, merged, fiscal_year)
    new_errors, new_gaps = evaluate(new_facts, new_conflicts)
    if new_errors or new_gaps:
        why = (new_errors + new_gaps)[0]
        note = f"label mapping by LLM was not accepted ({why})"
        return facts, errors + [note] if errors else errors, gaps + [note] if not errors else gaps
    save_label_map(merged, label_map_path)
    for s in STATEMENTS:
        for label, key in accepted[s].items():
            print(f"  [label_map] {doc_id} learned {s}: '{label}' -> {key}")
    return new_facts, [], []


def load_chunks(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def stored_facts(doc_id: str, db_path: Path = DB_PATH) -> list[dict]:
    if not db_path.exists():
        return []
    with closing(connect_facts(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM facts WHERE doc_id = ?", (doc_id,))]


def compare_facts(old: list[dict], new: list[dict]) -> dict:
    """Before re-extracting: are the stored numbers and the newly read numbers the same. Key = (statement, item, year, months)."""
    key = lambda f: (f["statement"], f["item"], f["period"], f.get("months") or 12)  # noqa: E731
    a, b = {key(f): f["value"] for f in old}, {key(f): f["value"] for f in new}
    changed = sorted(k for k in a.keys() & b.keys() if abs(a[k] - b[k]) > 1e-9)
    return {"same": len(a.keys() & b.keys()) - len(changed), "changed": [(k, a[k], b[k]) for k in changed],
            "gone": sorted(a.keys() - b.keys()), "new": sorted(b.keys() - a.keys())}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc", action="append", required=True)
    parser.add_argument("--parser", default="llamaparse")
    parser.add_argument("--llm", action="store_true", help="map unknown labels with the LLM (label_map.py)")
    parser.add_argument("--compare", action="store_true",
                        help="only compare with the stored numbers; save nothing (check before re-extracting)")
    args = parser.parse_args()

    mapper = None
    if args.llm:
        from label_map import llm_mapper
        mapper = llm_mapper()

    for doc_id in args.doc:
        doc = get_doc(doc_id)
        chunks = load_chunks(chunks_path(doc, args.parser))
        facts, errors, gaps = extract_document(doc_id, chunks, mapper, fiscal_year=doc.get("fiscal_year"))
        for name in STATEMENTS:
            mine = [f for f in facts if f["statement"] == name]
            print(f"{doc_id} {name.replace('_', ' ')}: {len(mine)} facts, page {sorted({f['page'] for f in mine})}, "
                  f"columns {[col_name(c) for c in sorted({col(f) for f in mine})]}")
        for e in errors:
            print(f"  [check] {e}")
        print("checks: OK" if not errors else f"checks: {len(errors)} failed")
        print("coverage: " + ("OK" if not gaps else "; ".join(gaps)))
        if args.compare:
            d = compare_facts(stored_facts(doc_id), facts)
            print(f"compare with stored: same {d['same']}, changed {len(d['changed'])}, "
                  f"gone {len(d['gone'])}, new {len(d['new'])}")
            for k, before, after in d["changed"][:10]:
                print(f"  [changed] {k}: {before:,.2f} -> {after:,.2f}")
            for k in (d["gone"] + d["new"])[:10]:
                print(f"  [{'gone' if k in d['gone'] else 'new'}] {k}")
            continue
        if errors:  # same rule as the pipeline: numbers that fail the checks are not stored
            print(f"not saved: {doc_id}")
            continue
        replace_facts(doc_id, facts)
        print(f"saved {doc_id} to {DB_PATH}")


if __name__ == "__main__":
    main()