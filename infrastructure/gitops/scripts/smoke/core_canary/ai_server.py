"""Only mounted in disposable kind. Keep the AI HTTP stack and replace the model decision."""
import asyncio
import os

from app.gov_agent.models import GovAgentDecision
from app.gov_agent.router import get_supervisor
from app.main import create_app

case = os.environ["LAB_CASE"]


class LocalSupervisor:
    async def decide(self, request):
        if request.message != "Find support programs":
            raise ValueError("Unexpected lab input")
        if case == "error":
            raise ValueError("Simulated model response failure")
        if case == "slow":
            await asyncio.sleep(26)
        return GovAgentDecision(action="SEARCH")


app = create_app()
app.dependency_overrides[get_supervisor] = LocalSupervisor
