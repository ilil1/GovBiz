"""한 평가 실행의 중간 데이터. 파일 시스템에 기록하지 않는다."""

from pathlib import PurePosixPath


class MemoryResults:
    def __init__(self, files=None, name=""):
        self.files = {} if files is None else files
        self.name = name

    def __truediv__(self, value):
        name = str(PurePosixPath(self.name) / str(value)) if self.name else str(value)
        return MemoryResults(self.files, name)

    @property
    def parent(self):
        parent = str(PurePosixPath(self.name).parent)
        return MemoryResults(self.files, "" if parent == "." else parent)

    @property
    def suffix(self):
        return PurePosixPath(self.name).suffix

    def with_suffix(self, suffix):
        return MemoryResults(self.files, str(PurePosixPath(self.name).with_suffix(suffix)))

    def resolve(self):
        return self

    def mkdir(self, *args, **kwargs):
        pass

    def read_bytes(self):
        return self.files[self.name]

    def read_text(self, encoding="utf-8"):
        return self.read_bytes().decode(encoding)

    def write_bytes(self, raw):
        self.files[self.name] = bytes(raw)

    def write_text(self, value, encoding="utf-8", **kwargs):
        self.write_bytes(value.encode(encoding))

    def replace(self, destination):
        destination.write_bytes(self.files.pop(self.name))


def flush_results(client, output):
    """저장된 모든 결과를 검증한 다음 DB 쓰기를 종료한다."""
    from hashlib import sha256
    from govbiz_evaluation_contracts.artifact_files import RESULT_FILES
    import re

    prefix = output.name + "/"
    allowed = (RESULT_FILES - {"evaluation/report.html", "evaluation/comparison.json"}) | {"evaluation/results.json"}
    records = {}
    for path, raw in output.files.items():
        if not path.startswith(prefix):
            continue
        name = path[len(prefix):]
        receipt = re.fullmatch(r"capture/usage-(0|[1-9][0-9]{0,2})\.json", name)
        if name in allowed or (receipt and int(receipt.group(1)) <= 511):
            records[name] = raw
        elif not re.fullmatch(r"inputs/managed/[^/]+/(?:fixture|capture)\.json", name):
            raise RuntimeError("Unrecognized evaluation data in memory")
    inventory = {}
    for name in sorted(records, key=lambda value: (value == "evaluation/manifest.json", value)):
        raw = records[name]
        client.put(name, raw)
        if client.get(client.run_id, name) != raw:
            raise RuntimeError("Stored evaluation result differs")
        inventory[name] = sha256(raw).hexdigest()
    client.finish_journal(inventory)
