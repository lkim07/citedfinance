"""비교 기준 TTM -> 회계연도 -> 최근 분기 (decision 062). 숫자는 Valero 10-Q의 진짜 추출 결과.

베타 피드백 2.7: Google 폴더에 10-Q만 있으면 비교가 "숫자가 없다"고 답했다.
'goog'는 Valero 10-Q 숫자를 다른 회사 id로 빌려 쓴다 (10-Q만 있는 회사).
손으로 계산한 정답 (3개월, 백만 달러): 순이익률 = 주주 몫 순이익 / 매출.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "numbers"), str(ROOT / "backend" / "agent")]

import test_ttm as base  # noqa: E402
from bridge import latest_quarter  # noqa: E402
from tools import Context, ToolError, compare_metrics, get_metrics, list_companies, resolve_basis  # noqa: E402

facts = base.facts  # 같은 모듈 픽스처 (Valero 10-K, 10-Q 추출)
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
    assert {s["months"] for s in m["net_margin"]["sources"]} == {3}  # 9개월 누적이 섞이지 않는다
    assert m["revenue_growth"]["value"] == round((46098 - 32168) / 32168 * 100, 1)  # 작년 같은 분기 대비
    assert m["free_cash_flow"]["value"] is None  # 현금흐름표는 누적만 있다: 분기로 만들지 않는다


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
    """vlo는 10-K가 있고 goog는 10-Q만: 1년과 3개월을 섞지 않는다. goog는 빠지고 무엇을 올리면 되는지 알려 준다."""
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
    """10-Q에는 같은 해가 두 번 (3개월, 9개월 누적). 분기 기준은 3개월 열만 쓴다."""
    q = latest_quarter(facts[base.QUARTER["doc_id"]])
    assert {f["months"] for f in q} == {3} and {f["period"] for f in q} == {2025, 2026}
    revenue = {f["period"]: f["value"] for f in q if f["item"] == "net_revenue"}
    assert revenue == {2026: 46098.0, 2025: 32168.0}  # 9개월 누적(122,955)이 아니다
