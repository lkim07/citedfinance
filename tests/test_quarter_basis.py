"""Comparison basis TTM -> fiscal year -> latest quarter (decision 062). Numbers are real extraction results from Valero's 10-Q.

Beta feedback 2.7: with only a 10-Q in a Google folder, comparisons answered "no numbers".
'goog' borrows Valero's 10-Q numbers under another company id (a company with only a 10-Q).
Answers computed by hand (3 months, millions of dollars): net margin = net income attributable to shareholders / revenue.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "numbers"), str(ROOT / "backend" / "agent")]

import test_ttm as base  # noqa: E402
from bridge import latest_quarter  # noqa: E402
from tools import Context, ToolError, compare_metrics, get_metrics, list_companies, resolve_basis  # noqa: E402

facts = base.facts  # fixture from the same module (Valero 10-K and 10-Q extraction)
GOOG_Q = {**base.QUARTER, "doc_id": "goog-10q-2026-09-30", "company_id": "goog", "company": "Alphabet Inc."}
VLO_Q2 = {**base.QUARTER, "doc_id": "vlo2-10q-2026-09-30", "company_id": "vlo2", "company": "Valero copy"}


def context(facts, docs):
    by_doc = {**facts, GOOG_Q["doc_id"]: facts[base.QUARTER["doc_id"]], VLO_Q2["doc_id"]: facts[base.QUARTER["doc_id"]]}
    return Context(documents=docs, load_facts=lambda d: by_doc.get(d, []))


def test_quarter_only_company_gets_the_quarter_basis(facts):
    ctx = context(facts, [GOOG_Q])
    block = get_metrics(ctx, "goog", ["net_margin", "revenue_growth", "free_cash_flow"])
    assert block["basis"] == "quarter" and "3 months to 2026-09-30" in block["period"]
    q = {f["item"]: f for f in latest_quarter(facts[base.QUARTER["doc_id"]]) if f["period"] == 2026}
    ni = (q.get("net_income_attributable") or q["net_income"])["value"]
    m = {x["name"]: x for x in block["metrics"]}
    assert m["net_margin"]["value"] == round(ni / q["net_revenue"]["value"] * 100, 1)
    assert {s["months"] for s in m["net_margin"]["sources"]} == {3}  # nine-month year-to-date does not mix in
    assert m["revenue_growth"]["value"] == round((46098 - 32168) / 32168 * 100, 1)  # vs the same quarter last year
    assert m["free_cash_flow"]["value"] is None  # the cash flow statement has only year-to-date: no quarter is built from it


def test_auto_order_ttm_then_fiscal_year_then_quarter(facts):
    both_q = context(facts, [GOOG_Q, VLO_Q2])
    assert resolve_basis(both_q, ["goog", "vlo2"], None)[0] == "quarter"
    full = context(facts, [base.ANNUAL, base.QUARTER, GOOG_Q])
    assert resolve_basis(full, ["vlo"], None)[0] == "ttm"
    annual_only = context(facts, [base.ANNUAL, {**base.ANNUAL, "doc_id": "x-10k", "company_id": "x"}])
    assert resolve_basis(annual_only, ["vlo", "x"], None)[0] == "fiscal_year"


def test_compare_two_quarter_only_companies(facts):
    out = compare_metrics(context(facts, [GOOG_Q, VLO_Q2]), ["goog", "vlo2"], ["operating_margin", "net_margin"])
    assert out["basis"] == "quarter" and "no 10-K" in out["basis_note"]
    assert [b["company_id"] for b in out["companies"]] == ["goog", "vlo2"] and "unavailable" not in out


def test_mixed_companies_are_not_mixed_and_say_what_to_upload(facts):
    """vlo has a 10-K and goog only a 10-Q: one year and three months are not mixed. goog is left out, with what to upload."""
    out = compare_metrics(context(facts, [base.ANNUAL, GOOG_Q]), ["vlo", "goog"], ["net_margin"])
    assert out["basis"] == "fiscal_year"
    assert [u["company_id"] for u in out["unavailable"]] == ["goog"]
    assert "only a 10-Q" in out["unavailable"][0]["hint"]


def test_quarter_has_numbers_in_the_company_list(facts):
    listed = list_companies(context(facts, [GOOG_Q]))
    assert listed["companies"][0]["documents"][0]["has_numbers"] is True


def test_explicit_quarter_without_10q_is_an_error(facts):
    with pytest.raises(ToolError):
        get_metrics(context(facts, [base.ANNUAL]), "vlo", ["net_margin"], basis="quarter")


def test_latest_quarter_keeps_only_three_month_columns(facts):
    """A 10-Q shows the same year twice (3 months, 9 months year-to-date). The quarter basis uses only the 3-month columns."""
    q = latest_quarter(facts[base.QUARTER["doc_id"]])
    assert {f["months"] for f in q} == {3} and {f["period"] for f in q} == {2025, 2026}
    revenue = {f["period"]: f["value"] for f in q if f["item"] == "net_revenue"}
    assert revenue == {2026: 46098.0, 2025: 32168.0}  # not the nine-month year-to-date (122,955)
