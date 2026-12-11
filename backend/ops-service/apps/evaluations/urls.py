from django.urls import path

from . import (
    artifact_views,
    budget_admin_views,
    budget_views,
    dashboard,
    dashboard_reviews,
    dataset_views,
    production_views,
    prompt_views,
    runtime_views,
    schedule_views,
    trace_views,
    views,
)

urlpatterns = [
    path("api/v1/ops/prompts", prompt_views.api_prompts),
    path("api/v1/ops/prompts/default", prompt_views.api_default_prompt),
    path("api/v1/ops/prompt-profile", runtime_views.prompt_profile),
    path("api/v1/ops/datasets", dataset_views.api_datasets),
    path("api/v1/ops/datasets/regression-candidates", dataset_views.api_regression_candidates),
    path(
        "api/v1/ops/datasets/regression-candidates/<uuid:candidate_id>/import",
        dataset_views.api_regression_candidate_import,
    ),
    path("api/v1/ops/datasets/<uuid:dataset_id>", dataset_views.api_dataset),
    path("api/v1/ops/datasets/<uuid:dataset_id>/publish", dataset_views.api_dataset_publish),
    path("api/v1/ops/datasets/<uuid:dataset_id>/archive", dataset_views.api_dataset_archive),
    path("api/v1/ops/traces", trace_views.api_traces),
    path("api/v1/ops/trace-metrics", trace_views.api_trace_metrics),
    path("api/v1/ops/model-trace-metrics", trace_views.api_model_trace_metrics),
    path("api/v1/ops/traces/<str:trace_id>", trace_views.api_trace_detail),
    path("internal/llmops/production-samples", production_views.api_ingest),
    path("api/v1/ops/production-quality", production_views.api_samples),
    path("api/v1/ops/production-quality/<uuid:sample_id>", production_views.api_sample_detail),
    path(
        "api/v1/ops/production-quality/<uuid:sample_id>/review",
        production_views.api_sample_review,
    ),
    path(
        "api/v1/ops/production-quality/<uuid:sample_id>/regression-candidate",
        production_views.api_regression_candidate,
    ),
    path("api/v1/ops/dashboard", dashboard.api_dashboard),
    path(
        "api/v1/ops/dashboard/runs/<uuid:run_id>/review-status", dashboard_reviews.api_review_status
    ),
    path("api/v1/ops/schedules", schedule_views.api_schedules),
    path("api/v1/ops/schedules/settings", schedule_views.api_schedule_settings),
    path("api/v1/ops/schedules/<uuid:schedule_id>/pause", schedule_views.api_pause_schedule),
    path("api/v1/ops/budget", budget_admin_views.api_summary),
    path("api/v1/ops/budget/limits", budget_admin_views.api_change_limits),
    path("api/v1/ops/budget/daily-limits", budget_admin_views.api_change_daily_limits),
    path("api/v1/ops/budget/reservations", budget_admin_views.api_reservations),
    path("api/v1/ops/budget/unaccounted-runs", budget_admin_views.api_unaccounted_runs),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/legacy-usage-preview",
        budget_admin_views.api_legacy_usage_preview,
    ),
    path("api/v1/ops/evaluations/<uuid:run_id>/budget", budget_admin_views.api_run_budget),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/legacy-usage",
        budget_admin_views.api_apply_legacy_usage,
    ),
    path("api/v1/ops/runtime", runtime_views.runtime_status),
    path("api/v1/ops/evaluations/live-readiness", runtime_views.live_readiness),
    path("api/v1/ops/evaluations/<uuid:run_id>/judge-resume", views.api_judge_resume),
    path("api/v1/ops/evaluations/<uuid:run_id>/cancel", views.api_cancel, name="evaluation-cancel"),
    path("api/v1/ops/evaluations/<uuid:run_id>/logs", views.api_run_logs),
    path("internal/llmops/evaluations/<uuid:run_id>/budget/<str:action>", budget_views.api_budget),
    path("internal/llmops/evaluations/<uuid:run_id>/artifact-writer/claim", artifact_views.claim),
    path("internal/llmops/evaluations/<uuid:run_id>/comparison", artifact_views.put_comparison),
    path(
        "internal/llmops/evaluations/<uuid:run_id>/artifact-writer/finish",
        artifact_views.finish_journal,
    ),
    path(
        "internal/llmops/evaluations/<uuid:run_id>/artifacts/<path:name>",
        artifact_views.put_artifact,
    ),
    path(
        "internal/llmops/evaluations/<uuid:run_id>/artifact-inputs/<uuid:target_run_id>/<path:name>",
        artifact_views.get_artifact,
    ),
    path("api/v1/ops/evaluations/<uuid:run_id>/fixture-review", views.api_fixture_review),
    path("api/v1/ops/evaluations/<uuid:run_id>/quality", views.api_quality),
    path("", views.web_redirect),
    path("ops/login", views.web_redirect),
    path("ops/evaluations", views.web_redirect),
    path("ops/evaluations/<uuid:run_id>", views.web_redirect),
    path("api/v1/ops/session", views.api_session),
    path("api/v1/ops/evaluation-catalog", views.api_evaluation_catalog),
    path("api/v1/ops/evaluations", views.api_runs, name="api-evaluations"),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>", views.api_run_detail, name="api-evaluation-detail"
    ),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/recover",
        views.api_recover,
        name="evaluation-recover",
    ),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/reassess",
        views.api_reassess,
        name="evaluation-reassess",
    ),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/review",
        views.api_review,
        name="evaluation-review",
    ),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/case-review",
        views.api_case_review,
        name="evaluation-case-review",
    ),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/baseline",
        views.api_baseline,
        name="evaluation-baseline",
    ),
    path(
        "api/v1/ops/evaluations/<uuid:run_id>/report",
        views.evaluation_report,
        name="evaluation-report",
    ),
]
