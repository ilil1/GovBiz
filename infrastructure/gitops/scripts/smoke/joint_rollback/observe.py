"""Use the real watcher with only the private lab's repository identity substituted."""
import json
import os
from pathlib import Path
import re

from infrastructure.eks.scripts import rollback_watch as watcher


def private_lab():
    repo = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"ilil1/govbiz-joint-lab-[0-9a-f]{7,12}", repo):
        raise SystemExit("Refusing non-lab repository")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    if not event["repository"]["private"] or event["repository"]["full_name"] != repo:
        raise SystemExit("Refusing non-private lab")
    return repo, event


if __name__ == "__main__":
    watcher.REPO, event = private_lab()
    watcher.WORKFLOW = ".github/workflows/release.yml"
    if not watcher.watch(event):
        raise SystemExit("No matching interrupted joint rollback")
    print("RERUN_ACCEPTED", event["workflow_run"]["id"])
