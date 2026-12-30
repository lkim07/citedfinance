"""두 축 문서 라우터 테스트: 문서 종류 -> 연도."""
from decompose import bridge_source
from router import doc_types, route_docs

DOCS = [{"doc_id": "fy25", "fiscal_year": 2025, "doc_type": "10-K"},
        {"doc_id": "fy24", "fiscal_year": 2024, "doc_type": "10-K"},
        {"doc_id": "proxy26", "fiscal_year": 2025, "doc_type": "DEF 14A"}]  # 프록시가 마지막: 덮어쓰기 함정


def test_no_year_goes_to_latest():
    assert route_docs("Why did gross margin increase?", DOCS) == ["fy25"]


def test_current_year_only():
    assert route_docs("What was the FY2025 gross margin?", DOCS) == ["fy25"]


def test_prior_year_includes_next_report():
    assert route_docs("What was diluted EPS in fiscal 2024?", DOCS) == ["fy24", "fy25"]


def test_explicit_document_plus_other_year():
    q = "In the FY2024 10-K, what did management expect, and how did revenue turn out in fiscal 2025?"
    assert route_docs(q, DOCS) == ["fy24", "fy25"]


def test_year_without_matching_report_searches_all():
    assert route_docs("What happened in fiscal 2019?", DOCS) == ["fy24", "fy25"]


def test_same_fiscal_year_does_not_overwrite():
    # 10-K와 프록시가 둘 다 fiscal 2025: 연도 딕셔너리 하나로 만들면 10-K가 사라진다
    assert route_docs("What was net revenue in fiscal 2025?", DOCS) == ["fy25"]
    assert bridge_source("Why did net income decrease in FY2025?", DOCS) == ("fy25", 2025)


def test_compensation_questions_go_to_the_proxy():
    assert doc_types("What was the CEO's total compensation for fiscal 2025?") == ["DEF 14A"]
    assert route_docs("What was the CEO's total compensation for fiscal 2025?", DOCS) == ["proxy26"]
    assert route_docs("How many directors are nominated for election?", DOCS) == ["proxy26"]


def test_mixed_questions_search_both_types():
    q = "How did CEO compensation compare with net income in fiscal 2025?"
    assert doc_types(q) == ["10-K", "DEF 14A"]
    assert route_docs(q, DOCS) == ["fy25", "proxy26"]

AVGO = [{"doc_id": f"avgo-10k-fy{y}", "fiscal_year": y, "doc_type": "10-K"} for y in (2022, 2023, 2024, 2025)]


def test_multi_year_range_reaches_older_reports():
    """Beta feedback round 4: a 2020-2025 CAGR question routed only to the FY2025 10-K, which has no FY2020 column."""
    picked = route_docs("What is Broadcom's net income CAGR from 2020 to 2025?", AVGO)
    assert "avgo-10k-fy2022" in picked and "avgo-10k-fy2025" in picked


def test_range_takes_the_newest_report_for_each_year():
    """2025, 2024 from FY2025; 2023 from FY2024; 2022 from FY2023; 2021 and 2020 (third column) from FY2022."""
    for q in ("Net income CAGR FY2020-FY2025?", "net income from fiscal 2020 through 2025",
              "Revenue trend FY2020–25", "How did net income grow over the last six years?"):
        assert route_docs(q, AVGO) == [f"avgo-10k-fy{y}" for y in (2022, 2023, 2024, 2025)], q


def test_range_does_not_assume_three_year_tables():
    """Eval q46: segment mix by market is a 2-year MD&A table. 2023 must come from FY2024, not from FY2025's (absent) third column."""
    docs = [{"doc_id": f"fy{y % 100}", "fiscal_year": y, "doc_type": "10-K"} for y in (2023, 2024, 2025)]
    assert route_docs("How did the revenue mix change from fiscal 2023 to fiscal 2025?", docs) == ["fy24", "fy25"]


def test_range_with_a_missing_year_still_routes():
    """2018-2025 with only FY2022-25 reports: take what exists. The answer says 2018-2019 are missing."""
    assert route_docs("Net income from 2018 to 2025", AVGO) == [f"avgo-10k-fy{y}" for y in (2022, 2023, 2024, 2025)]


def test_single_bare_year_keeps_old_behavior():
    """Only ranges read bare years. A single '2024' still goes to the latest report (existing eval routes do not move)."""
    assert route_docs("What was net income in 2024?", AVGO) == ["avgo-10k-fy2025"]
