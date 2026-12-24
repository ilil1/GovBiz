"""KoMask (ChungRyeung) 한국어 NER와 공고 서비스의 문맥 규칙."""
import json
import re
from functools import cache
from itertools import pairwise

import numpy as np
import onnxruntime as ort
from presidio_analyzer import EntityRecognizer, RecognizerResult
from tokenizers import Tokenizer

from app.komask_assets import verified_directory

TYPES = {"PERSON": "[이름]", "ADDRESS": "[상세주소]", "BANK_ACCOUNT": "[계좌번호]"}
_ACCOUNT = re.compile(r"(?<!\d)\d(?:[ -]?\d){9,15}(?!\d)")
_BANK = re.compile(r"(?:계좌(?:\s*번호)?|입금처|통장번호|환급계좌)(?:은|는|로)?[ :：]*$")
_DETAIL = re.compile(r"(?:로|길|동|리|가)\s*\d|\d+\s*(?:동|호|번지)|아파트|빌라")
_HOME_ADDRESS = re.compile(
    r"(?:자택(?:\s*주소)?|거주지|집\s*주소|배송지|수령지)(?:는|은|가)?[ :：]+"
    r"((?:[가-힣0-9]+[ ]+){0,6}[가-힣0-9]+(?:로|길|동|리|가) *\d+(?:-\d+)?(?:번지)?"
    r"(?: *\d+(?:동|호)){0,2})"
)
_PERSON_HINT = re.compile(r"(?:성명|이름|대표자?|담당자|신청인|신청자|저는|본인|수령인)(?:은|는)?[ :：]*$")
_PERSON_SUFFIX = re.compile(r"\s*(?:님|씨|대표|과장|주임|입니다|라고)")
_FUNDING_TERM = r"(?:지원금|보조금|사업비|현금|현물)"
_FUNDING_PREFIX = re.compile(rf"{_FUNDING_TERM}\s*(?:과|와|및|[·,+])?\s*$")
_COST_DETAIL = re.compile(
    rf"금|률|\s*(?:과|와|및|[·,+])\s*{_FUNDING_TERM}|"
    r"(?:이|은|을|의|도|으로)?\s*(?:비율|비중|금액|한도|내역|합산|정산|납부|현금|현물|얼마|"
    r"필수|의무|면제|포함|제외|없이|관련\s*문의|\d[\d,.]*\s*(?:%|[만억]?\s*원))"
)
_RESIDENCE = re.compile(r"(?:자택|거주지|집\s*주소|배송지|수령지)")


@cache
def load_model():
    path = verified_directory()
    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokenizer.no_padding()
    tokenizer.enable_truncation(max_length=256, stride=48)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(str(path / "onnx/model_int8.onnx"), options, providers=["CPUExecutionProvider"])
    labels = json.loads((path / "label_map.json").read_text())
    return tokenizer, session, [labels[str(i)] for i in range(len(labels))]


def _entities(text):
    tokenizer, session, labels = load_model()
    encoded = tokenizer.encode(text)
    # 겹치는 창에서 경계보다 안쪽 토큰의 판정을 우선한다.
    tokens = {}
    for window in (encoded, *encoded.overflowing):
        logits = session.run(None, {
            "input_ids": np.asarray([window.ids], dtype=np.int64),
            "attention_mask": np.asarray([window.attention_mask], dtype=np.int64),
            "token_type_ids": np.asarray([window.type_ids], dtype=np.int64),
        })[0][0]
        if logits.shape != (len(window.ids), len(labels)) or not np.isfinite(logits).all():
            raise ValueError("Invalid KoMask output")
        probs = np.exp(logits - logits.max(axis=1, keepdims=True))
        probs /= probs.sum(axis=1, keepdims=True)
        for i, (offset, label) in enumerate(zip(window.offsets, logits.argmax(axis=1))):
            depth = min(i, len(logits) - 1 - i)
            if offset[0] < offset[1] and (offset not in tokens or tokens[offset][0] < depth):
                tokens[offset] = (depth, labels[label], float(probs[i, label]))
    current = None
    for (start, end), (_, tag, score) in tokens.items():
        prefix, _, kind = tag.partition("-")
        if current and prefix == "I" and current.entity_type == kind:
            current.end = end
            current.score = max(current.score, score)
            continue
        if current:
            yield current
        current = RecognizerResult(kind, start, end, score) if kind in TYPES else None
    if current:
        yield current


def _listed_names(text, candidates):
    """연속된 두 이름 후보 사이의 연결 표현을 찾아 이름 구간에서 분리한다."""
    listed = set()
    for index, (left, right) in enumerate(pairwise(candidates)):
        if left.entity_type != "PERSON" or right.entity_type != "PERSON":
            continue
        gap = text[left.end:right.start].strip()
        # KoMask가 연결 조사를 앞 이름 끝이나 뒤 이름 시작에 포함할 수 있다.
        if not gap and left.end - left.start >= 3 and text[left.end - 1] in "과와":
            left.end -= 1
        elif left.end == right.start and right.end - right.start >= 3 and text[right.start] in "과와":
            right.start += 1
        elif gap not in ("과", "와", "및", ",", "·"):
            continue
        listed.update((index, index + 1))
    return listed


class KoreanPiiRecognizer(EntityRecognizer):
    def __init__(self):
        super().__init__(supported_entities=list(TYPES), supported_language="ko")

    def analyze(self, text, entities, nlp_artifacts=None):
        hits = []
        if "BANK_ACCOUNT" in entities:
            for match in _ACCOUNT.finditer(text):
                if _BANK.search(text[max(0, match.start() - 24):match.start()]):
                    hits.append(RecognizerResult("BANK_ACCOUNT", *match.span(), 0.99))
        if "ADDRESS" in entities:
            for match in _HOME_ADDRESS.finditer(text):
                hits.append(RecognizerResult("ADDRESS", *match.span(1), 0.99))
        if not re.search("[가-힣]", text):
            return hits
        candidates = [h for h in _entities(text) if h.entity_type in entities and h.score >= 0.8]
        listed = _listed_names(text, candidates)
        for index, hit in enumerate(candidates):
            value = text[hit.start:hit.end]
            context = text[max(0, hit.start - 20):hit.start]
            if hit.entity_type == "ADDRESS":
                # 광역 지역·지원 자격과 개인 거주지를 구분한다.
                if not (_DETAIL.search(value) or _RESIDENCE.search(context)):
                    continue
                if re.search(r"(?:행사장|접수처|설명회 장소|교육장)[ :：]*$", context):
                    continue
            elif hit.entity_type == "PERSON":
                suffix = text[hit.end:hit.end + 8]
                # 짧은 일반 명사·어미를 높은 모델 점수만으로 차단하지 않는다.
                if not re.fullmatch(r"[가-힣]{2,5}", value) or suffix.startswith("요"):
                    continue
                if index in listed:
                    # 나열 뒤의 신청 표현과 받침이 모두 일치할 때만 끝 조사를 분리한다.
                    if len(value) >= 4 and re.match(r"\s+(?:공동|함께|같이|신청|접수|지원|참여)", suffix):
                        has_final_consonant = (ord(value[-2]) - ord("가")) % 28 != 0
                        if value[-1] in ("이은" if has_final_consonant else "가는"):
                            hit.end -= 1
                elif not _PERSON_HINT.search(context):
                    # 사람을 지칭하는 단서가 없을 때만 지원사업 검색 용어를 구분한다.
                    if not _PERSON_SUFFIX.match(suffix):
                        if len(value) != 3:
                            continue
                        if value == "부울경" and re.match(r"\s*지역", suffix):
                            continue
                        if value == "예창패" and re.match(r"\s*같은\s*거\s*찾", suffix):
                            continue
                        if value == "자부담" and (_FUNDING_PREFIX.search(context) or _COST_DETAIL.match(suffix)):
                            continue
                    if hit.start and text[hit.start - 1].isalpha():
                        continue
            elif not (_ACCOUNT.fullmatch(value) and re.search(
                "은행|계좌|통장|입금|송금|환급", context + text[hit.end:hit.end + 10],
            )):
                continue
            hits.append(hit)
        return hits
