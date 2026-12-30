"""Export bge-small to ONNX (float32) and quantize it to int8. Only needs to run once.

Usage: uv run --project backend python backend/scripts/export_onnx.py

Files it makes (under data/, so not committed):
    data/models/bge-small-onnx/tokenizer.json etc.   tokenizer
    data/models/bge-small-onnx/onnx/model.onnx       float32, ~130 MB
    data/models/bge-small-onnx/onnx/model_qint8.onnx int8, ~35 MB

ONNX = the model's computation graph saved as a file. It runs on ONNX Runtime alone, without PyTorch.
Dynamic int8 quantization = weights (float32, 4 bytes) become integers (int8, 1 byte) plus a scale. 'Dynamic' means activation
scales are computed per input at run time, so no calibration data is needed. Integer matrix multiplication has fast instructions
on both ARM (laptop, Graviton server) and x86.
"""

import sys
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))

from embedder import MODEL_NAME, ONNX_DIR, ONNX_FILES  # noqa: E402


class LastHidden(torch.nn.Module):
    """Export only the last layer's token vectors from the HF model's outputs (pooling and normalization are done in embedder.py)."""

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
        opset_version=17, dynamo=False,  # TorchScript export: moves BERT as is without extra packages
    )
    # per_channel: a separate scale for each column of the weight matrix (with one scale, large-valued columns crush the small values).
    # MatMul only: most of the compute is here, and the embedding table and LayerNorm stay float32 to keep accuracy.
    # First measurement (all ops, one scale per tensor): cos mean 0.977, top-10 overlap 0.80 changed too much
    quantize_dynamic(str(fp32), str(int8), weight_type=QuantType.QInt8, per_channel=True,
                     op_types_to_quantize=["MatMul"])
    for name, file in ONNX_FILES.items():
        path = out / file
        print(f"{name:10s} {path}  {path.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
