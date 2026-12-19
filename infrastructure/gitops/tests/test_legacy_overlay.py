"""Fixture for pre-migration Application sources used in offline tests."""

import json

from infrastructure.gitops.scripts.release.app_manifests import HOOKS, OPS, RUNNER, namespace

POD = "/spec/template/spec/"
CLAIM = "volumes/0/persistentVolumeClaim/claimName"


def target(name):
    return {"kind": "Job" if name in HOOKS else "Deployment", "name": name, "namespace": namespace(name)}


def runtime_overlay(values):
    """Expand the same Ops settings to sync and both Jobs, retaining hook-specific overrides."""
    patches = []
    for name in [n for n in values if n not in HOOKS] + list(HOOKS):
        settings = values[name] if name not in HOOKS else {**values[OPS], **values.get(name, {})}
        fields = {"containers/0/env": settings["env"]}
        if name == OPS:
            fields["containers/1/env"] = settings["env"]
        if name == RUNNER:
            fields[CLAIM] = settings["existingClaim"]
        operations = [
            {"op": "add", "path": POD + key, "value": val} for key, val in fields.items()
        ]
        patches.append({"target": target(name), "patch": json.dumps(operations, separators=(",", ":"))})
    return {"patches": patches}
