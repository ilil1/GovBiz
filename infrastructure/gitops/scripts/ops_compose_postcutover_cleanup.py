"""Prepare and execute verified HTML cleanup while source writers are stopped."""

import ops_compose_cleanup_runner as cleanup
import ops_compose_maintenance_quiesce as quiet
import ops_compose_maintenance_recovery as recovery


def run_frozen(
    *,
    output,
    key,
    image,
    project,
    identities,
    results_volume,
    prefect_volume,
    source,
    query,
    archive,
    key_file,
    host_free_bytes,
    cutover_proof,
    window_minutes,
):
    """Verify cutover, then preview and remove only backup-certified reports."""
    recovery.require_journal_lock(str(output) + ".recovery")
    current = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    quiet._check_volume_fingerprints(source, current)
    if any(current[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
        raise ValueError("All writers must remain stopped during HTML cleanup")
    try:
        from ops_compose_release_runtime import _record_stopped_locked
    except ImportError:
        raise ValueError("Stopped-runtime recording is unavailable") from None
    _record_stopped_locked(
        archive, key, identities=identities, source=current, stop_output=output
    )
    options = {
        "output": output,
        "key": key,
        "image": image,
        "project": project,
        "identities": identities,
        "results_volume": results_volume,
        "prefect_volume": prefect_volume,
        "source": current,
        "query": query,
        "archive": archive,
        "key_file": key_file,
        "host_free_bytes": host_free_bytes,
        "window_minutes": window_minutes,
    }
    cleanup._require_cutover(
        cutover_proof,
        stop_output=output,
        **{
            name: options[name]
            for name in (
                "image",
                "project",
                "identities",
                "results_volume",
                "prefect_volume",
                "source",
                "query",
                "archive",
                "key_file",
            )
        },
    )
    plan = cleanup.preview_in_helper(**options)
    result = cleanup.cleanup_in_helper(
        reviewed_plan=plan, cutover_proof=cutover_proof, **options
    )
    return {
        "status": "VERIFIED",
        "eligible": len(plan["eligible"]),
        "deleted": result["deleted"],
    }
