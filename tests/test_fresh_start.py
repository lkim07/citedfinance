"""Does the app start on a new server (empty data/) (Phase 11-4).

On the first deploy the server failed to start twice in a row: the docs_v3 collection was missing, and so was sources.json.
The development PC always had both, so tests never saw this case.
"""

import pytest

import store


def test_missing_seed_file_means_no_documents(tmp_path):
    assert store.load_seed(tmp_path / "sources.json") == []


def test_collection_is_created_on_an_empty_milvus(tmp_path):
    # CI has no Milvus or embedding model (decisions 018, 031): runs only where they exist.
    # index.py imports sentence_transformers when the module loads, so this checks both
    pytest.importorskip("pymilvus")
    pytest.importorskip("sentence_transformers")
    from pymilvus import MilvusClient

    from index import ensure_collection

    milvus = MilvusClient(str(tmp_path / "milvus.db"))
    ensure_collection(milvus, "docs_v3")
    milvus.load_collection("docs_v3")       # before the fix: 'collection does not exist' here
    ensure_collection(milvus, "docs_v3")    # restart: left as is if it already exists
    assert milvus.has_collection("docs_v3")
