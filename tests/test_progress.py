"""Indexing progress (decision 063): shows 'chunk 120/505' within a step on screen. No Milvus or model."""

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "ingest"))

import store  # noqa: E402


class FakeModel:
    """Put the text length in the vector's first cell, so we can check results came back in the original order."""

    def __init__(self):
        self.calls = []

    def encode(self, texts, batch_size=32, normalize_embeddings=True):
        self.calls.append([len(t) for t in texts])
        return np.array([[len(t), 1.0] for t in texts], dtype=np.float32)


@pytest.fixture
def conn(tmp_path):
    c = store.connect(tmp_path / "app.db")
    store.add_company(c, "lrcx", "Lam Research", "LRCX")
    store.add_document(c, {"doc_id": "lrcx-10k-fy2025", "company_id": "lrcx", "doc_type": "10-K",
                           "fiscal_year": 2025, "period_end": "2025-06-29", "file": "x.pdf", "sha256": "b" * 64})
    yield c
    c.close()


def test_progress_is_stored_and_cleared_by_the_next_step(conn):
    store.advance(conn, "lrcx-10k-fy2025", "indexing")
    store.set_progress(conn, "lrcx-10k-fy2025", 120, 505)
    doc = store.get_document(conn, "lrcx-10k-fy2025")
    assert (doc["progress_done"], doc["progress_total"]) == (120, 505)
    store.advance(conn, "lrcx-10k-fy2025", "extracting")  # the last step's progress no longer applies
    doc = store.get_document(conn, "lrcx-10k-fy2025")
    assert (doc["progress_done"], doc["progress_total"]) == (None, None)


def test_progress_does_not_touch_a_document_being_deleted(conn):
    store.mark_deleting(conn, "lrcx-10k-fy2025")
    store.set_progress(conn, "lrcx-10k-fy2025", 1, 2)
    assert store.get_document(conn, "lrcx-10k-fy2025")["progress_done"] is None


def test_slices_report_progress_and_keep_the_original_order():
    pytest.importorskip("pymilvus")  # index.py imports pymilvus
    from index import encode_with_progress

    texts = ["x" * n for n in [5, 300, 1, 42, 7, 120, 9]]
    seen, model = [], FakeModel()
    vecs = encode_with_progress(model, texts, lambda done, total: seen.append((done, total)), every=3)
    assert [v[0] for v in vecs] == [5, 300, 1, 42, 7, 120, 9]  # original order
    assert seen == [(3, 7), (6, 7), (7, 7)]
    assert model.calls[0] == [300, 120, 42]  # sort everything by length, then slice: long ones batch together


def test_no_chunks_no_crash():
    pytest.importorskip("pymilvus")
    from index import encode_with_progress

    assert encode_with_progress(FakeModel(), [], lambda d, t: None) == []
