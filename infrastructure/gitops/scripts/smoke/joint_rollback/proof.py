"""Joint recovery on a disposable kind cluster. No credentials or images from EKS."""
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import patch

from infrastructure.eks.scripts import gitops as g
from observe import private_lab
from prepare import guard, kubectl

OPS, RUNNER = g.OPS, g.RUNNER
PAIR = [OPS, RUNNER]
NS = {OPS: "govbiz-msa", RUNNER: "govbiz-evaluation"}
SETTINGS = {"runtime": {n: {"env": {"LLMOPS_LIVE_ENABLED": "false"}} for n in PAIR}}
ROOT = Path.cwd()
MIRROR = Path("/mirror/lab.git")
require = g.release.require


def git(*args):
    return g.git_bytes(ROOT, *args).decode().strip()


def wait(check, timeout=600):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(4)
    raise TimeoutError("Timed out waiting for lab workload")


def images(lab, candidate=False):
    return {n: lab + ":" + role + ("-candidate" if candidate else "")
            for n, role in zip(PAIR, ("ops", "runner"))}


def workload(name, record):
    def container(role, image):
        return dict(name=role, image=image, imagePullPolicy="Never",
                    envFrom=[{"secretRef": {"name": "lab-runtime"}}],
                    env=[{"name": "LLMOPS_LIVE_ENABLED", "value": "false"}])

    containers = [container(name, record["images"][name])]
    if name == OPS:
        containers[0]["command"] = ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]
        containers[0]["readinessProbe"] = {"tcpSocket": {"port": 8000}, "periodSeconds": 3}
        sync = container("ops-sync", record["images"][OPS])
        sync["command"] = ["python", "manage.py", "sync_evaluations", "--watch"]
        containers.append(sync)
    else:
        containers[0]["command"] = ["/app/pipelines/.venv/bin/python", "-m", "pipelines.serve"]
    labels = {"app": name}
    template = dict(metadata=dict(labels=labels, annotations={"govbiz.io/source-sha": record["sourceSha"]}),
                    spec=dict(automountServiceAccountToken=False, containers=containers))
    return dict(apiVersion="apps/v1", kind="Deployment", metadata=dict(name=name, namespace=NS[name]),
                spec=dict(replicas=1, minReadySeconds=5, strategy={"type": "Recreate"},
                          selector=dict(matchLabels=labels), template=template))


def files(record, fault=False):
    result = {"release-record.json": g.encoded(record)}
    recovery = record.get("rollback", {})
    for name in record["selection"]["deploy"]:
        path = g.EKS_OVERLAYS + "/" + name + "/"
        result[path + "deployment.json"] = g.encoded(workload(name, record))
        phase, hook = ("prepare", "PreSync") if name == OPS else ("resume", "PostSync")
        command = ["python", "manage.py", "argo_release", phase, "--release",
                   recovery.get("admissionTag", record["tag"])]
        if recovery and name == OPS:
            command.append("--runner-only")
        if name == RUNNER and fault:
            command = ["python", "-c", "raise SystemExit(42)"]
        job = dict(apiVersion="batch/v1", kind="Job",
                   metadata=dict(name=f"{name}-release-{phase}", namespace=NS[name], annotations={
                       "argocd.argoproj.io/hook": hook,
                       "argocd.argoproj.io/hook-delete-policy": "BeforeHookCreation,HookSucceeded"}),
                   spec=dict(backoffLimit=0, activeDeadlineSeconds=240,
                             template=dict(spec=dict(restartPolicy="Never", automountServiceAccountToken=False,
                                 containers=[dict(name="hook", image=record["images"][OPS], imagePullPolicy="Never",
                                                  envFrom=[{"secretRef": {"name": "lab-runtime"}}],
                                                  command=command)]))))
        result[path + "hook.json"] = g.encoded(job)
    return result


def check_source(sha, **kwargs):
    require(sha == os.environ["GITHUB_SHA"] == git("rev-parse", "HEAD")
            == git("ls-remote", "origin", "refs/heads/main").split()[0], "Lab source changed")


def validate(record, *args):
    check_source(record["sourceSha"])
    require(record["repository"] == os.environ["GITHUB_REPOSITORY"] and
            record["images"] in (images(guard()), images(guard(), True)), "Unexpected lab record")


def baseline(name, revision):
    record = g.service_record(name, revision)
    require(record["images"] == images(guard()), "Missing known good image")
    return record


def restore(name, record, previous, tag, refs, recovery, *, existing=None):
    selected = {"deploy": [name], "baselines": {name: record["gitopsRevision"]}}
    restored = {**previous, "tag": tag, "images": refs, "selection": selected,
                "rollback": dict(recovery, failedSource=record["sourceSha"],
                                 failedRevision=record["gitopsRevision"],
                                 restoredFrom=record["selection"]["baselines"][name])}
    tree = files(restored)
    path = g.EKS_OVERLAYS + "/" + name + "/deployment.json"
    require(tree[path] == g.git_bytes(ROOT, "show", restored["rollback"]["restoredFrom"] + ":" + path),
            "Different baseline deployment")
    if existing:
        require(g.tracked_files(ROOT, existing) == tree, "Changed recovery tree")
    return dict(restored, gitopsRevision=existing or g.commit_tree(ROOT, tree))


def register(name, url):
    app = g.APPS[name]
    dest = dict(server="https://kubernetes.default.svc", namespace=NS[name])
    source = dict(repoURL=url, path=g.EKS_OVERLAYS + "/" + name, tagPrefix=app + "/",
                  targetRevision=">=1.0.0 <2.0.0")
    policy = dict(automated=dict(enabled=True, prune=False, selfHeal=False),
                  syncOptions=["FailOnSharedResource=true"],
                  retry=dict(limit=5, backoff=dict(duration="3s", factor=1, maxDuration="3s")))
    for kind, spec in [("AppProject", dict(sourceRepos=[url], destinations=[dest])),
                       ("Application", dict(project=app, destination=dest, source=source, syncPolicy=policy))]:
        kubectl("-n", "govbiz-gitops", "apply", "-f", "-", body=dict(apiVersion="argoproj.io/v1alpha1", kind=kind,
                metadata=dict(name=app, namespace="govbiz-gitops"), spec=spec))


def admission():
    command = "from apps.evaluations.admission import status; import json; print(json.dumps(status()))"
    value = kubectl("-n", NS[OPS], "exec", "deployment/ops-service", "-c", OPS, "--",
                    "python", "manage.py", "shell", "-c", command)
    return json.loads(value.splitlines()[-1])


def publish(record, names, before_push=None):
    name, = names
    if before_push:
        before_push(names)
    ref = "refs/tags/" + g.APPS[name] + "/" + record["tag"].split("/")[1]
    check_source(record["sourceSha"])
    for repo in ("origin", str(MIRROR)):
        git("push", repo, record["gitopsRevision"] + ":" + ref)
    register(name, os.environ["LAB_GIT"])
    kubectl("-n", "govbiz-gitops", "annotate", "application", g.APPS[name],
            "argocd.argoproj.io/refresh=hard", "--overwrite")
    print("PUBLISHED", name, ref, flush=True)


def first(sha, run, lab, evidence):
    git("push", str(MIRROR), "HEAD:refs/heads/main")
    for candidate in (False, True):
        tag = g.release_tag(run if candidate else run - 1, 1)
        record = dict(repository=os.environ["GITHUB_REPOSITORY"], tag=tag, sourceSha=sha,
                      images=images(lab, candidate), selection={"deploy": PAIR, "baselines": {}})
        if candidate:
            record["selection"]["baselines"] = dict.fromkeys(PAIR, base)
        record["gitopsRevision"] = g.commit_tree(ROOT, files(record, candidate))
        if not candidate:
            base = record["gitopsRevision"]
        for n in PAIR:
            publish(record, [n])
            if not candidate or n == OPS:
                wait(lambda: g.service_ready(n, record, SETTINGS))
            else:
                wait(lambda: g.failed_revision(n, record["gitopsRevision"], timed_out=False))
                failed = time.time()
        state = admission()
        require(state["accepting"] != candidate, "Unexpected admission state")
        if not candidate:
            initial = state["version"]
    timing = dict(run=run, failed=failed, initial=initial, blocked=state["version"],
                  failedRevision=record["gitopsRevision"], baseline=base)
    require(timing["blocked"] == initial + 1, "Unexpected pause count")

    def interrupt(restored, names, before_push=None):
        if names == [RUNNER]:
            require(not admission()["accepting"], "Premature resume")
            timing["ops"] = g.latest_services([OPS])[OPS][1]
            timing.update(container=os.uname().nodename, ready=time.time())
            pending = evidence.with_suffix(".tmp")
            pending.write_text(json.dumps(timing))
            pending.replace(evidence)
            # The host kills this disposable worker. Never self-exit as a substitute.
            time.sleep(180)
            raise RuntimeError("No host interruption")
        publish(restored, names, before_push)

    # Model complete loss of structured rollback logs even if GitHub streamed earlier steps.
    with (patch.object(g, "point_services", interrupt), open(os.devnull, "w") as sink,
          redirect_stdout(sink)):
        g.rollback_service(OPS, record, [], SETTINGS, evidence, "ARGO_SYNC_FAILED")
    raise RuntimeError("Missing interruption")


def resume(sha, run, evidence):
    start = time.time()
    timing = json.loads(evidence.read_text())
    require(timing["run"] == run and os.environ.get("GITHUB_TRIGGERING_ACTOR") == "github-actions[bot]",
            "Only the automatic retry proves recovery")
    killed = json.loads(evidence.with_suffix(".kill").read_text())
    require(killed["container"] == timing["container"] != os.uname().nodename
            and killed["run"] == run and timing["ready"] <= killed["interrupted"] <= start,
            "Missing host kill or reused worker")
    timing.update(killed, recoveryContainer=os.uname().nodename)
    require(not admission()["accepting"], "Admission changed before restart")
    try:
        g.resume_joint_rollback(sha, evidence, {})
    except ValueError as error:
        if str(error) != "Joint rollback verified; deployment remains failed":
            raise
    report = json.loads(evidence.with_name("rollback-evaluation.json").read_text())
    state = admission()
    require(report["state"] == "verified" and report["restored"] == PAIR
            and report["recoveryRevisions"][OPS] == timing["ops"] and state["accepting"]
            and state["version"] == timing["blocked"] + 1, "Joint recovery incomplete")
    end = time.time()
    result = dict(timing, resumed=start, verified=end, attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]),
                  recovery=report["recoveryRevisions"], admissionVersion=state["version"],
                  failureToVerified=round(end - timing["failed"], 3),
                  interruptToVerified=round(end - timing["interrupted"], 3),
                  interruptToResume=round(start - timing["interrupted"], 3))
    evidence.with_name("proof.json").write_text(json.dumps(result, indent=2))
    print("RECOVERY_VERIFIED", json.dumps(result))


def main():
    repo, _ = private_lab()
    lab = guard()
    require(repo.endswith(lab.removeprefix("joint-proof-")) and MIRROR.is_dir(), "Wrong lab")
    url = os.environ["LAB_GIT"]
    # Argo reads the isolated mirror. Checkpoint writes go only to the private origin.
    origin = git("remote", "get-url", "origin")
    git("config", "--local", f"url.{origin}.pushInsteadOf", url)
    sha, run = os.environ["GITHUB_SHA"], int(os.environ["GITHUB_RUN_ID"])
    evidence = MIRROR.parent / f"timing-{run}.json"
    with (patch.multiple(g, ROOT=ROOT, Fork=lambda _: SimpleNamespace(url=url), point_services=publish,
                         recovery_baseline=baseline, recovery_record=restore,
                         release_settings=lambda *args: SETTINGS, confirm_ci=lambda s, _: check_source(s)),
          patch.multiple(g.release, check=check_source, validate_receipt=validate)):
        check_source(sha)
        if os.environ["GITHUB_RUN_ATTEMPT"] == "1":
            first(sha, run, lab, evidence)
        else:
            resume(sha, run, evidence)


if __name__ == "__main__":
    main()
