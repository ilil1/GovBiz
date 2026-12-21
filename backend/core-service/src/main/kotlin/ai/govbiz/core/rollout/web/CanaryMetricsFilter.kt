package ai.govbiz.core.rollout.web

import jakarta.servlet.FilterChain
import jakarta.servlet.http.HttpServletRequest
import jakarta.servlet.http.HttpServletResponse
import java.util.concurrent.atomic.LongAdder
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
    private val requests = LongAdder()
    private val failures = LongAdder()
    private val slow = LongAdder()
    private val durationNanos = LongAdder()

    override fun doFilterInternal(request: HttpServletRequest, response: HttpServletResponse, chain: FilterChain) {
        val path = request.requestURI.removePrefix(request.contextPath)
        if (path == "/internal/core-metrics" && request.method == "GET") {
            response.contentType = "text/plain; version=0.0.4"
            response.writer.apply {
                println("govbiz_core_requests_total ${requests.sum()}")
                println("govbiz_core_errors_total ${failures.sum()}")
                println("govbiz_core_slow_total ${slow.sum()}")
                println("govbiz_core_duration_seconds_total ${durationNanos.sum() / 1e9}")
            }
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
        if (!success) failures.increment()
        if (elapsedNanos > 2_000_000_000L) slow.increment()
        durationNanos.add(elapsedNanos)
        requests.increment()
    }
}
