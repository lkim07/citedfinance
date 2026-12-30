"""10-Q routing (Phase 10-6): quarter questions look at 10-Qs too. 10-K/proxy selection is unchanged."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "rag"))

from classify import rule_classify  # noqa: E402
from router import route_docs  # noqa: E402

DOCS = [
    {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "doc_type": "10-K", "fiscal_year": 2025, "period_end": "2025-12-31"},
    {"doc_id": "vlo-def14a-fy2025", "company_id": "vlo", "doc_type": "DEF 14A", "fiscal_year": 2025, "period_end": None},
    {"doc_id": "vlo-10q-2026-06-30", "company_id": "vlo", "doc_type": "10-Q", "fiscal_year": 2026, "period_end": "2026-06-30"},
    {"doc_id": "vlo-10q-2026-09-30", "company_id": "vlo", "doc_type": "10-Q", "fiscal_year": 2026, "period_end": "2026-09-30"},
]


def test_quarter_words_add_the_10qs_of_that_year():
    # A question that really produced 'No evidence': the old router picked only the FY2025 10-K
    q = "What drove Valero's net income in the third quarter of 2026?"
    assert route_docs(q, DOCS) == ["vlo-10k-fy2025", "vlo-10q-2026-06-30", "vlo-10q-2026-09-30"]


def test_latest_quarter_when_no_year():
    assert route_docs("What was revenue in the latest quarter?", DOCS) == ["vlo-10k-fy2025", "vlo-10q-2026-09-30"]


def test_a_year_only_10qs_cover():
    assert "vlo-10q-2026-09-30" in route_docs("How much cash did Valero return to shareholders in 2026?", DOCS)


def test_annual_questions_do_not_change():
    assert route_docs("Why did net income decrease in fiscal 2025?", DOCS) == ["vlo-10k-fy2025"]
    assert route_docs("What was the CEO pay ratio?", DOCS) == ["vlo-def14a-fy2025"]
    # The example question on screen: even with 'latest', saying annual means only the 10-K
    assert route_docs("Why did net income change in the latest fiscal year?", DOCS) == ["vlo-10k-fy2025"]


def test_classifier_can_ask_for_10q_only():
    assert route_docs("anything", DOCS, ["10-Q"]) == ["vlo-10q-2026-09-30"]
    assert rule_classify("Q3 revenue")["doc_types"] == ["10-K", "10-Q"]


def test_no_10q_uploaded_means_no_change():
    """Companies without 10-Qs, like AMAT and Lam: any question gets the same documents as before (the eval golden set is unchanged)."""
    annual = [d for d in DOCS if d["doc_type"] != "10-Q"]
    assert route_docs("What drove net income in the third quarter of 2026?", annual) == ["vlo-10k-fy2025"]
    assert route_docs("What drove net income in the third quarter?", annual, ["10-Q"]) == ["vlo-10k-fy2025"]


def test_short_citation_ids_are_resolved_only_when_unique():
    import pytest
    pytest.importorskip("pymilvus")
    from answer import Answer, Sentence, resolve_citations
    chunks = [{"chunk_id": "vlo-10q-2026-09-30:c0010"}, {"chunk_id": "vlo-10k-fy2025:c0239"},
              {"chunk_id": "vlo-10k-fy2025:c0128"}, {"chunk_id": "vlo-10q-2026-09-30:c0128"}]
    a = Answer(status="answered", missing="", sentences=[
        Sentence(text="x", citations=["c0010", "vlo-10k-fy2025:c0239", "c0128"], inferred=False)])
    assert resolve_citations(a, chunks).sentences[0].citations == [
        "vlo-10q-2026-09-30:c0010", "vlo-10k-fy2025:c0239", "c0128"]  # c0128 is in both documents: no guessing