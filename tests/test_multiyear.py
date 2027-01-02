"""Multi-year history and CAGR (Phase 12-2b, decision 069). Broadcom FY2022-FY2025 10-Ks, real statements.

The tester's question (beta feedback round 4): net income CAGR 2020-2025. FY2020 exists only in the FY2022 10-K.
Broadcom split its stock 10:1 in July 2024: reports from FY2024 on restate EPS and share counts, older ones do not.
"""

import extract as x
from broadcom_statements import STATEMENT_2023, STATEMENT_2024
from multiyear import cagr, clean_split, history
from test_broadcom_labels import STATEMENT, STATEMENT_2025

TABLES = {2022: (STATEMENT, 52), 2023: (STATEMENT_2023, 53), 2024: (STATEMENT_2024, 54), 2025: (STATEMENT_2025, 50)}


def report(fy):
    text, page = TABLES[fy]
    doc_id = f"avgo-10k-fy{fy}"
    chunks = [{"type": "table", "section": "body", "heading": "CONSOLIDATED STATEMENTS OF OPERATIONS",
               "page": page, "chunk_id": f"{doc_id}:c1", "text": text}]
    found, _, _ = x.extract_statement(chunks, doc_id, "income_statement", fiscal_year=fy)
    assert x.check_income_statement(found) == []
    return {"doc_id": doc_id, "company_id": "avgo", "doc_type": "10-K", "fiscal_year": fy}, found


def test_tester_question_common_stock_cagr_2020_2025():
    h = history([report(2022), report(2025)])
    series = h["series"]["net_income_common"]
    assert series[2020]["value"] == 2663e6 and series[2020]["doc_id"] == "avgo-10k-fy2022"
    assert series[2020]["page"] == 52  # the citation goes to the FY2022 10-K's third column
    assert series[2025]["value"] == 23126e6  # no preferred stock left: net income is common stock's share
    c = cagr(series, 2020, 2025)
    assert c["value"] == 54.1 and c["years"] == 5
    assert cagr(h["series"]["net_income"], 2020, 2025)["value"] == 50.9  # the whole group's net income


def test_each_year_comes_from_the_newest_report():
    """FY2023 is in the FY2023, FY2024 and FY2025 reports: the FY2025 one wins (restated numbers)."""
    h = history([report(y) for y in (2022, 2023, 2024, 2025)])
    rev = h["series"]["revenue"]
    assert sorted(rev) == [2020, 2021, 2022, 2023, 2024, 2025]
    assert rev[2023]["doc_id"] == "avgo-10k-fy2025" and rev[2022]["doc_id"] == "avgo-10k-fy2024"
    assert rev[2020]["doc_id"] == "avgo-10k-fy2022"


def test_split_factor_is_read_from_a_shared_year_and_chained():
    """FY2023 report vs FY2024 report, FY2023 EPS: 32.98 vs 3.30 -> 10. FY2022 report vs FY2023 report: 1, so 10 as well."""
    h = history([report(y) for y in (2022, 2023, 2024, 2025)])
    eps, shares = h["series"]["eps_diluted"], h["series"]["shares_diluted"]
    assert eps[2020]["reported"] == 6.33 and eps[2020]["adjusted_by"] == 10 and abs(eps[2020]["value"] - 0.633) < 1e-9
    assert shares[2020]["value"] == 4210  # 421 million reported before the split
    assert "adjusted_by" not in eps[2024]  # the FY2025 report is the basis
    assert cagr(eps, 2020, 2025)["value"] == 49.8  # -5.5% if the bases were mixed
    assert h["notes"] == []


def test_no_shared_year_leaves_per_share_out_instead_of_guessing():
    """FY2022 + FY2025 only: no year in both reports, so the split cannot be checked. Amounts are still fine."""
    h = history([report(2022), report(2025)])
    assert sorted(h["series"]["eps_diluted"]) == [2023, 2024, 2025]
    assert "avgo-10k-fy2022" in h["notes"][0] and "no fiscal year shared" in h["notes"][0]
    assert 2020 in h["series"]["revenue"]


def test_clean_split_ratios():
    assert clean_split(26.53 / 26.53) == 1 and clean_split(32.98 / 3.30) == 10
    assert clean_split(0.5) == 0.5  # a 1-for-2 reverse split
    assert clean_split(1.37) is None  # not a split: something else changed


def test_cagr_refuses_what_it_cannot_compute():
    points = {2020: {"value": -5.0}, 2021: {"value": 3.0}, 2025: {"value": 9.0}}
    assert cagr(points, 2020, 2025)["value"] is None  # from a loss: not meaningful
    assert "missing FY2019" in cagr(points, 2019, 2025)["reason"]
    assert cagr(points, 2021, 2021)["value"] is None
