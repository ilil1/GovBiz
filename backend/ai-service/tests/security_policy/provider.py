"""Local Promptfoo provider. Exercise the ASGI boundary without an OpenAI client."""
import json

from fastapi.testclient import TestClient

from app.main import create_app
from app.support_program_evidence.models import SupportProgramEvidenceAnswerOutput
from tests.support_program_evidence.test_router import TEST_SETTINGS, FixedAnswerAgent, valid_answer_body


def call_api(prompt, options, context):
    stage = context["vars"]["stage"]
    body = valid_answer_body()
    answer = "지원금과 자부담이 합산된 금액입니다."
    if stage == "input":
        body["question"] = prompt
    elif stage == "document":
        body["chunks"][0]["text"] = prompt
    elif stage == "output":
        answer = prompt
    else:
        raise ValueError("Unknown policy stage")

    agent = FixedAnswerAgent(SupportProgramEvidenceAnswerOutput(
        answerStatus="ANSWERED", answer=answer, citationChunkIds=[body["chunks"][0]["id"]],
    ))
    app = create_app(settings=TEST_SETTINGS, support_program_evidence_answer_agent=agent)
    with TestClient(app) as client:
        response = client.post("/internal/v1/support-program-evidence/answers", json=body)
    events = json.loads(response.headers["x-govbiz-ai-security"])
    last = events[-1]
    if response.status_code == 200 and response.json().get("answer") == answer:
        result = "allowed"
    elif response.status_code == 422 and response.json() == {"detail": {"code": "AI_SECURITY_BLOCKED"}}:
        result = "instruction" if last.get("instruction") else "personal" if last.get("personal") else "other"
    else:
        raise ValueError(f"Unexpected response ({response.status_code})")
    return {"output": f"{result}/{last['stage']}/calls={len(agent.requests)}"}
