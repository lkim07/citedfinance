"""10-Q 대시보드 (decision 062): 최근 분기(3개월) vs 작년 같은 분기. 숫자는 Valero 10-Q의 진짜 추출 결과.

손으로 확인한 정답 (백만 달러, 3개월): 매출 46,098 vs 32,168. 9개월 누적(122,955)이 섞이면 안 된다.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "numbers"), str(ROOT / "backend" / "api"), str(ROOT / "backend" / "ingest")]

import extract  # noqa: E402
import test_quarterly_extract as q10  # noqa: E402
from bridge import latest_quarter  # noqa: E402
from summary import kpis, waterfall  # noqa: E402

DOC = {"doc_id": q10.DOC, "doc_type": "10-Q", "fiscal_year": 2026, "period_end": "2026-09-30"}


@pytest.fixture(scope="module")
def facts(tmp_path_factory):
    label_map = tmp_path_factory.mktemp("lm") / "label_map.json"
    label_map.write_text((ROOT / "evals" / "label_truth_vlo.json").read_text(encoding="utf-8"), encoding="utf-8")
    rows, errors, _ = extract.extract_document(q10.DOC, q10.CHUNKS, label_map_path=label_map, fiscal_year=2026)
    assert errors == []
    return rows


def service():
    pytest.importorskip("pymilvus")  # service.py는 Milvus 클라이언트를 import한다
    import service as svc
    return svc


def test_latest_quarter_keeps_only_three_month_columns(facts):
    q = latest_quarter(facts)
    assert {f["months"] for f in q} == {3}
    assert {f["period"] for f in q} == {2025, 2026}
    assert all(f["statement"] == "income_statement" for f in q)


def test_cards_use_the_quarter_not_the_nine_months(facts):
    cards = {c["item"]: c for c in kpis(latest_quarter(facts), 2026)}
    assert cards["net_revenue"]["current"] == 46098.0
    assert cards["net_revenue"]["prior"] == 32168.0


def test_waterfall_names_the_quarter(facts):
    q = latest_quarter(facts)
    wf = waterfall(q, 2026, lambda y: f"3M to Sep {y}", "in the 3 months to Sep 2026")
    assert wf["bars"][0]["label"] == "3M to Sep 2025 net income"
    assert wf["bars"][-1]["label"] == "3M to Sep 2026 net income"
    assert wf["bars"][-1]["end"] == pytest.approx(sum(b["value"] for b in wf["bars"][1:-1]) + wf["bars"][0]["end"])
    assert all(b["question"].endswith("in the 3 months to Sep 2026?") for b in wf["bars"][1:-1])


def test_basis_and_calendar_year_names(facts):
    svc = service()
    basis = svc.period_basis(DOC, facts)
    assert basis == {"kind": "quarter", "months": 3, "period_end": "2026-09-30", "fiscal_year": 2026,
                     "audited": False}
    assert svc.basis_name(basis)(2026) == "3M to Sep 2026"
    lam = {"kind": "quarter", "months": 3, "period_end": "2025-09-28", "fiscal_year": 2026}
    assert svc.basis_name(lam)(2026) == "3M to Sep 2025"  # Lam: 2025년 9월 분기는 FY2026
    assert svc.period_basis({"doc_type": "10-K"}, facts)["kind"] == "fiscal_year"
