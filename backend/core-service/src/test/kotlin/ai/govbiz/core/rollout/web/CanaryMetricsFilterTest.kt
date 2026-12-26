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
    private val names = setOf(
        "govbiz_core_requests_total", "govbiz_core_errors_total",
        "govbiz_core_slow_total", "govbiz_core_duration_seconds_total",
    )

    private fun scrape(filter: CanaryMetricsFilter): Map<String, Double> {
        val response = MockHttpServletResponse()
        filter.doFilter(MockHttpServletRequest("GET", "/internal/core-metrics"), response) { _, _ ->
            error("Unexpected forwarding")
        }
        assertTrue(response.contentType.orEmpty().startsWith("text/plain; version=0.0.4"))
        val lines = response.contentAsString.lines()
        val samples = lines.filter { it.isNotBlank() && !it.startsWith("#") }
        assertEquals(4, samples.size)
        val values = samples.associate { it.substringBefore(" ") to it.substringAfter(" ").toDouble() }
        assertEquals(names, values.keys)
        names.forEach { name -> assertTrue(lines.any { it.trim().startsWith("# HELP $name ") }) }
        assertEquals(names.map { "# TYPE $it counter" }.toSet(), lines.filter { it.startsWith("# TYPE ") }.toSet())
        return values
    }

    @Test
    fun exposesZeroCountersBeforeTrafficAndKeepsRegistriesIsolated() {
        val first = CanaryMetricsFilter()
        val zero = names.associateWith { 0.0 }
        assertEquals(zero, scrape(first))
        first.record(false, 250_000_000L)
        val after = scrape(first)
        assertEquals(0.25, after.getValue("govbiz_core_duration_seconds_total"))
        assertEquals(after, scrape(first))
        assertEquals(zero, scrape(CanaryMetricsFilter()))
    }

    @Test
    fun countsOnlyApiCallsAndKeepsExceptions() {
        val filter = CanaryMetricsFilter()
        fun call(path: String, chain: FilterChain) {
            val response = MockHttpServletResponse()
            filter.doFilter(MockHttpServletRequest("GET", path), response, chain)
        }
        call("/api/v1/health") { _, _ -> }
        filter.doFilter(MockHttpServletRequest("OPTIONS", "/api/v1/test"), MockHttpServletResponse()) { _, _ -> }
        call("/api/v1/test") { _, response -> (response as HttpServletResponse).status = 503 }
        call("/api/v1/test") { _, response -> (response as HttpServletResponse).status = 404 }
        assertThrows(IllegalStateException::class.java) { call("/api/v1/test") { _, _ -> error("failed") } }
        filter.record(true, 2_000_000_000L)
        filter.record(true, 2_000_000_001L)
        val metrics = scrape(filter)
        assertEquals(5.0, metrics.getValue("govbiz_core_requests_total"))
        assertEquals(2.0, metrics.getValue("govbiz_core_errors_total"))
        assertEquals(1.0, metrics.getValue("govbiz_core_slow_total"))
        assertTrue(metrics.getValue("govbiz_core_duration_seconds_total") >= 4.0)
    }
}
