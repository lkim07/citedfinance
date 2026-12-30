"""10-Q number extraction (Phase 10-6b): per column (fiscal year, months, period end). Chunks are real LlamaParse output as is.

A 10-Q income statement shows the same year twice (3 months, 9 months). With the year alone as key, one silently disappears.
"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "numbers"))

import extract  # noqa: E402

DOC = "vlo-10q-2026-09-30"
IS_1 = r"""|  | Three Months Ended September 30,<br/>2026 | Three Months Ended September 30,<br/>2025 | Nine Months Ended September 30,<br/>2026 | Nine Months Ended September 30,<br/>2025 |
| --- | --- | --- | --- | --- |
| Revenues (a) | $ 46,098 | $ 32,168 | $ 122,955 | $ 92,315 |
| Cost of sales: |  |  |  |  |
| Cost of materials and other | 32,741 | 26,132 | 94,056 | 76,858 |
| Taxes other than income taxes | 1,654 | 1,826 | 5,023 | 4,980 |
| Operating expenses (excluding depreciation and amortization expense reflected below) | 1,627 | 1,614 | 4,728 | 4,659 |
| Depreciation and amortization expense | 669 | 824 | 2,220 | 2,290 |
| Total cost of sales | 36,691 | 30,396 | 106,027 | 88,787 |
| Asset impairment loss | — | — | — | 1,131 |
| Other operating expenses | 11 | 5 | 61 | 13 |
| General and administrative expenses (excluding depreciation and amortization expense reflected below) | 308 | 246 | 826 | 727 |
| Depreciation and amortization expense | 15 | 12 | 41 | 51 |
| Operating income | 9,073 | 1,509 | 16,000 | 1,606 |
| Other income, net | 127 | 86 | 375 | 292 |
| Interest and debt expense, net of capitalized interest | (144) | (139) | (429) | (417) |
| Income before income tax expense | 9,056 | 1,456 | 15,946 | 1,481 |
| Income tax expense | 2,067 | 390 | 3,562 | 404 |
| Net income | 6,989 | 1,066 | 12,384 | 1,077 |
"""
IS_2 = r"""|  | Three Months Ended September 30,<br/>2026 | Three Months Ended September 30,<br/>2025 | Nine Months Ended September 30,<br/>2026 | Nine Months Ended September 30,<br/>2025 |
| --- | --- | --- | --- | --- |
| Cost of sales: |  |  |  |  |
| Less: Net income (loss) attributable to noncontrolling interests | 161 | (29) | 573 | (137) |
| Net income attributable to Valero Energy Corporation stockholders | $ 6,828 | $ 1,095 | $ 11,811 | $ 1,214 |
|  |  |  |  |  |
| Earnings per common share | $ 23.90 | $ 3.54 | $ 40.30 | $ 3.89 |
| Weighted-average common shares outstanding (in millions) | 285 | 309 | 292 | 311 |
|  |  |  |  |  |
| Earnings per common share – assuming dilution | $ 23.89 | $ 3.53 | $ 40.29 | $ 3.89 |
| Weighted-average common shares outstanding – assuming dilution (in millions) | 285 | 309 | 292 | 312 |
| \_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_\_ |  |  |  |  |
| Supplemental information: |  |  |  |  |
| (a) Includes excise taxes on sales by certain of our foreign operations | $ 1,658 | $ 1,827 | $ 5,043 | $ 4,993 |
"""
CF_1 = r"""|  | Nine Months Ended September 30,<br/>2026 | Nine Months Ended September 30,<br/>2025 |
| --- | --- | --- |
| Cash flows from operating activities: |  |  |
| Net income | $ 12,384 | $ 1,077 |
| Adjustments to reconcile net income to net cash provided by operating activities: |  |  |
| Depreciation and amortization expense | 2,261 | 2,341 |
| Asset impairment loss | — | 1,131 |
| Deferred income tax benefit | (575) | (288) |
| Changes in operating assets and liabilities: |  |  |
| Current assets and current liabilities (see Note 11) | (123) | 157 |
| Deferred charges and other assets | (103) | (120) |
| Long-term liabilities | (109) | (114) |
| Other operating activities, net | 167 | (415) |
| Net cash provided by operating activities | 13,902 | 3,769 |
| Cash flows from investing activities: |  |  |
| Capital expenditures (excluding variable interest entities (VIEs)) | (654) | (504) |
| Capital expenditures of VIEs: |  |  |
| Diamond Green Diesel Holdings LLC (DGD) | (4) | (67) |
| Other VIEs | (3) | (5) |
| Deferred turnaround and catalyst cost expenditures (excluding VIEs) | (529) | (808) |
| Deferred turnaround and catalyst cost expenditures of DGD | (40) | (91) |
| Investments in nonconsolidated joint ventures | — | (1) |
| Other investing activities, net | 50 | 50 |
| Net cash used in investing activities | (1,180) | (1,426) |
| Cash flows from financing activities: |  |  |
| Proceeds from debt issuances and borrowings (excluding VIEs) | 2,700 | 5,599 |
| Proceeds from debt borrowings of DGD | 550 | 400 |
"""
CF_2 = r"""|  | Nine Months Ended September 30,<br/>2026 | Nine Months Ended September 30,<br/>2025 |
| --- | --- | --- |
| Cash flows from financing activities: |  |  |
| Repayments of debt and finance lease obligations (excluding VIEs) | (2,541) | (5,566) |
| Repayments of debt and finance lease obligations of VIEs: |  |  |
| DGD | (570) | (320) |
| Other VIEs | (21) | (27) |
| Purchases of common stock for treasury | (6,198) | (1,534) |
| Payment of excise tax on purchases of common stock for treasury | (25) | (28) |
| Common stock dividend payments | (1,059) | (1,061) |
| Contributions from noncontrolling interests | 192 | 245 |
| Distributions to noncontrolling interests | (452) | (131) |
| Other financing activities, net | (10) | (7) |
| Net cash used in financing activities | (7,434) | (2,430) |
| Effect of foreign exchange rate changes on cash | (132) | 199 |
| Net increase in cash, cash equivalents, and restricted cash | 5,156 | 112 |
| Cash, cash equivalents, and restricted cash at beginning of period (a) | 4,865 | 4,829 |
| Cash, cash equivalents, and restricted cash at end of period (a) | $ 10,021 | $ 4,941 |
"""


def chunk(n, page, text, type_="table"):
    return {"chunk_id": f"{DOC}:c{n:04d}", "doc_id": DOC, "page": page, "type": type_, "heading": "(unaudited)",
            "text": text, "section": "body"}


CHUNKS = [chunk(10, 4, IS_1), chunk(11, 4, IS_2), chunk(12, 4, "See Condensed Notes.", "text"),
          chunk(23, 8, CF_1), chunk(24, 8, CF_2), chunk(25, 8, "(a) Restricted cash ...", "text")]


@pytest.fixture
def label_map(tmp_path):
    """The mappings learned from Valero's 10-K as is (evals/label_truth_vlo.json): a 10-Q must read without the LLM."""
    path = tmp_path / "label_map.json"
    path.write_text((ROOT / "evals" / "label_truth_vlo.json").read_text(encoding="utf-8"), encoding="utf-8")
    return path


def by(facts, statement="income_statement"):
    return {(f["item"], f["period"], f["months"]): f for f in facts if f["statement"] == statement}


def test_columns_carry_duration_and_end_date():
    columns = extract.table_columns(IS_1)
    assert columns == [{"year": 2026, "months": 3, "end": "2026-09-30"}, {"year": 2025, "months": 3, "end": "2025-09-30"},
                       {"year": 2026, "months": 9, "end": "2026-09-30"}, {"year": 2025, "months": 9, "end": "2025-09-30"}]
    assert extract.table_years(IS_1) == [2026, 2025, 2026, 2025]  # the old function is unchanged


def test_10q_extracts_quarter_and_year_to_date_separately(label_map):
    facts, errors, gaps = extract.extract_document(DOC, CHUNKS, label_map_path=label_map, fiscal_year=2026)
    assert errors == [] and gaps == []
    v = by(facts)
    assert v[("net_revenue", 2026, 3)]["value"] == 46098 and v[("net_revenue", 2026, 9)]["value"] == 122955
    assert v[("net_revenue", 2025, 9)]["value"] == 92315
    assert v[("net_revenue", 2026, 9)]["period_end"] == "2026-09-30"
    assert v[("interest_expense", 2026, 9)]["value"] == 429  # (429) -> expenses are positive (by the check)
    # Rows with a wrongly attached section line are read too: 'Cost of sales: Net income attributable to Valero ...'
    assert v[("net_income_attributable", 2026, 9)]["value"] == 11811
    assert v[("noncontrolling_interests", 2025, 9)]["value"] == -137
    assert v[("eps_diluted", 2026, 9)]["value"] == 40.29
    cf = by(facts, "cash_flow")
    assert set(cf) >= {("operating_cash_flow", 2026, 9), ("capital_expenditures", 2025, 9)}
    assert {m for (_, _, m) in cf} == {9}  # a 10-Q cash flow statement is year-to-date only
    assert cf[("share_repurchases", 2026, 9)]["value"] == -6198


def test_fiscal_year_shift_for_companies_whose_year_is_not_the_calendar():
    """Lam's September 2026 quarter is FY2027: align the latest column with the document's fiscal year."""
    rows = extract.read_statement(CHUNKS, "income_statement", fiscal_year=2027)
    assert {r["period"] for r in rows} == {2027, 2026}


def test_old_facts_table_is_migrated(tmp_path):
    db = tmp_path / "numbers.db"
    with sqlite3.connect(db) as conn:  # the shape up to Phase 10-1: no months, key is (doc, statement, item, period)
        conn.execute("CREATE TABLE facts (doc_id TEXT NOT NULL, statement TEXT NOT NULL, item TEXT NOT NULL,"
                     " label TEXT NOT NULL, period INTEGER NOT NULL, value REAL NOT NULL, unit TEXT NOT NULL,"
                     " page INTEGER NOT NULL, chunk_id TEXT NOT NULL, PRIMARY KEY (doc_id, statement, item, period))")
        conn.execute("INSERT INTO facts VALUES ('vlo-10k-fy2025', 'income_statement', 'net_revenue', 'Revenues',"
                     " 2025, 122687, 'USD_millions', 77, 'vlo-10k-fy2025:c0239')")
    old = extract.stored_facts("vlo-10k-fy2025", db)
    assert old[0]["months"] == 12 and old[0]["value"] == 122687
    # Now both the 3-month and 9-month values of the same year can be stored
    extract.save([{**old[0], "doc_id": DOC, "months": 3, "value": 46098},
                  {**old[0], "doc_id": DOC, "months": 9, "value": 122955}], db)
    assert len(extract.stored_facts(DOC, db)) == 2


def test_compare_before_re_extracting():
    old = [{"statement": "income_statement", "item": "net_revenue", "period": 2025, "value": 1.0},
           {"statement": "income_statement", "item": "tax_provision", "period": 2025, "value": 2.0}]
    new = [{"statement": "income_statement", "item": "net_revenue", "period": 2025, "months": 12, "value": 1.0},
           {"statement": "income_statement", "item": "tax_provision", "period": 2025, "months": 12, "value": 3.0},
           {"statement": "cash_flow", "item": "net_income", "period": 2025, "months": 12, "value": 4.0}]
    d = extract.compare_facts(old, new)
    assert d["same"] == 1 and d["changed"] == [(("income_statement", "tax_provision", 2025, 12), 2.0, 3.0)]
    assert d["new"] == [("cash_flow", "net_income", 2025, 12)] and d["gone"] == []