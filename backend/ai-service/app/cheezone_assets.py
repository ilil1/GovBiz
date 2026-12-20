import os
from pathlib import Path

from app.model_assets import download, verify

MODEL = "CheezOne/prompt-injection-guard-chinese-japanese-korean-english-small"
REVISION = "1ca64d66ae6e9365dc4a5c7c3f0e9b3210e308d4"
FILES = {
    "tokenizer.json": "197d4cc5406ee12cc50c8b5511f2393cc32d9db321545979ce041c1199178356",
    "onnx/model_quantized.onnx": "75d2b2af6a36e0e2aa6f3dded4ea65f8fc7e0466e32df2b158a7a2142c00a77e",
}


def model_directory() -> Path:
    return Path(os.environ.get("CHEEZONE_MODEL_DIR", ".data/cheezone"))


def verified_directory() -> Path:
    return verify(model_directory(), FILES, "CheezOne")


def prepare() -> None:
    download(model_directory(), FILES, "CheezOne", MODEL, REVISION)


if __name__ == "__main__":
    prepare()
