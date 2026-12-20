import os
from pathlib import Path

from app.model_assets import download, verify

MODEL = "chungryeung/korean-pii-koelectra-small-ner-komask"
REVISION = "710c14544f44c5dfefbd056289f690c014c03c1a"
FILES = {
    "LICENSE": "8d182d379b76704d55210a8bef74986baa6076cef04ee1fe7c0fdbf6940a501b",
    "NOTICE": "ec489672ccd73fa3a6e36e29c321b6673d0e3158e47195b9ae675f04b47bed62",
    "label_map.json": "501091c2fed8b5ce5bd9f14ab4fb4bb474035297aad30745d5ec0982253b50b0",
    "onnx/model_int8.onnx": "7cab7be4d6eae63ff9b4c25847a1539eab1f61f8f4457d02c7193adfb78f55da",
    "tokenizer.json": "9bc85a2412ae3694bffac69cb152a9aafd59fd0357e540a343fa9daa62099c38",
}


def model_directory() -> Path:
    return Path(os.environ.get("KOMASK_MODEL_DIR", ".data/komask"))


def verified_directory() -> Path:
    return verify(model_directory(), FILES, "KoMask")


def prepare() -> None:
    download(model_directory(), FILES, "KoMask", MODEL, REVISION)


if __name__ == "__main__":
    prepare()
