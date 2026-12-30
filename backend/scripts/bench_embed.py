"""Compare embedding backends: speed and how similar the vectors are. Measured on the same text as indexing (embed_text).

Usage:
    uv run --project backend python backend/scripts/bench_embed.py
    ... --chunks data/chunks/<doc_id>/llamaparse.jsonl --limit 400
    ... --backends torch      then  --backends onnx onnx-int8   (on a small-memory server: one per process)

Output (per backend)
    seconds, chunks/s   encoding time (excluding warmup). Most of the time to process a document is this
    cos mean / min      cosine similarity with the torch vectors. 1.0 = identical vectors
    top10 overlap       using some chunks as queries, the share overlapping torch's top 10
Speed alone does not decide: the final call is evals/eval_retrieval.py (quote recall 0.90, page recall 0.94 must hold).
"""

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))

from embedder import BACKENDS, load_embedder  # noqa: E402
from paths import DATA  # noqa: E402


def biggest_chunk_file() -> Path:
    files = sorted((DATA / "chunks").glob("*/*.jsonl"), key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise SystemExit(f"no chunk files under {DATA / 'chunks'}: pass --chunks")
    return files[0]


def load_texts(path: Path, limit: int) -> list[str]:
    with open(path, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return [r.get("embed_text") or r["text"] for r in rows][:limit or None]


def encode(model, texts: list[str], batch: int = 32) -> tuple[np.ndarray, float]:
    model.encode(texts[:batch], batch_size=batch, normalize_embeddings=True)  # warmup: exclude first-call setup time
    start = time.perf_counter()
    vecs = model.encode(texts, batch_size=batch, normalize_embeddings=True)
    return np.asarray(vecs), time.perf_counter() - start


def top10_overlap(base: np.ndarray, other: np.ndarray, queries: int = 50) -> float:
    """Using the first chunks as queries, how much the two vector sets' search results (top 10) overlap."""
    picks = np.linspace(0, len(base) - 1, num=min(queries, len(base)), dtype=int)
    shared = 0
    for i in picks:
        a = set(np.argsort(-(base @ base[i]))[:10])
        b = set(np.argsort(-(other @ other[i]))[:10])
        shared += len(a & b)
    return shared / (10 * len(picks))


def main(chunks: Path | None, limit: int, backends: list[str], batch: int = 32) -> None:
    path = chunks or biggest_chunk_file()
    texts = load_texts(path, limit)
    print(f"{len(texts)} chunks from {path}, batch {batch}\n", flush=True)
    print(f"{'backend':10s} {'seconds':>8s} {'chunks/s':>9s} {'cos mean':>9s} {'cos min':>8s} {'top10':>6s}")
    ref = DATA / "cache" / "bench_torch_vectors.npy"  # torch results: so backends run separately can still be compared
    base = np.load(ref) if backends[0] != "torch" and ref.exists() else None
    if base is not None and len(base) != len(texts):
        base = None
    for name in backends:
        vecs, seconds = encode(load_embedder(name), texts, batch)
        if name == "torch":
            ref.parent.mkdir(parents=True, exist_ok=True)
            np.save(ref, vecs)
        if base is None:
            base = vecs
        cos = (base * vecs).sum(axis=1)  # both are normalized, so the dot product = cosine
        print(f"{name:10s} {seconds:8.1f} {len(texts) / seconds:9.1f} {cos.mean():9.4f} {cos.min():8.4f} "
              f"{top10_overlap(base, vecs):6.2f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare embedding backends on real chunks")
    parser.add_argument("--chunks", type=Path, help="a chunk jsonl (default: the largest under data/chunks)")
    parser.add_argument("--limit", type=int, default=0, help="first N chunks only (0 = all)")
    parser.add_argument("--backends", nargs="+", default=BACKENDS, choices=BACKENDS,
                        help="the first one is the reference for cosine and overlap")
    parser.add_argument("--batch", type=int, default=32, help="chunks per batch (smaller = less memory)")
    args = parser.parse_args()
    main(args.chunks, args.limit, args.backends, args.batch)
