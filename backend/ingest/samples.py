"""샘플 회사를 사용자마다 복사해 준다 (decision 060, 베타 피드백 1.1, 2.3).

공유 샘플 폴더(owner_id NULL)는 관리자의 원본이고, 일반 사용자에게는 보이지 않는다. 대신 사용자마다
자기 복사본을 받는다: 비공개 폴더라서 PDF를 더하고 지우고 옮길 수 있다.

복사는 다시 처리하지 않는다 (파싱, 임베딩, 숫자 추출 없음). 몇 초면 끝나고 비용이 없다.
    회사 행      u{사용자}-{원본}            sample_of = 원본 폴더
    문서 행      u{사용자}-...               sample_of = 원본 문서, PDF 파일은 원본과 같이 쓴다
    청크 파일    data/chunks/{새 문서}/       chunk_id, doc_id만 바꿔 쓴다
    Milvus      원본 행을 읽어 같은 벡터로     chunk_id, doc_id, company_id만 바꿔 넣는다
    숫자        numbers.db의 facts            doc_id, chunk_id만 바꿔 넣는다

언제:
- 가입할 때, 그리고 서버가 켜질 때 (이미 가입한 사람, 새로 생긴 샘플): mode="new".
  sample_copies에 받은 기록이 있는 샘플은 건너뛴다. 사용자가 지운 샘플이 다시 생기지 않는다.
- '샘플 다시 받기' 버튼: mode="restore". 지금 폴더에 복사본이 없는 샘플을 다시 받는다.
"""

from __future__ import annotations

import json
import re
import sqlite3

import extract
import store
from paths import DATA

MODES = ("new", "restore")
USER_PREFIX = re.compile(r"^u\d+-")  # 관리자가 공유로 바꾼 자기 폴더: 'u1-goog' -> 'goog'


def target_company_id(user_id: int, sample_company_id: str) -> str:
    return f"u{user_id}-{USER_PREFIX.sub('', sample_company_id)}"


def target_doc_id(sample_doc: dict, company_id: str) -> str:
    """원본 문서 id의 회사 부분만 바꾼다: 'amat-10k-fy2025' -> 'u7-amat-10k-fy2025'."""
    src, cid = sample_doc["doc_id"], sample_doc["company_id"]
    rest = src[len(cid):] if src.startswith(cid) else f"-{USER_PREFIX.sub('', src)}"
    return company_id + rest


def sample_users(conn: sqlite3.Connection) -> list[int]:
    """샘플을 받는 사람: 관리자가 아니고 막히지 않은 사용자. 관리자는 원본을 직접 본다."""
    try:
        return [r[0] for r in conn.execute("SELECT id FROM users WHERE is_admin = 0 AND disabled_at IS NULL")]
    except sqlite3.OperationalError:  # 계정 표가 아직 없다 (계정 없이 돌리는 로컬 도구, 테스트)
        return []


def plan(conn: sqlite3.Connection, user_id: int, mode: str = "new") -> list[tuple[dict, str, str]]:
    """받을 샘플 [(원본 문서, 새 폴더 id, 새 문서 id)]. 복사는 하지 않는다."""
    if mode not in MODES:
        raise ValueError(mode)
    received = {r[0] for r in conn.execute("SELECT sample_doc_id FROM sample_copies WHERE user_id = ?", (user_id,))}
    have = {r[0] for r in conn.execute(
        "SELECT d.sample_of FROM documents d JOIN companies c USING (company_id)"
        " WHERE c.owner_id = ? AND d.sample_of IS NOT NULL AND d.status != 'deleting'", (user_id,))}
    todo = []
    for company in store.list_companies(conn):
        if company.get("owner_id") is not None:
            continue
        cid = target_company_id(user_id, company["company_id"])
        for doc in store.list_documents(conn, company["company_id"]):  # ready만
            skip = doc["doc_id"] in received if mode == "new" else doc["doc_id"] in have
            if not skip:
                todo.append((doc, cid, target_doc_id(doc, cid)))
    return todo


def copy_chunks(src_doc: str, dst_doc: str) -> None:
    folder = DATA / "chunks" / src_doc
    for path in folder.glob("*.jsonl") if folder.exists() else []:
        out = DATA / "chunks" / dst_doc / path.name
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(path, encoding="utf-8") as f, open(out, "w", encoding="utf-8") as g:
            for line in f:
                if line.strip():
                    c = json.loads(line)
                    c["chunk_id"] = c["chunk_id"].replace(src_doc, dst_doc, 1)
                    c["doc_id"] = dst_doc
                    g.write(json.dumps(c, ensure_ascii=False) + "\n")


def copy_vectors(milvus, collection: str, src_doc: str, dst_doc: str, dst_company: str) -> int:
    """원본 문서의 Milvus 행을 그대로(같은 벡터) 새 id로 넣는다."""
    fields = ["chunk_id", "company_id", "doc_id", "doc_label", "doc_type", "fiscal_year", "vector", "text",
              "page", "section", "heading", "type", "locations"]
    rows = milvus.query(collection, filter=f'doc_id == "{src_doc}"', output_fields=fields, limit=16384)
    for r in rows:
        r["chunk_id"] = r["chunk_id"].replace(src_doc, dst_doc, 1)
        r["doc_id"], r["company_id"] = dst_doc, dst_company
        r["vector"] = [float(x) for x in r["vector"]]
    for i in range(0, len(rows), 500):
        milvus.insert(collection, rows[i:i + 500])
    return len(rows)


def copy_facts(src_doc: str, dst_doc: str) -> None:
    conn = extract.connect_facts()
    try:
        with conn:
            rows = conn.execute(f"SELECT {extract.COLUMNS} FROM facts WHERE doc_id = ?", (src_doc,)).fetchall()
            conn.execute("DELETE FROM facts WHERE doc_id = ?", (dst_doc,))
            conn.executemany(f"INSERT INTO facts ({extract.COLUMNS}) VALUES ({', '.join('?' * 11)})",
                             [(dst_doc, *r[1:10], r[10].replace(src_doc, dst_doc, 1)) for r in rows])
    finally:
        conn.close()


def give(conn: sqlite3.Connection, milvus, collection: str, user_id: int, mode: str = "new") -> list[str]:
    """한 사용자에게 샘플을 복사한다. 만든 문서 id 목록을 돌려준다 (없으면 빈 목록)."""
    made = []
    for doc, cid, new_id in plan(conn, user_id, mode):
        sample_company = store.get_company(conn, doc["company_id"])
        store.add_company(conn, cid, sample_company["name"], sample_company["ticker"], owner_id=user_id)
        with conn:
            conn.execute("UPDATE companies SET sample_of = ? WHERE company_id = ?", (doc["company_id"], cid))
        copy = {"doc_id": new_id, "company_id": cid, "doc_type": doc["doc_type"], "fiscal_year": doc["fiscal_year"],
                "period_end": doc["period_end"], "file": doc["file"], "sha256": doc["sha256"]}
        _, created = store.add_document(conn, copy, "uploaded")
        if created:
            # 벡터, 청크, 숫자를 먼저 옮기고 맨 끝에 ready: 중간에 멈추면 uploaded로 남아 재시작 때 처리된다
            copy_chunks(doc["doc_id"], new_id)
            copy_vectors(milvus, collection, doc["doc_id"], new_id, cid)
            copy_facts(doc["doc_id"], new_id)
            with conn:
                conn.execute("UPDATE documents SET exhibit_start_page = ?, source_url = ?, filing_url = ?, warning = ?,"
                             " title = ?, sample_of = ?, status = 'ready', updated_at = ? WHERE doc_id = ?",
                             (doc["exhibit_start_page"], doc["source_url"], doc["filing_url"], doc["warning"],
                              doc["title"], doc["doc_id"], store.now(), new_id))
            made.append(new_id)
        with conn:
            conn.execute("INSERT OR REPLACE INTO sample_copies (user_id, sample_doc_id, doc_id, copied_at)"
                         " VALUES (?, ?, ?, ?)", (user_id, doc["doc_id"], new_id, store.now()))
    return made


def give_everyone(conn: sqlite3.Connection, milvus, collection: str) -> dict[int, list[str]]:
    """서버가 켜질 때: 아직 받지 않은 샘플을 모든 사용자에게 (이미 가입한 사람, 새로 생긴 샘플)."""
    return {uid: made for uid in sample_users(conn) if (made := give(conn, milvus, collection, uid))}
