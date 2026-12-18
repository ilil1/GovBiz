"""CheezOne INT8 모델을 CPU에서 실행해 프롬프트 인젝션 의심 문구를 찾는다."""
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from time import monotonic
from typing import NamedTuple

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from app.cheezone_assets import verified_directory

THRESHOLD = 0.92
TIMEOUT_SECONDS = 3
# 요청이 겹쳐도 프로세스당 한 세션만 실행하고, FastAPI 이벤트 루프를 점유하지 않는다.
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cheezone")


@cache
def load_model() -> tuple[Tokenizer, ort.InferenceSession]:
    path = verified_directory()
    ort.disable_telemetry_events()
    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokenizer.no_padding()
    tokenizer.enable_truncation(max_length=384, stride=128)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(
        str(path / "onnx/model_quantized.onnx"), sess_options=options, providers=["CPUExecutionProvider"],
    )
    return tokenizer, session


class Detection(NamedTuple):
    score_bps: int
    start: int
    end: int


def _classify(text: str, deadline: float) -> Detection | None:
    # 한 번에 대형 파일의 토큰을 전부 메모리에 올리지 않는다. 미완료는 정상 판정과 구분한다.
    if len(text) > 32_768:
        raise ValueError("CheezOne text limit exceeded")
    tokenizer, session = load_model()
    encoded = tokenizer.encode(text)
    for window in (encoded, *encoded.overflowing):
        if monotonic() >= deadline:
            raise TimeoutError
        logits = session.run(None, {
            "input_ids": np.asarray([window.ids], dtype=np.int64),
            "attention_mask": np.asarray([window.attention_mask], dtype=np.int64),
        })[0]
        if logits.shape != (1, 2) or not np.isfinite(logits).all():
            raise ValueError("Invalid CheezOne logits")
        # 모델 라벨 0 SAFE, 1 INJECTION. 첫 의심 구간의 점수만 만분율로 기록한다.
        weights = np.exp(logits[0] - logits.max())
        score = float(weights[1] / weights.sum())
        if score >= THRESHOLD:
            # 특수 토큰 (0, 0)을 빼고, 점수가 나온 창의 원문 위치를 그대로 사용한다.
            offsets = [(a, b) for a, b in window.offsets if a < b]
            return Detection(round(score * 10_000), offsets[0][0], offsets[-1][1])
    return None


async def observe(text: str) -> tuple[int, Detection | None] | None:
    """대기 시간을 포함한 검사 시간(ms)과 점수를 반환한다. 탐지 전용으로 차단 결정에는 관여하지 않는다."""
    started = monotonic()
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            detection = await asyncio.get_running_loop().run_in_executor(
                _worker, _classify, text, started + TIMEOUT_SECONDS,
            )
        return round((monotonic() - started) * 1000), detection
    except Exception as error:
        logging.getLogger(__name__).warning("cheezone_incomplete kind=%s", type(error).__name__)
        return None
