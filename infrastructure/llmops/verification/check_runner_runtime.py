"""Verify a built runner's tokenizer and installed metadata without model calls."""

import argparse
import json
from pathlib import Path
from unittest.mock import patch


def verify(root=None):
    import tiktoken
    import tiktoken.registry
    from govbiz_evaluation_contracts.execution_spec import build_release, read_release

    from govbiz_evaluation_contracts import resources

    release = read_release()
    if release != build_release(root):
        raise ValueError("Runner release differs from accepted source")
    inputs = Path(resources.__file__).parent / "_inputs"
    if any(inputs.rglob("*.json")):
        raise ValueError("Runner must not bundle archived input data")
    # A warm process cache must not hide absent/corrupt tokenizer files.
    # Preserve the real tiktoken cache lookup and checksum; forbid its download fallback.
    with (
        patch.dict(tiktoken.registry.ENCODINGS, {}, clear=True),
        patch(
            "tiktoken.load.read_file",
            side_effect=OSError("Tokenizer data must be bundled in the image"),
        ),
    ):
        encoding = tiktoken.get_encoding("cl100k_base")
        text = "격리 실행기 토크나이저 검증"
        if encoding.decode(encoding.encode_ordinary(text)) != text:
            raise ValueError("Runner tokenizer round trip differs")
    return {
        "status": "PASS",
        "tokenizer": encoding.name,
        "bundled_evaluation_files": 0,
        "model_api_calls": 0,
        "evaluation_executed": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.root), ensure_ascii=False))
