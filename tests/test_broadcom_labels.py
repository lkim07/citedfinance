"""Broadcom 10-K (beta feedback round 4, 2026-12): the FY2020 net income was missing from a 2020-2025 CAGR answer.

Besides the routing gap (decision 067), the income statement itself did not pass extraction:
- Cost of revenue is split into four lines plus a total, and the first line is "Cost of products sold": AMAT's label for its
  whole cost of sales. Matched without its section it took the total key (5,892 instead of 10,372): three checks failed.
- Preferred dividends sit between net income and net income attributable to common stock (2,960 - 297 = 2,663).
  The check knew only noncontrolling interests, so the common stock line could never pass.
- A $1M loss from discontinued operations sits between continuing operations and net income (FY2020).
The table is FY2022 10-K p52 (fiscal years 2022, 2021, 2020), transcribed from the PDF in LlamaParse's markdown shape.
"""

import extract as x
from bridge import net_income_bridge

STATEMENT = """(In millions, except per share data)

| | Fiscal Year Ended | | |
|---|---|---|---|
| | October 30, 2022 | October 31, 2021 | November 1, 2020 |
| Net revenue: | | | |
| Products | $ 26,277 | $ 20,886 | $ 17,435 |
| Subscriptions and services | 6,926 | 6,564 | 6,453 |
| Total net revenue | 33,203 | 27,450 | 23,888 |
| Cost of revenue: | | | |
| Cost of products sold | 7,629 | 6,555 | 5,892 |
| Cost of subscriptions and services | 627 | 607 | 626 |
| Amortization of acquisition-related intangible assets | 2,847 | 3,427 | 3,819 |
| Restructuring charges | 5 | 17 | 35 |
| Total cost of revenue | 11,108 | 10,606 | 10,372 |
| Gross margin | 22,095 | 16,844 | 13,516 |
| Research and development | 4,919 | 4,854 | 4,968 |
| Selling, general and administrative | 1,382 | 1,347 | 1,935 |
| Amortization of acquisition-related intangible assets | 1,512 | 1,976 | 2,401 |
| Restructuring, impairment and disposal charges | 57 | 148 | 198 |
| Total operating expenses | 7,870 | 8,325 | 9,502 |
| Operating income | 14,225 | 8,519 | 4,014 |
| Interest expense | (1,737) | (1,885) | (1,777) |
| Other income (expense), net | (54) | 131 | 206 |
| Income from continuing operations before income taxes | 12,434 | 6,765 | 2,443 |
| Provision for (benefit from) income taxes | 939 | 29 | (518) |
| Income from continuing operations | 11,495 | 6,736 | 2,961 |
| Loss from discontinued operations, net of income taxes | — | — | (1) |
| Net income | $ 11,495 | $ 6,736 | $ 2,960 |
| Dividends on preferred stock | (272) | (299) | (297) |
| Net income attributable to common stock | $ 11,223 | $ 6,437 | $ 2,663 |
| Net income per share attributable to common stock: | | | |
| Basic | $ 27.44 | $ 15.70 | $ 6.62 |
| Diluted | $ 26.53 | $ 15.00 | $ 6.33 |
| Weighted-average shares used in per share calculations: | | | |
| Basic | 409 | 410 | 402 |
| Diluted | 423 | 429 | 421 |"""
CHUNKS = [{"type": "table", "section": "body", "heading": "CONSOLIDATED STATEMENTS OF OPERATIONS",
           "page": 52, "chunk_id": "avgo-10k-fy2022:c1", "text": STATEMENT}]


def extracted():
    found, unknown, conflicts = x.extract_statement(CHUNKS, "avgo-10k-fy2022", "income_statement", fiscal_year=2022)
    return found, {(f["item"], f["period"]): f["value"] for f in found}, unknown, conflicts


def test_every_line_has_a_key_and_checks_pass():
    found, got, unknown, conflicts = extracted()
    # Only the revenue split and the continuing-operations subtotal stay without a key (the totals are used)
    assert set(unknown) == {"Net revenue: Products", "Net revenue: Subscriptions and services",
                            "Income from continuing operations"}
    assert not conflicts
    assert x.check_income_statement(found) == []


def test_cost_of_products_sold_is_the_total_not_its_first_line():
    _, got, _, _ = extracted()
    assert got[("cost_of_products_sold", 2020)] == 10372
    components = sorted(v for (k, p), v in got.items() if k.startswith("cost_component_") and p == 2020)
    assert components == [35, 626, 3819, 5892]


def test_fy2020_net_income_and_common_stock_share():
    _, got, _, _ = extracted()
    assert got[("net_income", 2020)] == 2960
    assert got[("preferred_dividends", 2020)] == 297  # (297) in the table: stored as a positive deduction
    assert got[("net_income_attributable", 2020)] == 2663
    assert got[("discontinued_operations", 2020)] == -1
    assert got[("tax_provision", 2020)] == -518  # a benefit that year
    assert got[("eps_diluted", 2020)] == 6.33 and got[("shares_diluted", 2020)] == 421


def test_guard_keeps_preferred_dividends_out_of_noncontrolling_interests():
    """The arithmetic check alone could not tell them apart (both are subtracted from net income); the label check can."""
    assert not x.hint_ok("noncontrolling_interests", "Dividends on preferred stock")
    assert x.hint_ok("preferred_dividends", "Dividends on preferred stock")


def test_bridge_explains_the_common_stock_share():
    """FY2021 -> FY2022: common stock's net income 6,437 -> 11,223. The preferred dividend change (+27) is one of the bars."""
    found, _, _, _ = extracted()
    b = net_income_bridge(found, 2022)
    assert b["target"] == "net_income_attributable"
    assert b["change"] == 11223 - 6437
    by_item = {d["item"]: d["contribution"] for d in b["drivers"]}
    assert by_item["preferred_dividends"] == 27  # 299 -> 272: smaller dividends raise common stock's share


# FY2025 10-K p50 (fiscal years 2025, 2024, 2023): renamed lines, no preferred stock, EPS split into continuing / discontinued /
# net per share, and a $273M discontinued-operations loss in FY2024. Shares and EPS are after the 10-for-1 split (July 2024)
STATEMENT_2025 = """(In millions, except per share data)

| | Fiscal Year Ended | | |
|---|---|---|---|
| | November 2, 2025 | November 3, 2024 | October 29, 2023 |
| Net revenue: | | | |
| Products | 44,847 | 34,960 | 28,949 |
| Subscriptions and services | 19,040 | 16,614 | 6,870 |
| Total net revenue | 63,887 | 51,574 | 35,819 |
| Cost of revenue: | | | |
| Cost of products sold | 12,115 | 9,805 | 8,641 |
| Cost of subscriptions and services | 2,371 | 2,983 | 631 |
| Amortization of acquisition-related intangible assets | 6,031 | 6,023 | 1,853 |
| Restructuring charges | 76 | 254 | 4 |
| Total cost of revenue | 20,593 | 19,065 | 11,129 |
| Gross margin | 43,294 | 32,509 | 24,690 |
| Research and development | 10,977 | 9,310 | 5,253 |
| Selling, general and administrative | 4,211 | 4,959 | 1,592 |
| Amortization of acquisition-related intangible assets | 2,031 | 3,244 | 1,394 |
| Restructuring and other charges | 591 | 1,533 | 244 |
| Total operating expenses | 17,810 | 19,046 | 8,483 |
| Operating income | 25,484 | 13,463 | 16,207 |
| Interest expense | (3,210) | (3,953) | (1,622) |
| Other income, net | 455 | 406 | 512 |
| Income from continuing operations before income taxes | 22,729 | 9,916 | 15,097 |
| Provision for (benefit from) income taxes | (397) | 3,748 | 1,015 |
| Income from continuing operations | 23,126 | 6,168 | 14,082 |
| Loss from discontinued operations, net of income taxes | — | (273) | — |
| Net income | 23,126 | 5,895 | 14,082 |
| Basic income per share: | | | |
| Income per share from continuing operations | 4.91 | 1.33 | 3.39 |
| Loss per share from discontinued operations | — | (0.06) | — |
| Net income per share | 4.91 | 1.27 | 3.39 |
| Diluted income per share: | | | |
| Income per share from continuing operations | 4.77 | 1.29 | 3.30 |
| Loss per share from discontinued operations | — | (0.06) | — |
| Net income per share | 4.77 | 1.23 | 3.30 |
| Weighted-average shares used in per share calculations: | | | |
| Basic | 4,712 | 4,624 | 4,149 |
| Diluted | 4,853 | 4,778 | 4,272 |"""
CHUNKS_2025 = [{"type": "table", "section": "body", "heading": "CONSOLIDATED STATEMENTS OF OPERATIONS",
                "page": 50, "chunk_id": "avgo-10k-fy2025:c1", "text": STATEMENT_2025}]


def test_fy2025_wording_passes_and_uses_net_income_per_share():
    found, unknown, conflicts = x.extract_statement(CHUNKS_2025, "avgo-10k-fy2025", "income_statement", fiscal_year=2025)
    got = {(f["item"], f["period"]): f["value"] for f in found}
    assert x.check_income_statement(found) == [] and not conflicts
    assert got[("net_income", 2025)] == 23126
    assert got[("discontinued_operations", 2024)] == -273  # net income 5,895 = continuing 6,168 - 273
    assert got[("eps_diluted", 2025)] == 4.77  # 'Net income per share', not the continuing-operations line
    assert ("net_income_attributable", 2025) not in got  # no preferred stock left: net income is common stock's share
