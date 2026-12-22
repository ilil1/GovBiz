"""Host-only fault injector. Never mount the Docker socket into a workflow."""
import json
import re
import subprocess
import sys
import time

from prepare import guard


def docker(*args, data=None):
    return subprocess.check_output(["docker", *args], text=True, input=data, timeout=30).strip()


def target(name, timing, run, info):
    short = timing["container"]
    if not (timing["run"] == run and re.fullmatch("[a-f0-9]{12}", short)
            and info["Id"][:12] == short and info["Config"]["Hostname"] == short
            and info["Config"]["Image"] == name + ":actions"
            and re.fullmatch("/" + name + "-deploy-[0-9]+", info["Name"])
            and list(info["NetworkSettings"]["Networks"]) == [name]
            and info["State"]["Running"] and info["HostConfig"]["AutoRemove"]
            and "LAB_LABEL=joint-deploy" in info["Config"]["Env"]
            and "LAB_NAME=" + name in info["Config"]["Env"]):
        raise ValueError("Not the designated disposable deployment worker")
    return info["Id"]


def main(run):
    name = guard()
    path = f"/mirror/timing-{run}"
    mirror = name + "-git"
    deadline = time.monotonic() + 1100
    while time.monotonic() < deadline:
        raw = docker("exec", mirror, "sh", "-c", f"if test -f {path}.json; then cat {path}.json; fi")
        if raw:
            break
        time.sleep(2)
    else:
        raise TimeoutError("No interruption point")
    timing = json.loads(raw)
    short = timing["container"]
    if not re.fullmatch("[a-f0-9]{12}", short):
        raise ValueError("Invalid container ID")
    info, = json.loads(docker("container", "inspect", short))
    identifier = target(name, timing, run, info)
    event = dict(run=run, container=short, interrupted=time.time())
    docker("kill", "--signal=KILL", identifier)
    docker("exec", "-i", mirror, "sh", "-c", f"cat > {path}.kill", data=json.dumps(event))
    print("HOST_SIGKILL", event)


if __name__ == "__main__":
    main(int(sys.argv[1]))
