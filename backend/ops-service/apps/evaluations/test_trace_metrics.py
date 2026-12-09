from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from .trace_client import LangfuseUnavailable
from .trace_metrics import read_metrics
from .trace_views import api_trace_metrics

NOW = datetime(2026, 10, 14, 2, tzinfo=UTC)


def row(name, identifier, *, level="DEFAULT", latency=1.0, ended=True, environment=None):
    return {
        "id": identifier,
        "traceId": "a" * 32,
        "name": name,
        "type": "SPAN",
        "startTime": "2026-10-14T01:00:00Z",
        "endTime": "2026-10-14T01:00:01Z" if ended else None,
        "isRootObservation": True,
        "level": level,
        "latency": latency,
        "environment": environment,
    }


class TraceMetricsTests(SimpleTestCase):
    @patch("apps.evaluations.trace_metrics.read_page")
    def test_counts_completed_errors_warnings_pending_and_missing_latency(self, read_page):
        read_page.side_effect = [
            (
                [
                    row("search.total", "1", latency=1),
                    row("search.total", "2", level="ERROR", latency=9),
                    row("search.total", "3", level="WARNING", latency=None),
                    row("search.total", "4", ended=False, level="ERROR"),
                ],
                None,
            ),
            ([], None),
            ([], None),
            ([], None),
        ]
        results = read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW)
        self.assertEqual(
            results[0],
            {
                "name": "search.total",
                "observed": 4,
                "completed": 3,
                "in_progress": 1,
                "errors": 1,
                "warnings": 1,
                "latency_samples": 2,
                "missing_latency": 1,
                "p50_seconds": 1,
                "p95_seconds": 9,
            },
        )
        self.assertIsNone(results[1]["p95_seconds"])

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_daily_errors_use_utc_start_day_and_same_completed_environment_scope(self, read_page):
        late_on_12th_utc = {
            **row("search.total", "1", level="ERROR", environment="development"),
            "startTime": "2026-10-13T08:30:00+09:00",
            "endTime": "2026-10-13T08:30:01+09:00",
        }
        early_on_14th_utc = row("search.total", "2", level="ERROR", environment="development")
        running = row("search.total", "3", level="ERROR", ended=False, environment="development")
        other_environment = row("search.total", "4", level="ERROR", environment="production")
        warning = row("search.total", "5", level="WARNING", environment="development")
        read_page.side_effect = [
            ([late_on_12th_utc, early_on_14th_utc, running, other_environment, warning], None),
            ([], None),
            ([], None),
            ([], None),
        ]

        results = read_metrics(
            from_time=datetime(2026, 10, 12, 12, tzinfo=UTC),
            to_time=NOW,
            environment="development",
            include_daily=True,
        )

        self.assertEqual(results[0]["errors"], 2)
        self.assertEqual(
            results[0]["daily_errors"],
            [
                {"date": "2026-10-12", "errors": 1},
                {"date": "2026-10-13", "errors": 0},
                {"date": "2026-10-14", "errors": 1},
            ],
        )
        self.assertEqual(sum(day["errors"] for day in results[0]["daily_errors"]), 2)
        self.assertEqual(results[1]["daily_errors"][1], {"date": "2026-10-13", "errors": 0})
        self.assertEqual(read_page.call_count, 4)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_daily_errors_exclude_midnight_end_date(self, read_page):
        read_page.return_value = ([], None)
        results = read_metrics(
            from_time=datetime(2026, 10, 12, tzinfo=UTC),
            to_time=datetime(2026, 10, 14, tzinfo=UTC),
            include_daily=True,
        )
        self.assertEqual(
            results[0]["daily_errors"],
            [{"date": "2026-10-12", "errors": 0}, {"date": "2026-10-13", "errors": 0}],
        )

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_page_limit_and_duplicate_never_return_partial_results(self, read_page):
        read_page.side_effect = [([], "cursor1"), ([], "cursor2"), ([], "cursor3")]
        with self.assertRaises(LangfuseUnavailable):
            read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW)
        read_page.side_effect = [
            ([row("search.total", "1")], "cursor1"),
            ([row("search.total", "1")], None),
        ]
        with self.assertRaises(LangfuseUnavailable):
            read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_rejects_non_root_or_wrong_name(self, read_page):
        read_page.return_value = ([row("assistant.total", "1")], None)
        with self.assertRaises(LangfuseUnavailable):
            read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_rejects_unknown_level_or_end_before_start(self, read_page):
        invalid_level = row("search.total", "1", level="UNKNOWN")
        invalid_time = {**row("search.total", "2"), "endTime": "2026-10-14T00:59:59Z"}
        for invalid in (invalid_level, invalid_time):
            with self.subTest(observation=invalid):
                read_page.return_value = ([invalid], None)
                with self.assertRaises(LangfuseUnavailable):
                    read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_environment_filters_without_guessing_missing_values(self, read_page):
        rows = [
            row("search.total", "1", environment="production"),
            row("search.total", "2", environment="development"),
            row("search.total", "3", environment=None),
            row("search.total", "4", environment="staging"),
        ]
        for env, expected in (
            ("all", 4),
            ("production", 1),
            ("development", 1),
            ("unknown", 1),
            ("other", 1),
        ):
            with self.subTest(environment=env):
                read_page.side_effect = [(rows, None), ([], None), ([], None), ([], None)]
                result = read_metrics(
                    from_time=NOW - timedelta(days=1), to_time=NOW, environment=env
                )
                self.assertEqual(result[0]["observed"], expected)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_combination_review_root_is_counted(self, read_page):
        read_page.side_effect = [
            ([], None),
            ([], None),
            ([], None),
            ([row("combination.total", "combination1", level="ERROR", latency=2)], None),
        ]
        result = read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW)
        self.assertEqual(result[3]["name"], "combination.total")
        self.assertEqual(result[3]["observed"], 1)
        self.assertEqual(result[3]["errors"], 1)
        self.assertEqual(result[3]["p95_seconds"], 2)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_combination_review_invalid_or_incomplete_page_fails_entire_summary(self, read_page):
        invalid = row("combination.total", "combination1", level="UNKNOWN")
        for pages in (
            [([invalid], None)],
            [([], "cursor1"), ([], "cursor2"), ([], "cursor3")],
        ):
            with self.subTest(pages=pages):
                read_page.side_effect = [([], None)] * 3 + pages
                with self.assertRaises(LangfuseUnavailable):
                    read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_excluded_environment_does_not_hide_incomplete_or_duplicate_pages(self, read_page):
        dev = row("search.total", "1", environment="development")
        read_page.side_effect = [([dev], "cursor1"), ([dev], None)]
        with self.assertRaises(LangfuseUnavailable):
            read_metrics(from_time=NOW - timedelta(days=1), to_time=NOW, environment="production")

    def test_environment_query_rejects_unsupported_values(self):
        request = APIRequestFactory().get("/api/v1/ops/trace-metrics?environment=invalid")
        force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
        self.assertEqual(api_trace_metrics(request).status_code, 400)

    def test_daily_option_requires_authentication_and_valid_boolean(self):
        factory = APIRequestFactory()
        self.assertIn(
            api_trace_metrics(
                factory.get("/api/v1/ops/trace-metrics?include_daily=true")
            ).status_code,
            (401, 403),
        )
        request = factory.get("/api/v1/ops/trace-metrics?include_daily=invalid")
        force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
        self.assertEqual(api_trace_metrics(request).status_code, 400)

    @patch("apps.evaluations.trace_views.read_metrics", return_value=[])
    def test_daily_option_is_forwarded_without_changing_default(self, read):
        factory = APIRequestFactory()
        for option, expected in (
            ("", False),
            ("?include_daily=false", False),
            ("?include_daily=true", True),
        ):
            request = factory.get(f"/api/v1/ops/trace-metrics{option}")
            force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
            self.assertEqual(api_trace_metrics(request).status_code, 200)
            if expected:
                self.assertIs(read.call_args.kwargs["include_daily"], True)
            else:
                self.assertNotIn("include_daily", read.call_args.kwargs)

    @patch("apps.evaluations.trace_metrics.read_page")
    def test_daily_api_returns_complete_scoped_counts(self, read_page):
        read_page.side_effect = [
            ([row("search.total", "1", level="ERROR", environment="development")], None),
            ([], None),
            ([], None),
            ([], None),
        ]
        request = APIRequestFactory().get(
            "/api/v1/ops/trace-metrics",
            {
                "from_time": "2026-10-13T00:00:00Z",
                "to_time": "2026-10-15T00:00:00Z",
                "environment": "development",
                "include_daily": "true",
            },
        )
        force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
        response = api_trace_metrics(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["environment"], "development")
        self.assertEqual(len(response.data["results"]), 4)
        self.assertEqual(
            response.data["results"][0]["daily_errors"],
            [{"date": "2026-10-13", "errors": 0}, {"date": "2026-10-14", "errors": 1}],
        )
        self.assertEqual(response.data["results"][0]["errors"], 1)
        self.assertEqual(read_page.call_count, 4)

    @patch("apps.evaluations.trace_views.read_metrics", return_value=[])
    def test_environment_query_is_forwarded_and_echoed(self, read):
        request = APIRequestFactory().get("/api/v1/ops/trace-metrics?environment=production")
        force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
        response = api_trace_metrics(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["environment"], "production")
        self.assertEqual(read.call_args.kwargs["environment"], "production")

    @patch("apps.evaluations.trace_views.read_metrics", side_effect=LangfuseUnavailable)
    def test_upstream_failure_is_503_without_partial_values(self, _read):
        request = APIRequestFactory().get("/api/v1/ops/trace-metrics")
        force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
        response = api_trace_metrics(request)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("results", response.data)
