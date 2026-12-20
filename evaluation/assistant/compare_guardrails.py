"""고정된 AI Service 세 버전에서 같은 도구 계획과 응답을 재생한다. Core와 LLM은 대역을 쓴다."""

import asyncio
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
AI = Path("backend/ai-service")
REVISIONS = {
    "before": "034ec242c63375fc61fc16cd9df2cebb3548c63e",
    "initial": "413ea496d639775f03b6cd3668fa6ba223ccb28a",
    "batch": "354a3aacc341078d8e204dc1f47c97d67b5563ad",
}
ARGUMENTS = {
    "region_type": {"region": []},
    "role_enum": {"seekingRole": "OTHER"},
    "keyword_length": {"keyword": "가" * 101},
    "extra_field": {"page": 1},
}
REPLIES = ("unknown_id", "duplicate_id", "wrong_name")


def direct_checks(messages, tools, schemas):
    """현재 버전과 같은 입력을 별도로 판정한다. 실제 실행 경로에는 관여하지 않는다."""
    from pydantic import ValidationError

    calls = messages[0]["tool_calls"]
    issues = []
    if tools is not None:
        allowed = {tool["function"]["name"] for tool in tools}
        for call in calls:
            name = call["function"]["name"]
            if name not in allowed:
                issues.append("TOOL_NOT_ALLOWED")
                continue
            try:
                schemas[name].model_validate_json(call["function"]["arguments"])
            except ValidationError:
                issues.append("ARGUMENTS_INVALID")
    else:
        names = {call["id"]: call["function"]["name"] for call in calls}
        seen = set()
        for reply in messages[1:]:
            key = reply["tool_call_id"]
            if key not in names:
                issues.append("UNKNOWN_CALL_ID")
            elif key in seen:
                issues.append("DUPLICATE_RESULT")
            elif names[key] != reply["name"]:
                issues.append("NAME_MISMATCH")
            seen.add(key)
    return issues


def replay(stage):
    # 스냅샷마다 독립 프로세스에서 해당 버전의 앱과 테스트 대역을 불러온다.
    sys.path.insert(0, str(Path.cwd()))
    from fastapi.testclient import TestClient
    from langchain_core.tools import StructuredTool

    from app.main import create_app
    from tests.assistant_agent import conftest as fixtures
    from tests.assistant_agent.fakes import ScriptedChatModel, tool_call_message
    from tests.assistant_agent.test_graph import Harness, PROFILE_CALL, READY, SEARCH_CALL, partner_answer
    from tests.assistant_agent.test_router import PATH, SETTINGS

    assert Path(sys.modules["app.main"].__file__).resolve().is_relative_to(Path.cwd())
    request = fixtures.request_data.__wrapped__(fixtures.help_entries.__wrapped__(), fixtures.principal.__wrapped__())
    classification = {**fixtures.empty_classification.__wrapped__(), "intent": "PARTNER_MATCH"}
    plans = {"valid": (PROFILE_CALL, SEARCH_CALL)}
    plans.update({case: (PROFILE_CALL, (SEARCH_CALL[0], args)) for case, args in ARGUMENTS.items()})
    plans.update({case: plans["valid"] for case in REPLIES})
    plans["three_reasons"] = (("list_saved_programs", {}), ("test-only", {}), (SEARCH_CALL[0], {"region": []}))

    checks, violations, reference = [], [], []
    schemas = {}
    if stage == "batch":
        from app.assistant_agent.models import AssistantAgentRequest
        from app.assistant_agent.tools import build_tools

        principal = AssistantAgentRequest.model_validate(request).principal
    if stage != "before":
        from app import ai_guardrails

        original_check = ai_guardrails._check

        async def observe(messages, *, rail_types, tools=None):
            result = await original_check(messages, rail_types=rail_types, tools=tools)
            if rail_types[0].name in ("TOOL_CALL", "TOOL_RESULT"):
                checks.append(rail_types[0].name)
                violations.extend(v.violation_type.name for v in result.tool_violations or ())
                if stage == "batch":
                    reference.extend(direct_checks(messages, tools, schemas))
            return result

        ai_guardrails._check = observe

    original_invoke = StructuredTool.ainvoke
    original_generate = ScriptedChatModel._agenerate

    def run(case, calls):
        plan = tool_call_message(*calls)
        harness = Harness(classify=[classification], agent=[plan], timeout=30)
        if stage == "batch" and not schemas:
            schemas.update({tool.name: tool.args_schema for tool in build_tools(harness.client, principal)})

        async def generate(self, *args, **kwargs):
            # 계획을 한 번 더 세우거나 바로 답변하는 두 경로를 모두 지원한다.
            if not self.responses:
                answer = partner_answer("21") if case == "valid" else partner_answer()
                self.responses.append(answer if self.structured_schemas else READY)
            return await original_generate(self, *args, **kwargs)

        async def invoke(self, *args, **kwargs):
            message = await original_invoke(self, *args, **kwargs)
            if self.name == SEARCH_CALL[0]:
                if case == "unknown_id":
                    message.tool_call_id = "test-only"
                elif case == "duplicate_id":
                    message.tool_call_id = plan.tool_calls[0]["id"]
                elif case == "wrong_name":
                    message.name = PROFILE_CALL[0]
            return message

        checks.clear()
        violations.clear()
        reference.clear()
        try:
            with patch.object(StructuredTool, "ainvoke", invoke), patch.object(ScriptedChatModel, "_agenerate", generate):
                with TestClient(create_app(settings=SETTINGS, assistant_agent_service=harness.service)) as client:
                    response = client.post(PATH, json=request)
        finally:
            asyncio.run(harness.client.aclose())
        harness.assert_complete()
        blocked = response.status_code == 422 and response.json().get("detail") == {"code": "AI_SECURITY_BLOCKED"}
        assert response.status_code == 200 or blocked, (case, response.status_code, response.text[:200])
        if case == "valid":
            assert response.status_code == 200 and response.json()["cards"][0]["id"] == "21"
        rows = json.loads(response.headers.get("x-govbiz-ai-security", "[]"))
        labels = ("invalidArgs", "toolNotAllowed", "intentMismatch", "resultIdError", "duplicateResult", "nameMismatch")
        return {
            "http": response.status_code,
            "core": sorted(r.url.path.split("/")[-1] for r in harness.fake.requests),
            "model_after_plan": len(harness.agent_model.calls) > 1,
            "nemo_call_checks": checks.count("TOOL_CALL"),
            "nemo_result_checks": checks.count("TOOL_RESULT"),
            "nemo_violations": sorted(violations),
            **({"reference_violations": sorted(reference)} if stage == "batch" else {}),
            "o4_reasons": {k: row[k] for row in rows for k in labels if row.get(k)},
        }

    return {case: run(case, calls) for case, calls in plans.items()}


def snapshot(stage, revision):
    archive = subprocess.check_output(
        ["git", "archive", "--format=tar", revision, AI / "app", AI / "tests/assistant_agent"], cwd=ROOT,
    )
    env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR", "LANG") if k in os.environ}
    env.update(
        KOMASK_MODEL_DIR=str(ROOT / AI / ".data/komask"),
        CHEEZONE_MODEL_DIR=str(ROOT / AI / ".data/cheezone"),
        HF_HUB_OFFLINE="1", NEMO_GUARDRAILS_NO_USAGE_STATS="1", TOKENIZERS_PARALLELISM="false",
    )
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(folder, filter="data")
        raw = subprocess.check_output(
            [sys.executable, "-B", Path(__file__).resolve(), "--snapshot", stage],
            cwd=Path(folder) / AI, env=env, timeout=150,
        )
        return json.loads(raw)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--snapshot"]:
        print(json.dumps(replay(sys.argv[2])))
    else:
        packages = ("nemoguardrails", "pydantic", "langchain-core", "langgraph")
        reports = {"versions": {pkg: version(pkg) for pkg in packages}, "commits": REVISIONS}
        for stage, revision in REVISIONS.items():
            print(f"{stage} ({revision[:7]})", file=sys.stderr, flush=True)
            reports[stage] = snapshot(stage, revision)
        print(json.dumps(reports, indent=2, ensure_ascii=False))
