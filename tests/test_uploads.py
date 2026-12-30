"""Upload API (Phase 9-2): folders, upload validation, duplicates, status, corrections, feedback.

Generated PDFs, a temporary database and a fake worker: no LlamaParse, model or Milvus.
"""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("multipart")  # FastAPI uses it for file uploads (forms)
pymupdf = pytest.importorskip("pymupdf")
from fastapi.testclient import TestClient  # noqa: E402

import auth_api  # noqa: E402
import main  # noqa: E402
import store  # noqa: E402
import uploads  # noqa: E402
import storage  # noqa: E402
from service import Deps  # noqa: E402


def cover_pdf(form="Form 10-K", fy_line="For the fiscal year ended June 29, 2025", name="LAM RESEARCH CORPORATION",
              extra=""):
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for line in [form, fy_line, name, "(Exact name of registrant as specified in its charter)", extra]:
        page.insert_text((72, y), line)
        y += 20
    data = doc.tobytes()
    doc.close()
    return data


# Instead of signing in (Phase 11-3): swap in this user. Folders are put in directly as this person's
# (created through the API, the id would get a 'u1-' prefix: test_company_folder_rules)
USER = {"id": 1, "email": "owner@example.com", "name": None, "plan": "free", "is_admin": False}


def folder(company_id, name, ticker=None, owner_id=1):
    with store.connect() as c:
        store.add_company(c, company_id, name, ticker, owner_id=owner_id)


class FakeWorker:
    def __init__(self):
        self.jobs = []

    def submit(self, doc_id):
        self.jobs.append(doc_id)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(uploads, "DATA", tmp_path)
    monkeypatch.setattr(storage, "BACKEND", storage.LocalStorage(tmp_path))  # PDFs go to a temp folder too (11-2b)
    main.STATE["deps"] = Deps(embedder=None, milvus=None, llm=None, model="m", router_model="m",
                              collection="test", registry=[])
    uploads.WORKER["worker"] = FakeWorker()
    uploads.WORKER["on_change"] = lambda: None
    main.app.dependency_overrides[auth_api.current_user] = lambda: USER
    with TestClient(main.app) as c:
        folder("lrcx", "Lam Research", "LRCX")
        yield c
    main.app.dependency_overrides.clear()
    main.STATE.clear()
    uploads.WORKER.update(worker=None, on_change=None)


def upload(client, data, company="lrcx", **form):
    return client.post(f"/companies/{company}/documents", files={"file": ("x.pdf", data, "application/pdf")},
                       data={k: str(v) for k, v in form.items()})


def test_company_folder_rules(client):
    r = client.post("/companies", json={"company_id": "lam", "name": "Lam"})
    assert r.status_code == 201 and r.json()["company_id"] == "u1-lam"  # ids differ per person: 'lam' does not collide
    assert r.json()["shared"] is False and r.json()["read_only"] is False
    assert client.post("/companies", json={"company_id": "lam", "name": "Lam"}).status_code == 409
    assert client.post("/companies", json={"company_id": "Bad Id!", "name": "x y"}).status_code == 422
    assert [c["company_id"] for c in client.get("/companies").json()] == ["lrcx", "u1-lam"]


def test_upload_reads_cover_and_queues(client, tmp_path):
    r = upload(client, cover_pdf())
    assert r.status_code == 202
    doc = r.json()["document"]
    assert doc["doc_id"] == "lrcx-10k-fy2025" and doc["status"] == "uploaded" and doc["period_end"] == "2025-06-29"
    assert doc["warning"] is None
    assert (tmp_path / "uploads" / "lrcx" / "lrcx-10k-fy2025.pdf").exists()
    assert uploads.WORKER["worker"].jobs == ["lrcx-10k-fy2025"]
    assert list((tmp_path / "uploads" / "_tmp").iterdir()) == []  # no temp files left


def test_same_file_twice_is_not_processed_twice(client):
    data = cover_pdf()
    upload(client, data)
    r = upload(client, data)
    assert r.status_code == 200 and r.json()["created"] is False
    assert uploads.WORKER["worker"].jobs == ["lrcx-10k-fy2025"]


def test_different_file_same_year_is_a_conflict(client):
    upload(client, cover_pdf())
    assert upload(client, cover_pdf(extra="a different version")).status_code == 409


def test_wrong_company_cover_is_a_warning(client):
    r = upload(client, cover_pdf(name="Applied Materials, Inc."))
    assert r.status_code == 202 and "Applied Materials" in r.json()["document"]["warning"]


def test_rejects_non_pdf_amendment_unknown_folder(client):
    assert upload(client, b"hello, not a pdf").status_code == 400
    r = upload(client, cover_pdf(form="Form 10-K/A"))
    assert r.status_code == 400 and "10-K/A" in r.json()["detail"]
    assert upload(client, cover_pdf(), company="nope").status_code == 404


def test_proxy_upload_asks_for_the_fiscal_year(client):
    """A proxy cover has no 'fiscal year ended': the user decides which year it covers (decision 041)."""
    data = cover_pdf(form="SCHEDULE 14A", fy_line="Definitive Proxy Statement")
    r = upload(client, data)
    assert r.status_code == 422 and "proxy" in r.json()["detail"]["message"]
    r = upload(client, data, fiscal_year=2025)
    assert r.status_code == 202
    doc = r.json()["document"]
    assert doc["doc_id"] == "lrcx-def14a-fy2025" and doc["doc_type"] == "DEF 14A"


def test_missing_fiscal_year_can_be_given_by_the_user(client):
    data = cover_pdf(fy_line="Annual report")
    r = upload(client, data)
    assert r.status_code == 422 and "fiscal_year" in r.json()["detail"]["detected"]["missing"]
    r = upload(client, data, fiscal_year=2025)
    assert r.status_code == 202 and r.json()["document"]["doc_id"] == "lrcx-10k-fy2025"


def test_too_large(client, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_BYTES", 100)
    assert upload(client, cover_pdf()).status_code == 413


def test_correction_is_saved_as_feedback_and_reprocessed(client):
    upload(client, cover_pdf())
    with store.connect() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready")
    r = client.patch("/documents/lrcx-10k-fy2025", json={"period_end": "2025-06-28", "note": "typo on cover"})
    assert r.status_code == 202
    assert client.get("/documents/lrcx-10k-fy2025").json()["period_end"] == "2025-06-28"
    assert uploads.WORKER["worker"].jobs == ["lrcx-10k-fy2025", "lrcx-10k-fy2025"]
    with store.connect() as c:
        fb = dict(c.execute("SELECT * FROM feedback").fetchone())
    assert fb["kind"] == "metadata" and '"2025-06-29"' in fb["context"]


def test_correction_waits_for_processing_and_retry_needs_failure(client):
    upload(client, cover_pdf())
    assert client.patch("/documents/lrcx-10k-fy2025", json={"fiscal_year": 2024}).status_code == 409
    assert client.post("/documents/lrcx-10k-fy2025/retry").status_code == 409
    with store.connect() as c:
        store.set_status(c, "lrcx-10k-fy2025", "failed", error="parsing: timeout")
    assert client.post("/documents/lrcx-10k-fy2025/retry").status_code == 202


def test_feedback(client):
    r = client.post("/feedback", json={"kind": "answer", "message": "wrong total", "context": {"q": "why"}})
    assert r.status_code == 201
    assert client.post("/feedback", json={"kind": "praise", "message": "nice"}).status_code == 422
    assert client.post("/feedback", json={"kind": "number", "message": "x y z", "doc_id": "nope"}).status_code == 404


def test_rename_folder_keeps_the_id(client):
    r = client.patch("/companies/lrcx", json={"name": "Lam Research Corp.", "ticker": "lrcx"})
    assert r.status_code == 200 and r.json() == {**r.json(), "company_id": "lrcx", "name": "Lam Research Corp.",
                                                  "ticker": "LRCX"}
    assert client.patch("/companies/nope", json={"name": "Nope"}).status_code == 404


def test_rename_document_does_not_reprocess(client):
    upload(client, cover_pdf())
    with store.connect() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready")
        before = store.get_document(c, "lrcx-10k-fy2025")["updated_at"]
    r = client.patch("/documents/lrcx-10k-fy2025", json={"title": "Lam annual report 2025"})
    assert r.status_code == 200 and r.json()["title"] == "Lam annual report 2025"
    assert r.json()["status"] == "ready" and r.json()["updated_at"] == before  # not reprocessed
    assert uploads.WORKER["worker"].jobs == ["lrcx-10k-fy2025"]  # only once, at upload
    assert client.patch("/documents/lrcx-10k-fy2025", json={"title": ""}).json()["title"] is None


def test_delete_marks_and_hands_over_to_the_worker(client):
    """The API does not delete: it marks 'deleting' and queues the worker. The worker deletes (test_cancel.py)."""
    upload(client, cover_pdf())
    r = client.delete("/documents/lrcx-10k-fy2025")  # allowed even while processing = cancel the upload
    assert r.status_code == 202 and r.json()["status"] == "deleting"
    assert client.get("/documents/lrcx-10k-fy2025").json()["status"] == "deleting"
    assert uploads.WORKER["worker"].jobs == ["lrcx-10k-fy2025", "lrcx-10k-fy2025"]  # upload + delete
    assert client.delete("/documents/lrcx-10k-fy2025").status_code == 202  # even when pressed twice
    assert len(uploads.WORKER["worker"].jobs) == 2  # not queued again


def test_built_in_documents_cannot_be_deleted(client):
    with store.connect() as c:
        store.add_company(c, "amat", "Applied Materials", "AMAT")
        store.add_document(c, {"doc_id": "amat-10k-fy2025", "company_id": "amat", "doc_type": "10-K",
                               "fiscal_year": 2025, "file": "amat_10k_fy2025.pdf", "sha256": "a" * 64}, "ready")
    assert client.delete("/documents/amat-10k-fy2025").status_code == 403


def test_delete_folder(client):
    empty = client.post("/companies", json={"company_id": "empty", "name": "Empty folder"}).json()["company_id"]
    assert client.delete(f"/companies/{empty}").status_code == 200  # empty folders go at once
    upload(client, cover_pdf())
    r = client.delete("/companies/lrcx")  # with documents: mark them all for deletion; the worker deletes the folder last
    assert r.status_code == 202 and r.json()["documents"] == ["lrcx-10k-fy2025"]
    assert client.get("/documents/lrcx-10k-fy2025").json()["status"] == "deleting"
    assert client.get("/companies").json()[0]["deleting"] == 1
    assert upload(client, cover_pdf(extra="x"), company="lrcx").status_code == 409  # no uploads to a folder being deleted


def test_folder_with_built_in_documents_cannot_be_deleted(client):
    with store.connect() as c:
        store.add_company(c, "amat", "Applied Materials", "AMAT")
        store.add_document(c, {"doc_id": "amat-10k-fy2025", "company_id": "amat", "doc_type": "10-K",
                               "fiscal_year": 2025, "file": "amat_10k_fy2025.pdf", "sha256": "a" * 64}, "ready")
    assert client.delete("/companies/amat").status_code == 403
    assert client.get("/documents/amat-10k-fy2025").json()["status"] == "ready"


def test_move_to_the_right_folder(client, tmp_path):
    """An Applied Materials 10-K uploaded to the Lam folder by mistake -> move it to the AMAT folder."""
    folder("amat", "Applied Materials", "AMAT")
    r = upload(client, cover_pdf(name="Applied Materials, Inc.", fy_line="For the fiscal year ended October 26, 2025"))
    assert "company mismatch" in r.json()["document"]["warning"]
    assert client.post("/documents/lrcx-10k-fy2025/move", json={"company_id": "amat"}).status_code == 409  # still processing
    with store.connect() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready", warning=r.json()["document"]["warning"])
        store.rename_document(c, "lrcx-10k-fy2025", "AMAT annual report")

    r = client.post("/documents/lrcx-10k-fy2025/move", json={"company_id": "amat"})
    assert r.status_code == 202 and r.json()["doc_id"] == "amat-10k-fy2025"
    moved = client.get("/documents/amat-10k-fy2025").json()
    assert moved["company_id"] == "amat" and moved["status"] == "uploaded" and moved["title"] == "AMAT annual report"
    assert moved["warning"] is None  # now the cover and folder match
    assert moved["replaces"] == "lrcx-10k-fy2025"  # once ready, the worker deletes the old document (test_cancel.py)
    assert client.get("/documents/lrcx-10k-fy2025").json()["status"] == "ready"  # until then the old document stays
    assert uploads.WORKER["worker"].jobs[-1] == "amat-10k-fy2025"
    assert client.post("/documents/lrcx-10k-fy2025/move", json={"company_id": "amat"}).status_code == 409
    assert (tmp_path / "uploads" / "amat" / "amat-10k-fy2025.pdf").exists()


def test_move_conflicts_and_rules(client, tmp_path):
    folder("amat", "Applied Materials")
    upload(client, cover_pdf())
    upload(client, cover_pdf(extra="another copy"), company="amat")
    with store.connect() as c:
        store.set_status(c, "lrcx-10k-fy2025", "ready")
    r = client.post("/documents/lrcx-10k-fy2025/move", json={"company_id": "amat"})
    assert r.status_code == 409  # amat already has an FY2025 10-K
    assert client.get("/documents/lrcx-10k-fy2025").json()["status"] == "ready"  # the old document stays
    assert (tmp_path / "uploads" / "amat" / "amat-10k-fy2025.pdf").exists()  # that folder's PDF stays too
    assert client.post("/documents/lrcx-10k-fy2025/move", json={"company_id": "lrcx"}).status_code == 400
    assert client.post("/documents/lrcx-10k-fy2025/move", json={"company_id": "nope"}).status_code == 404

def test_google_folder_accepts_alphabet_cover(client):
    """Beta feedback round 2: uploading an Alphabet 10-Q to a 'Google' folder showed a company mismatch warning."""
    folder("goog", "Google", "GOOGL")
    r = upload(client, cover_pdf(name="Alphabet Inc."), company="goog")
    assert r.status_code == 202, r.text  # received and waiting to be processed
    assert not (r.json()["document"]["warning"] or "").startswith("company mismatch")


def test_renaming_the_folder_clears_the_mismatch(client):
    """Renaming the folder to the cover's company clears the warning. Other warnings remain."""
    r = upload(client, cover_pdf(name="Applied Materials, Inc.", fy_line="For the fiscal year ended October 26, 2025"))
    doc_id = r.json()["document"]["doc_id"]
    warning = r.json()["document"]["warning"]
    assert warning.startswith("company mismatch")
    with store.connect() as c:
        store.set_status(c, doc_id, "ready", warning=f"{warning}; numbers need review: 1 check(s) failed")

    assert client.patch("/companies/lrcx", json={"name": "Something Else"}).status_code == 200
    w = client.get(f"/documents/{doc_id}").json()["warning"]
    assert "but this folder is 'Something Else'" in w  # still different: rewritten with the new name

    assert client.patch("/companies/lrcx", json={"name": "Applied Materials"}).status_code == 200
    assert client.get(f"/documents/{doc_id}").json()["warning"] == "numbers need review: 1 check(s) failed"
