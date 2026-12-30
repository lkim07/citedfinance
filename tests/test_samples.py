"""Sample copies (decision 060, beta feedback 1.1, 2.3): each user gets their own copy of the samples.

Checked with Milvus Lite and a real DB (skipped in CI, which has no Milvus).
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "auth")]
import store  # noqa: E402

pymilvus = pytest.importorskip("pymilvus")


@pytest.fixture
def world(tmp_path):
    import accounts
    import extract
    from paths import DATA

    db = tmp_path / "app.db"
    conn = store.connect(db)
    accounts.connect(db).close()  # the accounts tables
    acc = accounts.connect(db)
    admin = accounts.create_user(acc, "admin@x.com", "long-password-1", is_admin=True)
    alice = accounts.create_user(acc, "alice@x.com", "long-password-1")
    acc.close()

    store.add_company(conn, "vlo", "Valero Energy", "VLO")  # sample original (owner NULL)
    store.add_document(conn, {"doc_id": "vlo-10k-fy2025", "company_id": "vlo", "doc_type": "10-K",
                              "fiscal_year": 2025, "period_end": None, "file": "uploads/vlo/vlo-10k-fy2025.pdf",
                              "sha256": "v" * 64}, "ready")
    chunks = DATA / "chunks" / "vlo-10k-fy2025"
    chunks.mkdir(parents=True, exist_ok=True)
    (chunks / "llamaparse_v2.jsonl").write_text(
        "\n".join(json.dumps({"chunk_id": f"vlo-10k-fy2025:c000{i}", "doc_id": "vlo-10k-fy2025", "text": f"t{i}"})
                  for i in range(3)) + "\n", encoding="utf-8")
    extract.replace_facts("vlo-10k-fy2025", [{"doc_id": "vlo-10k-fy2025", "statement": "income_statement",
                                              "item": "net_revenue", "label": "Revenues", "period": 2025, "months": 12,
                                              "period_end": None, "value": 122687.0, "unit": "usd_millions",
                                              "page": 64, "chunk_id": "vlo-10k-fy2025:c0001"}])

    from pymilvus import MilvusClient
    from index import DIM, ensure_collection
    milvus = MilvusClient(str(tmp_path / "milvus.db"))
    ensure_collection(milvus, "docs_v3")
    milvus.insert("docs_v3", [{"chunk_id": f"vlo-10k-fy2025:c000{i}", "company_id": "vlo", "doc_id": "vlo-10k-fy2025",
                               "doc_label": "FY2025 10-K", "doc_type": "10-K", "fiscal_year": 2025,
                               "vector": [0.1 * (i + 1)] * DIM, "text": f"t{i}", "page": 60 + i, "section": "body",
                               "heading": "", "type": "text", "locations": []} for i in range(3)])
    return conn, milvus, admin, alice


def test_user_gets_a_private_copy_with_the_same_vectors(world):
    import extract
    import samples
    from paths import DATA

    conn, milvus, admin, alice = world
    made = samples.give(conn, milvus, "docs_v3", alice)
    assert made == [f"u{alice}-vlo-10k-fy2025"]
    new = made[0]

    company = store.get_company(conn, f"u{alice}-vlo")
    assert company["owner_id"] == alice and company["sample_of"] == "vlo" and company["name"] == "Valero Energy"
    doc = store.get_document(conn, new)
    assert doc["status"] == "ready" and doc["sample_of"] == "vlo-10k-fy2025"
    assert doc["file"] == "uploads/vlo/vlo-10k-fy2025.pdf"  # the PDF is shared with the original

    rows = milvus.query("docs_v3", filter=f'doc_id == "{new}"', output_fields=["chunk_id", "company_id", "vector"])
    assert sorted(r["chunk_id"] for r in rows) == [f"{new}:c000{i}" for i in range(3)]
    assert {r["company_id"] for r in rows} == {f"u{alice}-vlo"}
    line = (DATA / "chunks" / new / "llamaparse_v2.jsonl").read_text(encoding="utf-8").splitlines()[0]
    assert json.loads(line)["chunk_id"] == f"{new}:c0000"
    facts = extract.connect_facts().execute("SELECT value, chunk_id FROM facts WHERE doc_id = ?", (new,)).fetchall()
    assert facts == [(122687.0, f"{new}:c0001")]


def test_deleted_samples_stay_deleted_until_restore(world):
    import samples

    conn, milvus, admin, alice = world
    new = samples.give(conn, milvus, "docs_v3", alice)[0]
    assert samples.give(conn, milvus, "docs_v3", alice) == []  # already received
    store.delete_document(conn, new)  # the user deleted it
    assert samples.give(conn, milvus, "docs_v3", alice) == []  # it does not come back after a server restart
    milvus.delete("docs_v3", filter=f'doc_id == "{new}"')
    assert samples.give(conn, milvus, "docs_v3", alice, mode="restore") == [new]  # 'Restore samples'


def test_admin_gets_no_copies_and_new_samples_reach_everyone(world):
    import samples

    conn, milvus, admin, alice = world
    assert samples.give_everyone(conn, milvus, "docs_v3") == {alice: [f"u{alice}-vlo-10k-fy2025"]}
    assert samples.give_everyone(conn, milvus, "docs_v3") == {}  # nothing to do the second time


def test_shared_pdf_is_kept_while_another_document_uses_it(world):
    import samples

    conn, milvus, admin, alice = world
    new = samples.give(conn, milvus, "docs_v3", alice)[0]
    assert store.file_in_use(conn, "uploads/vlo/vlo-10k-fy2025.pdf", new)  # the original still uses it
    store.delete_document(conn, "vlo-10k-fy2025")
    assert not store.file_in_use(conn, "uploads/vlo/vlo-10k-fy2025.pdf", new)
