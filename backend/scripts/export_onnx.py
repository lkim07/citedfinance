"""bge-small을 ONNX(float32)로 내보내고 int8로 양자화한다. 한 번만 실행하면 된다.

Usage: uv run --project backend python backend/scripts/export_onnx.py

만드는 파일 (data/ 아래라 커밋되지 않는다):
    data/models/bge-small-onnx/tokenizer.json 등   토크나이저
    data/models/bge-small-onnx/onnx/model.onnx       float32, ~130 MB
    data/models/bge-small-onnx/onnx/model_qint8.onnx int8, ~35 MB

ONNX = 모델의 계산 그래프를 파일로 저장한 것. PyTorch 없이 ONNX Runtime만으로 돌릴 수 있다.
int8 동적 양자화 = 가중치(float32, 4바이트)를 정수(int8, 1바이트)와 배율로 바꾼다. '동적'은 활성값의
배율을 실행할 때 입력마다 계산한다는 뜻이라 보정 데이터가 필요 없다. 정수 행렬 곱셈은 ARM(노트북,
Graviton 서버)과 x86 모두 빠른 명령이 있다.
"""

import sys
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))

from embedder import MODEL_NAME, ONNX_DIR, ONNX_FILES  # noqa: E402


class LastHidden(torch.nn.Module):
    """HF 모델의 출력 중 마지막 층의 토큰 벡터만 내보낸다 (풀링과 정규화는 embedder.py가 한다)."""

    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, input_ids, attention_mask, token_type_ids):
        return self.model(input_ids=input_ids, attention_mask=attention_mask,
                          token_type_ids=token_type_ids).last_hidden_state


def main(model_name: str = MODEL_NAME, out: Path = ONNX_DIR) -> None:
    from onnxruntime.quantization import QuantType, quantize_dynamic
    from sentence_transformers import SentenceTransformer

    st = SentenceTransformer(model_name, device="cpu")
    hf, tokenizer = st[0].auto_model.eval(), st[0].tokenizer
    (out / "onnx").mkdir(parents=True, exist_ok=True)
    tokenizer.save_pretrained(str(out))

    sample = tokenizer(["Revenue increased due to higher demand.", "Net income"], padding=True, return_tensors="pt")
    names = ["input_ids", "attention_mask", "token_type_ids"]
    fp32, int8 = out / ONNX_FILES["onnx"], out / ONNX_FILES["onnx-int8"]
    torch.onnx.export(
        LastHidden(hf), tuple(sample[n] for n in names), str(fp32),
        input_names=names, output_names=["last_hidden_state"],
        dynamic_axes={**{n: {0: "batch", 1: "tokens"} for n in names}, "last_hidden_state": {0: "batch", 1: "tokens"}},
        opset_version=17, dynamo=False,  # TorchScript 내보내기: 추가 패키지 없이 BERT를 그대로 옮긴다
    )
    # per_channel: 가중치 행렬의 열마다 배율을 따로 둔다 (하나로 묶으면 값이 큰 열 때문에 작은 값들이 뭉개진다).
    # MatMul만: 계산량 대부분이 여기 있고, 임베딩 표와 LayerNorm은 float32로 남겨 정확도를 지킨다.
    # 첫 측정(전체 연산, 텐서 하나에 배율 하나): cos mean 0.977, top10 겹침 0.80으로 너무 많이 달라졌다
    quantize_dynamic(str(fp32), str(int8), weight_type=QuantType.QInt8, per_channel=True,
                     op_types_to_quantize=["MatMul"])
    for name, file in ONNX_FILES.items():
        path = out / file
        print(f"{name:10s} {path}  {path.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
