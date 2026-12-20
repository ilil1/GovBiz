"""Load standalone verification modules and the AI fixtures used by LLMOps CI."""

import os
import sys
from pathlib import Path

import pytest

llmops = Path(__file__).resolve().parents[1]
ai_service = llmops.parents[1] / "backend/ai-service"
verification = llmops / "verification"
sys.path[:0] = [
    str(verification),
    str(verification / "traces"),
    str(ai_service),
]


@pytest.fixture
def local_ai_trace(monkeypatch):
    """Use the HTTP fixture and local model without contacting the deployment's prompt store."""
    monkeypatch.setenv("CORE_TRACE_FIXTURE", "true")
    monkeypatch.setenv("LLMOPS_PROMPT_RELEASES_ENABLED", "false")
    if "KOMASK_MODEL_DIR" not in os.environ:
        monkeypatch.setenv("KOMASK_MODEL_DIR", str(ai_service / ".data/komask"))
    if "CHEEZONE_MODEL_DIR" not in os.environ:
        monkeypatch.setenv("CHEEZONE_MODEL_DIR", str(ai_service / ".data/cheezone"))
