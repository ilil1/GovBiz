"""Pause evaluation admission across an Argo release, then resume only our pause."""

import re
from uuid import NAMESPACE_URL, uuid5

from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection, transaction

from apps.evaluations.admission import change_admission, lock_admission
from apps.evaluations.models import EvaluationAdmissionChange, EvaluationRun
from apps.health.schema import schema_is_ready

ACTOR = "local-argo-release"
ACTIVE = (
    EvaluationRun.Status.REQUESTED,
    EvaluationRun.Status.QUEUED,
    EvaluationRun.Status.RUNNING,
    EvaluationRun.Status.CANCELLING,
)


def identity(release):
    if not re.fullmatch(r"govbiz-(?:local|eks)/v1\.[1-9][0-9]*\.[1-9][0-9]*", release):
        raise CommandError("A verified local or EKS release tag is required.")
    return uuid5(NAMESPACE_URL, release + "/pause"), uuid5(NAMESPACE_URL, release + "/resume")


def own_pause(state, pause):
    if (
        state.accepting
        or state.version != pause.version
        or pause.actor not in {ACTOR, "eks-argo-release"}
    ):
        raise CommandError(
            "Admission changed after this release paused it; inspect before retrying."
        )


def prepare(release, *, runner_only=False):
    pause_id, resume_id = identity(release)
    with transaction.atomic():
        state = lock_admission()
        if EvaluationAdmissionChange.objects.filter(pk=resume_id).exists():
            raise CommandError("This release already resumed admission; publish a new release.")
        pause = EvaluationAdmissionChange.objects.filter(pk=pause_id).first()
        if pause is None:
            latest = EvaluationAdmissionChange.objects.filter(version=state.version).first()
            if (
                not state.accepting
                and latest
                and latest.actor in {ACTOR, "eks-argo-release"}
                and latest.pk == identity(latest.reason)[0]
            ):
                raise CommandError(
                    "Another Argo release is paused; recover it before a new release."
                )
            change_admission(
                accepting=False,
                expected_version=state.version,
                request_id=pause_id,
                actor=ACTOR if release.startswith("govbiz-local/") else "eks-argo-release",
                reason=release,
            )
        else:
            own_pause(state, pause)
    # Commit the pause before probing runs. New requests use the same admission lock.
    # Existing runs may finish; retries may proceed once every active run has drained.
    if EvaluationRun.objects.filter(status__in=ACTIVE).exists():
        raise CommandError(
            "Active evaluations remain; admission stays paused. Retry after they finish."
        )
    if runner_only:
        if not schema_is_ready():
            raise CommandError("Ops schema is not ready for the runner.")
    else:
        call_command("bootstrap_ops", "--migrate")
    with transaction.atomic():
        state = lock_admission()
        own_pause(state, EvaluationAdmissionChange.objects.get(pk=pause_id))


def resume(release):
    pause_id, resume_id = identity(release)
    with transaction.atomic():
        state = lock_admission()
        if EvaluationAdmissionChange.objects.filter(pk=resume_id).exists():
            # An old PostSync replay must never reopen a newer operator pause.
            return
        pause = EvaluationAdmissionChange.objects.filter(pk=pause_id).first()
        if pause is None:
            raise CommandError("No admission pause belongs to this release.")
        own_pause(state, pause)
        # A maintenance pause that predated deployment remains closed.
        change_admission(
            accepting=pause.previous_accepting,
            expected_version=pause.version,
            request_id=resume_id,
            actor=ACTOR if release.startswith("govbiz-local/") else "eks-argo-release",
            reason=release,
        )


class Command(BaseCommand):
    help = "Pause and drain evaluations, check or migrate Ops, then restore admission."

    def add_arguments(self, parser):
        parser.add_argument("phase", choices=("prepare", "resume"))
        parser.add_argument("--release", required=True)
        parser.add_argument(
            "--runner-only",
            action="store_true",
            help="Check the EKS runner schema without initializing Ops.",
        )

    def handle(self, *args, **options):
        tag = options["release"]
        pause_id, _ = identity(tag)
        runner_only = options.get("runner_only", False)
        eks_prepare = options["phase"] == "prepare" and tag.startswith("govbiz-eks/")
        if runner_only and not eks_prepare:
            raise CommandError("--runner-only requires an EKS prepare hook.")
        if eks_prepare and not connection.introspection.table_names(include_views=True):
            if runner_only:
                raise CommandError("Runner deployment requires an initialized Ops database.")
            # On first install there is no admission table to lock yet.
            call_command(
                "migrate_deployment",
                pause_request_id=str(pause_id),
                pause_actor="eks-argo-release",
                pause_reason=tag,
            )
            call_command("bootstrap_ops")
            return
        if options["phase"] == "resume":
            # Read-only checks of new artifacts and Prefect registration. No model calls.
            call_command("check_evaluation_runtime")
            resume(tag)
        else:
            prepare(tag, runner_only=runner_only)
        self.stdout.write("Argo release admission phase completed.")
