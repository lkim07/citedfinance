"""임베딩 모델을 고르는 한 곳. 인덱싱, 질문, 평가, 청킹(토큰 수)이 모두 여기서 모델을 받는다.

EMBED_BACKEND (환경 변수)
    torch      기본. sentence-transformers + PyTorch로 bge-small을 그대로 돌린다 (float32).
    onnx       같은 모델을 ONNX Runtime으로 (float32). 실행 엔진만 바꾼 효과를 따로 재려고 둔다.
    onnx-int8  ONNX + 가중치를 int8로 양자화한 모델. backend/scripts/export_onnx.py가 만든다.

ONNX는 sentence-transformers의 onnx 백엔드(optimum) 대신 ONNX Runtime을 직접 쓴다: optimum은 transformers
4.x만 지원해서 sentence-transformers 6.x(transformers 5.x)와 함께 설치할 수 없다. 대신 bge가 하는 일
(토큰화 -> 모델 -> [CLS] 벡터 -> 정규화)을 여기서 그대로 한다.

같은 컬렉션 안에서 백엔드를 섞으면 안 된다: 벡터가 조금씩 달라서 검색 순위가 흔들린다.
백엔드를 바꾸면 컬렉션을 전부 다시 인덱싱한다.
"""

import os
from pathlib import Path

import numpy as np

from paths import DATA

MODEL_NAME = "BAAI/bge-small-en-v1.5"
DIM = 384  # 이 모델의 벡터 차원
MAX_TOKENS = 512  # bge-small의 최대 입력 길이 (sentence-transformers와 같게)
ONNX_DIR = Path(os.environ.get("ONNX_MODEL_DIR") or DATA / "models" / "bge-small-onnx")
ONNX_FILES = {"onnx": "onnx/model.onnx", "onnx-int8": "onnx/model_qint8.onnx"}
BACKENDS = ["torch", *ONNX_FILES]


def backend_name(backend: str | None = None) -> str:
    name = backend or os.environ.get("EMBED_BACKEND") or "torch"
    if name not in BACKENDS:
        raise ValueError(f"EMBED_BACKEND={name!r}: choose one of {BACKENDS}")
    return name


class OnnxEmbedder:
    """SentenceTransformer에서 우리가 쓰는 부분(encode, tokenizer)만 같은 모양으로."""

    def __init__(self, model_dir: Path, file: str):
        import onnxruntime as ort
        from transformers import AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir))  # 청킹이 토큰 수를 셀 때도 쓴다
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # 메모리를 미리 크게 잡아 두지 않는다 (arena 끔). 2GB 서버에서 긴 묶음 하나가 arena를 키우면
        # 그 크기가 계속 유지되어 다른 프로세스와 함께 OOM으로 죽을 수 있다
        options.enable_cpu_mem_arena = False
        self.session = ort.InferenceSession(str(model_dir / file), options, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}

    def encode(self, texts, batch_size: int = 32, normalize_embeddings: bool = True,
               show_progress_bar: bool = False, **_ignored) -> np.ndarray:
        single = isinstance(texts, str)
        texts = [texts] if single else list(texts)
        # 길이순으로 묶는다 (sentence-transformers와 같다). 묶음은 가장 긴 문장 길이로 채워지므로(패딩),
        # 섞인 채로 묶으면 짧은 청크도 512토큰 계산을 한다: 어텐션은 길이의 제곱이라 계산과 메모리가 몇 배가 된다
        lengths = [len(t) for t in texts]
        order = sorted(range(len(texts)), key=lambda i: -lengths[i])
        vecs = np.zeros((len(texts), DIM), dtype=np.float32)
        for start in range(0, len(order), batch_size):
            idx = order[start:start + batch_size]
            batch = self.tokenizer([texts[i] for i in idx], padding=True, truncation=True,
                                   max_length=MAX_TOKENS, return_tensors="np")
            feed = {k: v.astype(np.int64) for k, v in batch.items() if k in self.inputs}
            hidden = self.session.run(None, feed)[0]  # (batch, tokens, 384)
            vecs[idx] = hidden[:, 0]  # bge는 첫 토큰([CLS])의 벡터를 문장 벡터로 쓴다. 원래 순서 자리에 넣는다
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
