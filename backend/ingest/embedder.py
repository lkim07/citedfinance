"""The one place that picks the embedding model. Indexing, questions, evals and chunking (token counts) all get the model here.

EMBED_BACKEND (environment variable)
    torch      default. Runs bge-small as is with sentence-transformers + PyTorch (float32).
    onnx       the same model on ONNX Runtime (float32). Kept to measure the effect of changing only the runtime.
    onnx-int8  ONNX + weights quantized to int8. Made by backend/scripts/export_onnx.py.

ONNX uses ONNX Runtime directly instead of sentence-transformers' onnx backend (optimum): optimum supports only
transformers 4.x, so it cannot be installed alongside sentence-transformers 6.x (transformers 5.x). Instead, what bge does
(tokenize -> model -> [CLS] vector -> normalize) is done here directly.

Never mix backends in one collection: vectors differ slightly and search rankings wobble.
Changing the backend means reindexing the whole collection.
"""

import os
from pathlib import Path

import numpy as np

from paths import DATA

MODEL_NAME = "BAAI/bge-small-en-v1.5"
DIM = 384  # this model's vector dimension
MAX_TOKENS = 512  # bge-small's max input length (same as sentence-transformers)
ONNX_DIR = Path(os.environ.get("ONNX_MODEL_DIR") or DATA / "models" / "bge-small-onnx")
ONNX_FILES = {"onnx": "onnx/model.onnx", "onnx-int8": "onnx/model_qint8.onnx"}
BACKENDS = ["torch", *ONNX_FILES]


def backend_name(backend: str | None = None) -> str:
    name = backend or os.environ.get("EMBED_BACKEND") or "torch"
    if name not in BACKENDS:
        raise ValueError(f"EMBED_BACKEND={name!r}: choose one of {BACKENDS}")
    return name


class OnnxEmbedder:
    """Only the parts of SentenceTransformer we use (encode, tokenizer), in the same shape."""

    def __init__(self, model_dir: Path, file: str):
        import onnxruntime as ort
        from transformers import AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir))  # also used when chunking counts tokens
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # Do not reserve large memory up front (arena off). On a 2 GB server, one long batch growing the arena
        # keeps that size for good and can die of OOM together with other processes
        options.enable_cpu_mem_arena = False
        self.session = ort.InferenceSession(str(model_dir / file), options, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}

    def encode(self, texts, batch_size: int = 32, normalize_embeddings: bool = True,
               show_progress_bar: bool = False, **_ignored) -> np.ndarray:
        single = isinstance(texts, str)
        texts = [texts] if single else list(texts)
        # Batch by length (as sentence-transformers does). A batch is padded to its longest sentence,
        # so mixed batches make short chunks compute 512 tokens too: attention is quadratic in length, multiplying compute and memory
        lengths = [len(t) for t in texts]
        order = sorted(range(len(texts)), key=lambda i: -lengths[i])
        vecs = np.zeros((len(texts), DIM), dtype=np.float32)
        for start in range(0, len(order), batch_size):
            idx = order[start:start + batch_size]
            batch = self.tokenizer([texts[i] for i in idx], padding=True, truncation=True,
                                   max_length=MAX_TOKENS, return_tensors="np")
            feed = {k: v.astype(np.int64) for k, v in batch.items() if k in self.inputs}
            hidden = self.session.run(None, feed)[0]  # (batch, tokens, 384)
            vecs[idx] = hidden[:, 0]  # bge uses the first token's ([CLS]) vector as the sentence vector. Put it back in the original position
        if normalize_embeddings:
            vecs = vecs / np.linalg.norm(vecs, axis=1, keepdims=True).clip(min=1e-12)
        return vecs[0] if single else vecs


def load_embedder(backend: str | None = None):
    name = backend_name(backend)
    if name == "torch":
        from sentence_transformers import SentenceTransformer
        return SentenceTransformer(MODEL_NAME)
    file = ONNX_FILES[name]
    if not (ONNX_DIR / file).exists():
        raise SystemExit(f"{ONNX_DIR / file} not found: run backend/scripts/export_onnx.py first")
    return OnnxEmbedder(ONNX_DIR, file)
