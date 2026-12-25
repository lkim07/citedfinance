"""임베딩 백엔드 비교: 속도와 벡터가 얼마나 같은지. 인덱싱과 같은 텍스트(embed_text)로 잰다.

Usage:
    uv run --project backend python backend/scripts/bench_embed.py
    ... --chunks data/chunks/<doc_id>/llamaparse.jsonl --limit 400
    ... --backends torch      그다음  --backends onnx onnx-int8   (메모리가 작은 서버: 한 프로세스에 하나씩)

출력 (백엔드마다)
    seconds, chunks/s   인코딩 시간 (워밍업 제외). 문서 하나 처리 시간의 대부분이 이것이다
    cos mean / min      torch 벡터와의 코사인 유사도. 1.0 = 같은 벡터
    top10 overlap       청크 몇 개를 질문 삼아 찾았을 때, torch의 상위 10개와 겹치는 비율
속도만 보고 고르지 않는다: 최종 판정은 evals/eval_retrieval.py (quote recall 0.90, page recall 0.94 유지).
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
    model.encode(texts[:batch], batch_size=batch, normalize_embeddings=True)  # 워밍업: 첫 호출 준비 시간은 뺀다
    start = time.perf_counter()
    vecs = model.encode(texts, batch_size=batch, normalize_embeddings=True)
    return np.asarray(vecs), time.perf_counter() - start


def top10_overlap(base: np.ndarray, other: np.ndarray, queries: int = 50) -> float:
    """앞쪽 청크들을 질문으로 써서 두 벡터 집합의 검색 결과(상위 10개)가 얼마나 겹치나."""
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
    ref = DATA / "cache" / "bench_torch_vectors.npy"  # torch 결과: 백엔드를 따로 실행해도 비교할 수 있게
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
        cos = (base * vecs).sum(axis=1)  # 둘 다 정규화돼 있어서 내적 = 코사인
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
