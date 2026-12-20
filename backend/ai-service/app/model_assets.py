"""빌드 시에만 공개 모델을 내려받고 실행 전에도 동일한 파일인지 확인한다."""
import hashlib
import shutil
import tempfile
import urllib.request
from pathlib import Path


def _matches(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == digest


def verify(directory: Path, files: dict[str, str], label: str) -> Path:
    for name, digest in files.items():
        if not _matches(directory / name, digest):
            raise RuntimeError(f"{label} 파일 누락 또는 해시 불일치 ({name}). python -m app.{label.lower()}_assets 실행 필요")
    return directory


def download(directory: Path, files: dict[str, str], label: str, model: str, revision: str) -> None:
    for name, digest in files.items():
        target = directory / name
        if _matches(target, digest):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            path = Path(staging) / target.name
            url = f"https://huggingface.co/{model}/resolve/{revision}/{name}"
            with urllib.request.urlopen(url, timeout=120) as response, path.open("wb") as output:
                shutil.copyfileobj(response, output)
            if not _matches(path, digest):
                raise RuntimeError(f"{label} SHA-256 불일치 ({name})")
            path.replace(target)
    print(f"{label} {revision} 검증 완료")
