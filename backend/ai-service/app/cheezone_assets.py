"""빌드 시에만 공개 모델을 내려받고 실행 전에도 동일한 파일인지 확인한다."""
import hashlib
import os
import shutil
import tempfile
import urllib.request
from pathlib import Path

MODEL = "CheezOne/prompt-injection-guard-chinese-japanese-korean-english-small"
REVISION = "1ca64d66ae6e9365dc4a5c7c3f0e9b3210e308d4"
FILES = {
    "tokenizer.json": "197d4cc5406ee12cc50c8b5511f2393cc32d9db321545979ce041c1199178356",
    "onnx/model_quantized.onnx": "75d2b2af6a36e0e2aa6f3dded4ea65f8fc7e0466e32df2b158a7a2142c00a77e",
}


def _matches(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == digest


def model_directory() -> Path:
    return Path(os.environ.get("CHEEZONE_MODEL_DIR", ".data/cheezone"))


def verified_directory() -> Path:
    directory = model_directory()
    for name, digest in FILES.items():
        if not _matches(directory / name, digest):
            raise RuntimeError(f"CheezOne 파일 누락 또는 해시 불일치 ({name}). python -m app.cheezone_assets 실행 필요")
    return directory


def prepare() -> None:
    directory = model_directory()
    for name, digest in FILES.items():
        target = directory / name
        if _matches(target, digest):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            path = Path(staging) / target.name
            url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}"
            with urllib.request.urlopen(url, timeout=120) as response, path.open("wb") as output:
                shutil.copyfileobj(response, output)
            if not _matches(path, digest):
                raise RuntimeError(f"CheezOne SHA-256 불일치 ({name})")
            path.replace(target)
    print(f"CheezOne {REVISION} 검증 완료")


if __name__ == "__main__":
    prepare()
