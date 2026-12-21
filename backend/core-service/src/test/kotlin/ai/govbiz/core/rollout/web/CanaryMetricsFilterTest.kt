package ai.govbiz.core.rollout.web

import jakarta.servlet.FilterChain
import jakarta.servlet.http.HttpServletResponse
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.springframework.mock.web.MockHttpServletRequest
import org.springframework.mock.web.MockHttpServletResponse

class CanaryMetricsFilterTest {
    @Test
    fun countsOnlyApiCallsAndKeepsExceptions() {
        val filter = CanaryMetricsFilter()
        fun call(path: String, chain: FilterChain): String {
            val response = MockHttpServletResponse()
            filter.doFilter(MockHttpServletRequest("GET", path), response, chain)
            return response.contentAsString
        }
        call("/api/v1/health") { _, _ -> }
        call("/api/v1/test") { _, response -> (response as HttpServletResponse).status = 503 }
        call("/api/v1/test") { _, response -> (response as HttpServletResponse).status = 404 }
        assertThrows(IllegalStateException::class.java) { call("/api/v1/test") { _, _ -> error("failed") } }
        filter.record(true, 2_000_000_000L)
        filter.record(true, 2_000_000_001L)
        val metrics = call("/internal/core-metrics") { _, _ -> error("Unexpected forwarding") }
        assertEquals(listOf("govbiz_core_requests_total 5", "govbiz_core_errors_total 2", "govbiz_core_slow_total 1"),
            metrics.trim().lines().take(3))
        assertTrue(metrics.trim().lines().last().removePrefix("govbiz_core_duration_seconds_total ").toDouble() >= 4.0)
    }
}
