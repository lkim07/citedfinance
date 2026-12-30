"""Apple 10-K (beta user upload, 2026-12): a table with revenue and cost split into Products/Services and the total as 'Total …'.

On first upload 13 checks failed (net_revenue, cost_of_products_sold and pretax_income were empty).
LLM mapping was blocked too: 'Income before provision for income taxes' tripped pretax_income's word condition.
"""

import extract as x

STATEMENT = """(In millions, except number of shares, which are reflected in thousands, and per-share amounts)

| | Years Ended | | |
|---|---|---|---|
| | September 26, 2026 | September 27, 2025 | September 28, 2024 |
| Net sales: | | | |
| Products | $ 355,533 | $ 307,003 | $ 294,866 |
| Services | 123,301 | 109,158 | 96,169 |
| Total net sales | 478,834 | 416,161 | 391,035 |
| Cost of sales: | | | |
| Products | 215,874 | 194,116 | 185,233 |
| Services | 29,358 | 26,844 | 25,119 |
| Total cost of sales | 245,232 | 220,960 | 210,352 |
| Gross margin | 233,602 | 195,201 | 180,683 |
| Operating expenses: | | | |
| Research and development | 45,765 | 34,550 | 31,370 |
| Selling, general and administrative | 29,774 | 27,601 | 26,097 |
| Total operating expenses | 75,539 | 62,151 | 57,467 |
| Operating income | 158,063 | 133,050 | 123,216 |
| Other income/(expense), net | 1,174 | (321) | 269 |
| Income before provision for income taxes | 159,237 | 132,729 | 123,485 |
| Provision for income taxes | 27,062 | 20,719 | 29,749 |
| Net income | $ 132,175 | $ 112,010 | $ 93,736 |
| Earnings per share: | | | |
| Basic | $ 9.01 | $ 7.49 | $ 6.11 |
| Diluted | $ 8.98 | $ 7.46 | $ 6.08 |
| Shares used in computing earnings per share: | | | |
| Basic | 14,661,935 | 14,948,500 | 15,343,783 |
| Diluted | 14,720,306 | 15,004,697 | 15,408,095 |"""

CHUNKS = [{"type": "table", "section": "body", "heading": "CONSOLIDATED STATEMENTS OF OPERATIONS",
           "page": 35, "chunk_id": "aapl:c1", "text": STATEMENT}]


def facts():
    found, unknown, conflicts = x.extract_statement(CHUNKS, "aapl", "income_statement", fiscal_year=2026)
    return {(f["item"], f["period"]): f["value"] for f in found}, unknown, conflicts


def test_totals_are_revenue_and_cost():
    got, unknown, conflicts = facts()
    assert got[("net_revenue", 2026)] == 478834
    assert got[("cost_of_products_sold", 2026)] == 245232
    assert got[("pretax_income", 2024)] == 123485
    assert got[("shares_diluted", 2025)] == 15004697
    assert not conflicts
    # The two Products/Services lines remain without keys (only the totals are used)
    assert set(unknown) == {"Net sales: Products", "Net sales: Services",
                            "Cost of sales: Products", "Cost of sales: Services"}


def test_income_statement_checks_pass():
    found, _, conflicts = x.extract_statement(CHUNKS, "aapl", "income_statement", fiscal_year=2026)
    assert x.check_income_statement(found) == []


def test_llm_guard_accepts_provision_wording():
    assert x.hint_ok("pretax_income", "Income before provision for income taxes")
    assert x.hint_ok("pretax_income", "Income before income taxes")
