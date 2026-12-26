package ai.govbiz.core.rollout.web

import io.opentelemetry.exporter.prometheus.PrometheusMetricReader
import io.opentelemetry.sdk.metrics.SdkMeterProvider
import io.prometheus.metrics.expositionformats.PrometheusTextFormatWriter
import jakarta.servlet.FilterChain
import jakarta.servlet.http.HttpServletRequest
import jakarta.servlet.http.HttpServletResponse
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.core.Ordered
import org.springframework.core.annotation.Order
import org.springframework.stereotype.Component
import org.springframework.web.filter.OncePerRequestFilter

/** EKS 내부 수집용 누적 건수와 소요 시간만 제공한다. 경로, 계정 및 요청 본문은 기록하지 않는다. */
@Component
@ConditionalOnProperty(name = ["govbiz.canary.metrics"], havingValue = "true")
@Order(Ordered.HIGHEST_PRECEDENCE + 10)
class CanaryMetricsFilter : OncePerRequestFilter() {
    private val reader = PrometheusMetricReader.builder()
        .setOtelScopeLabelsEnabled(false)
        .setTargetInfoMetricEnabled(false)
        .build()
    private val provider = SdkMeterProvider.builder().registerMetricReader(reader).build()
    private val meter = provider.get("govbiz.canary")
    private val writer = PrometheusTextFormatWriter.create()

    // 첫 요청 전에도 increase()의 기준값이 필요하다. Exporter가 _total을 붙인다.
    private val requests = meter.counterBuilder("govbiz_core_requests")
        .setDescription("Core API requests excluding health checks and OPTIONS.")
        .build().apply { add(0) }
    private val failures = meter.counterBuilder("govbiz_core_errors")
        .setDescription("Core API requests that returned 5xx or failed before completion.")
        .build().apply { add(0) }
    private val slow = meter.counterBuilder("govbiz_core_slow")
        .setDescription("Core API requests taking more than two seconds.")
        .build().apply { add(0) }
    private val duration = meter.counterBuilder("govbiz_core_duration_seconds")
        .setDescription("Cumulative Core API processing time in seconds.")
        .ofDoubles().build().apply { add(0.0) }

    override fun destroy() {
        provider.close()
    }

    override fun doFilterInternal(request: HttpServletRequest, response: HttpServletResponse, chain: FilterChain) {
        val path = request.requestURI.removePrefix(request.contextPath)
        if (path == "/internal/core-metrics" && request.method == "GET") {
            response.contentType = "text/plain; version=0.0.4"
            writer.write(response.outputStream, reader.collect())
            return
        }
        if (!path.startsWith("/api/") || path.startsWith("/api/v1/health") || request.method == "OPTIONS") {
            chain.doFilter(request, response)
            return
        }
        val start = System.nanoTime()
        var completed = false
        try {
            chain.doFilter(request, response)
            completed = true
        } finally {
            record(completed && response.status < 500, System.nanoTime() - start)
        }
    }

    internal fun record(success: Boolean, elapsedNanos: Long) {
        if (!success) failures.add(1)
        if (elapsedNanos > 2_000_000_000L) slow.add(1)
        duration.add(elapsedNanos / 1e9)
        requests.add(1)
    }
}
