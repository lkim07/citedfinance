"""Alphabet 10-Q (beta feedback round 2, 2026-12): 'numbers need review: 3 checks failed'.

Checks the three causes with one table.
- New wording: plural Revenues / Cost of revenues, Sales and marketing, EPS lines with '... (Note 12)'
- Share counts are not on the income statement (only in Note 12): not missing items but that company's table shape
- A header with 'Three Months Ended March 31,' written only in the first column: the second column (2026) was read as a full year
"""

import extract as x

STATEMENT = """(in millions, except per share amounts; unaudited)

| | Three Months Ended March 31, | |
|---|---|---|
| | 2025 | 2026 |
| Revenues | $ 90,234 | $ 109,896 |
| Costs and expenses: | | |
| Cost of revenues | 36,361 | 41,271 |
| Research and development | 13,556 | 17,032 |
| Sales and marketing | 6,172 | 7,606 |
| General and administrative | 3,539 | 4,291 |
| Total costs and expenses | 59,628 | 70,200 |
| Income from operations | 30,606 | 39,696 |
| Other income (expense), net | 11,183 | 37,716 |
| Income before income taxes | 41,789 | 77,412 |
| Provision for income taxes | 7,249 | 14,834 |
| Net income | $ 34,540 | $ 62,578 |
| Basic net income per share (Note 12) | $ 2.84 | $ 5.17 |
| Diluted net income per share (Note 12) | $ 2.81 | $ 5.11 |"""

CHUNKS = [{"type": "table", "section": "body", "heading": "CONSOLIDATED STATEMENTS OF INCOME",
           "page": 6, "chunk_id": "goog:c1", "text": STATEMENT}]


def extract():
    return x.extract_statement(CHUNKS, "goog", "income_statement", fiscal_year=2026)


def test_both_columns_are_three_months():
    found, _, _ = extract()
    assert {(f["period"], f["months"]) for f in found} == {(2025, 3), (2026, 3)}


def test_labels_and_checks():
    found, unknown, conflicts = extract()
    got = {(f["item"], f["period"]): f["value"] for f in found}
    assert got[("net_revenue", 2026)] == 109896
    assert got[("cost_of_products_sold", 2026)] == 41271
    assert got[("marketing_selling", 2025)] == 6172
    assert got[("general_admin", 2026)] == 4291
    assert got[("eps_diluted", 2026)] == 5.11
    assert not conflicts
    assert list(unknown) == ["Costs and expenses: Total costs and expenses"]  # total including cost of revenues: no key
    assert x.check_income_statement(found) == []


def test_share_counts_only_in_a_note_are_not_a_gap():
    found, _, _ = extract()
    assert not [g for g in x.check_coverage(found) if g.startswith("income statement")]


def test_missing_diluted_shares_is_still_a_gap_when_basic_is_there():
    found, _, _ = extract()
    basic = dict(found[0], item="shares_basic", value=12099.0)
    gaps = x.check_coverage(found + [basic])
    assert any("shares_diluted" in g for g in gaps)


def test_note_reference_is_stripped_from_labels():
    assert x.clean_label("Basic net income per share (Note 12)") == "Basic net income per share"
    assert x.clean_label("Revenues (a)") == "Revenues"
