"""Chunks (jsonl) -> embeddings -> Milvus collection.

Usage: uv run --project backend python backend/ingest/index.py --collection <name> --chunks <file.jsonl> [<file.jsonl> ...]
Example: ... --collection docs_v2_2 --chunks data/chunks/amat-10k-fy2025/llamaparse.jsonl data/chunks/amat-10k-fy2024/llamaparse.jsonl

Several documents go into one collection, told apart by metadata (doc_id, fiscal_year) (decision 019).
Collection names carry the chunking version or document set, so different setups can be compared side by side.
"""

import argparse
import json
from pathlib import Path

from pymilvus import DataType, MilvusClient
from paths import MILVUS_URI
from registry import get_doc
from embedder import DIM, MODEL_NAME, load_embedder  # noqa: F401  (MODEL_NAME: compatibility with old imports)

DB_PATH = MILVUS_URI  # a file path = Milvus Lite, a server address = Milvus/Zilliz (paths.py)


def load_chunks(path: Path) -> list[dict]:
    """jsonl: one chunk per line."""
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def create_collection(client: MilvusClient, name: str) -> None:
    """For the CLI: rebuild the collection (= table) from scratch. Drops an existing one with the same name.

    The upload pipeline must not use this: other documents' chunks would vanish too (it uses ensure_collection).
    """
    if client.has_collection(name):
        client.drop_collection(name)
    ensure_collection(client, name)


def ensure_collection(client: MilvusClient, name: str) -> None:
    """Create only if missing."""
    if client.has_collection(name):
        return

    # Schema: decide up front which fields to store with which types (like SQL's CREATE TABLE)
    schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=64)  # 'amat-10k-fy2025:c0123'
    schema.add_field("company_id", DataType.VARCHAR, max_length=32)  # filter: company boundary (decision 033)
    schema.add_field("doc_id", DataType.VARCHAR, max_length=64)  # filter: one document only
    schema.add_field("doc_label", DataType.VARCHAR, max_length=32)  # citation label: 'FY2025 10-K'
    schema.add_field("doc_type", DataType.VARCHAR, max_length=16)  # filter: 10-K / DEF 14A / 8-K
    schema.add_field("fiscal_year", DataType.INT64)  # filter: one year only
    schema.add_field("vector", DataType.FLOAT_VECTOR, dim=DIM)
    schema.add_field("text", DataType.VARCHAR, max_length=TEXT_BYTES)  # original text, shown to the LLM and the screen
    schema.add_field("page", DataType.INT64)
    schema.add_field("section", DataType.VARCHAR, max_length=16)  # body / exhibit: used in filters
    schema.add_field("heading", DataType.VARCHAR, max_length=HEADING_BYTES)
    schema.add_field("type", DataType.VARCHAR, max_length=16)
    schema.add_field("locations", DataType.JSON)  # [{page, bbox}, ...]: used for highlights

    # Index: how to search vectors. FLAT is exact, comparing against every vector one by one.
    # With hundreds of chunks it is fast enough. At millions, use an approximate index (HNSW, etc.)
    index_params = client.prepare_index_params()
    index_params.add_index(field_name="vector", index_type="FLAT", metric_type="COSINE")

    client.create_collection(name, schema=schema, index_params=index_params)


def main(collection: str, chunk_files: list[Path]) -> None:
    chunks = []
    for path in chunk_files:
        part = load_chunks(path)
        print(f"loaded {len(part)} chunks from {path}")
        chunks += part

    # Embeddings are made from embed_text (with the context header). The stored text is the original
    model = load_embedder()  # EMBED_BACKEND (embedder.py)
    vectors = model.encode(
        [c["embed_text"] for c in chunks],
        batch_size=32,
        normalize_embeddings=True,
        show_progress_bar=True,
    )

    client = MilvusClient(DB_PATH)
    create_collection(client, collection)

    client.insert(collection, build_rows(chunks, vectors))

    stats = client.get_collection_stats(collection)
    print(f"collection '{collection}': {stats['row_count']} rows in {DB_PATH}")


HEADING_BYTES, TEXT_BYTES = 512, 16384  # same as max_length in the schema


def fit(value: str, limit: int) -> str:
    """Milvus VARCHAR max_length is in bytes. Cut so no UTF-8 character is split in the middle."""
    data = value.encode("utf-8")
    return value if len(data) <= limit else data[:limit].decode("utf-8", errors="ignore")


def build_rows(chunks: list[dict], vectors) -> list[dict]:
    # The company comes from the registry, not the chunk file: a fact has one source of truth.
    # So chunk files made earlier can be used as is without rechunking
    company_of = {d: get_doc(d)["company_id"] for d in {c["doc_id"] for c in chunks}}
    for c in chunks:  # cutting a body loses evidence: stop instead of cutting silently
        if len(c["text"].encode("utf-8")) > TEXT_BYTES:
            raise ValueError(f"{c['chunk_id']}: text is {len(c['text'].encode('utf-8'))} bytes > {TEXT_BYTES}")
    return [
        {
            "chunk_id": c["chunk_id"],
            "company_id": company_of[c["doc_id"]],
            "doc_id": c["doc_id"],
            "doc_label": c["doc_label"],
            "doc_type": c["doc_type"],
            "fiscal_year": c["fiscal_year"],
            "vector": v.tolist(),
            "text": c["text"],
            "page": c["page"],
            "section": c["section"],
            # VARCHAR fields do not accept None. The heading is for display, so cutting a long one is fine
            "heading": fit(c["heading"] or "", HEADING_BYTES),
            "type": c["type"],
            "locations": c["locations"],
        }
        for c, v in zip(chunks, vectors)
    ]


PROGRESS_EVERY = 64  # report progress every this many chunks (twice the embedding batch of 32)


def encode_with_progress(model, texts: list[str], on_progress=None, every: int = PROGRESS_EVERY):
    """Split encode into slices to report progress. Results come in the same order as one encode call.

    Sort everything by length first, then slice: sorting each slice separately mixes long and short chunks in a batch
    and adds padding (in decision 063's measurements this difference changed speed a lot).
    """
    order = sorted(range(len(texts)), key=lambda i: -len(texts[i]))
    vectors = [None] * len(texts)  # one vector per row: whatever the model returns (array, list), it goes back in its original place
    for start in range(0, len(order), every):
        idx = order[start:start + every]
        part = model.encode([texts[i] for i in idx], batch_size=32, normalize_embeddings=True)
        for i, vector in zip(idx, part):
            vectors[i] = vector
        if on_progress:
            on_progress(min(start + every, len(texts)), len(texts))
    return vectors


def replace_document(client: MilvusClient, collection: str, doc_id: str, chunks: list[dict], model,
                     on_progress=None) -> int:
    """For the upload pipeline: delete this document's chunks and insert them again.

    Milvus inserts the same chunk_id again as a duplicate without an error. So reprocessing deletes first.
    With upsert alone, old chunks remain when reparsing produces fewer chunks. Any number of runs gives the same result (idempotent).
    """
    if any(c["doc_id"] != doc_id for c in chunks):
        raise ValueError("chunks from another document")
    ensure_collection(client, collection)
    vectors = encode_with_progress(model, [c["embed_text"] for c in chunks], on_progress)
    client.delete(collection, filter=f'doc_id == "{doc_id}"')
    client.insert(collection, build_rows(chunks, vectors))
    return len(chunks)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Chunks -> Milvus collection")
    parser.add_argument("--collection", required=True)
    parser.add_argument("--chunks", required=True, nargs="+", type=Path)
    args = parser.parse_args()
    main(args.collection, args.chunks)
