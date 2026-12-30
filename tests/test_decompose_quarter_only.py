"""A 'why did EPS/net income change' question in a folder with only 10-Qs: no decomposition (this used to be a 500).

Beta feedback 2.7: uploading only an Alphabet 10-Q to a Google folder and using Ask gave ValueError: max() iterable argument is empty.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "rag"))

from decompose import bridge_source, plan  # noqa: E402

QUARTER_ONLY = [{"doc_id": "u2-goog-10q-2026-09-30", "company_id": "u2-goog", "doc_type": "10-Q",
                 "fiscal_year": 2026, "period_end": "2026-09-30"}]


def test_no_10k_means_no_bridge_source():
    assert bridge_source("Why did EPS increase?", QUARTER_ONLY) is None


def test_eps_and_profit_questions_fall_back_to_search():
    for q in ("Why did EPS increase?", "Why did net income increase?"):
        assert plan(q, QUARTER_ONLY, facts_loader=lambda _id: [{"x": 1}]) is None
