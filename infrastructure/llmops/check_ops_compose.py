"""Check rendered Compose JSON from stdin without printing credentials or starting services."""

import json
import re
import sys


def check(config):
    services = config["services"]
    prefect = services["prefect"]
    assert prefect.get("restart") == "unless-stopped", (
        "Prefect must recover after Docker restarts while respecting manual stops"
    )
    health = prefect.get("healthcheck", {})
    assert (
        health.get("test")
        and health["test"][0] in {"CMD", "CMD-SHELL"}
        and not health.get("disable")
    ), "Prefect readiness healthcheck required"
    for name in ("evaluation-runner", "ops-sync"):
        assert (
            services[name].get("depends_on", {}).get("prefect", {}).get("condition")
            == "service_healthy"
        ), "Ops workers must wait for Prefect readiness"
    for name in ("langfuse-web", "langfuse-worker"):
        health = services[name].get("healthcheck", {})
        assert (
            health.get("test")
            and health["test"][0] in {"CMD", "CMD-SHELL"}
            and not health.get("disable")
        ), "Langfuse web and worker healthchecks required"
        assert (
            services["evaluation-runner"]
            .get("depends_on", {})
            .get(name, {})
            .get("condition")
            == "service_healthy"
        ), "Evaluation runner must wait for Langfuse web and worker health"
    writer = next(
        item
        for item in services["evaluation-runner"]["volumes"]
        if item["target"] == "/results"
    )
    assert writer["type"] == "volume" and not writer.get("read_only"), "Writable runner results volume required"
    for name in ("ops-service", "ops-sync"):
        service = services[name]
        mounts = {item["target"]: item for item in service.get("volumes", [])}
        assert mounts["/results"]["source"] == writer["source"], "Unexpected result volume"
        assert all(mounts[path].get("read_only") for path in ("/results", "/evaluation-data")), (
            "Ops must only read the legacy results and evidence mounts"
        )
        assert service["environment"]["LLMOPS_LIVE_ENABLED"] == "false", (
            "Paid evaluation forbidden"
        )
        assert service["environment"].get("LLMOPS_LIVE_FORCE_DISABLED") == "true", (
            "Paid evaluation force-disable required"
        )
    runner = services["evaluation-runner"]["environment"]
    assert runner["LLMOPS_LIVE_ENABLED"] == "false" and not runner.get(
        "OPENAI_API_KEY"
    ), "Paid runner forbidden"

    bridge = config.get("networks", {}).get("ops-bridge")
    if bridge is not None:
        assert bridge.get("internal") is True and bridge.get("driver") == "bridge", (
            "Private Docker bridge required"
        )
        assert not bridge.get("external"), "Compose must own its private bridge"
        state_id = bridge.get("labels", {}).get("dev.govbiz.state-id", "")
        assert re.fullmatch(r"[a-f0-9]{32}", state_id), "Bridge state identity missing"
        assert bridge.get("name", "").endswith("-ops-" + state_id[:12]), (
            "Bridge network identity mismatch"
        )
        members = {
            name
            for name, service in services.items()
            if "ops-bridge" in service.get("networks", {})
        }
        assert members == {"prefect"}, (
            "Only Prefect may join the bridge"
        )
        assert all("default" in services[name]["networks"] for name in members), (
            "Compose internal routes must remain"
        )
        assert all(
            port.get("host_ip") == "127.0.0.1"
            for port in services["prefect"].get("ports", [])
        ), "Prefect must remain loopback-only"
        # Traverse the merged graph, including indirect dependencies, before runner startup.
        # A completed bootstrap job can start MySQL even though it never appears as running.
        local_ops = {
            "ops-bootstrap", "ops-service", "ops-sync", "ops-mysql", "auth-core", "auth-mysql"
        }
        pending = {"evaluation-runner"}
        visited = set()
        while pending:
            name = pending.pop()
            assert name not in local_ops, f"Kubernetes bridge must not start local Ops: {name}"
            if name in visited:
                continue
            visited.add(name)
            pending.update(services[name].get("depends_on", {}))


if __name__ == "__main__":
    try:
        check(json.load(sys.stdin))
    except (AssertionError, KeyError, TypeError, ValueError) as error:
        message = (
            str(error) if isinstance(error, AssertionError) else "Invalid Compose model"
        )
        raise SystemExit(message) from None
    print(
        "PASS: Ops database, local read-only evidence and isolated evaluation runner"
    )
