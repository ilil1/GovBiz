package ai.govbiz.core.airequestmetrics.controller

import ai.govbiz.core.airequestmetrics.service.AiJobMetricsService
import ai.govbiz.core.airequestmetrics.service.AiRequestMetricService
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
import ai.govbiz.core.aisecurity.service.dto.PrivacyResult
import ai.govbiz.core.aisecurity.service.dto.SecurityMonitoringResult
import ai.govbiz.core.aisecurity.service.dto.SecurityTotals
import ai.govbiz.core.aiusage.domain.AiUsageTotals
import ai.govbiz.core.aiusage.service.AiUsageService
import ai.govbiz.core.aiusage.service.dto.DailyUsageResult
import java.math.BigDecimal
import java.time.LocalDate
import java.time.ZoneOffset
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import org.mockito.Mockito

class DailyMetricsControllerTest {
    @Test
    fun rejectsMissingOrWrongCredentialsAndUnfinishedDayBeforeReading() {
        val usage = Mockito.mock(AiUsageService::class.java)
        val token = "x".repeat(32)
        fun controller(secret: String) = DailyMetricsController(
            Mockito.mock(AiRequestMetricService::class.java), Mockito.mock(AiJobMetricsService::class.java),
            usage, Mockito.mock(SecurityMonitoringService::class.java), secret,
        )
        val today = LocalDate.now(ZoneOffset.UTC)
        assertEquals(401, controller("").daily("Bearer ", today.minusDays(1)).statusCode.value())
        assertEquals(401, controller(token).daily(null, today.minusDays(1)).statusCode.value())
        assertEquals(401, controller(token).daily("Bearer other", today.minusDays(1)).statusCode.value())
        assertEquals(400, controller(token).daily("Bearer $token", today).statusCode.value())
        Mockito.verifyNoInteractions(usage)
    }

    @Test
    fun returnsOnlyTheRequestedDaysAggregates() {
        val usage = Mockito.mock(AiUsageService::class.java)
        val security = Mockito.mock(SecurityMonitoringService::class.java)
        val day = LocalDate.of(2026, 12, 18)
        val token = "x".repeat(32)
        val controller = DailyMetricsController(
            Mockito.mock(AiRequestMetricService::class.java), Mockito.mock(AiJobMetricsService::class.java),
            usage, security, token,
        )
        Mockito.`when`(usage.dailyUsage(day)).thenReturn(
            DailyUsageResult(AiUsageTotals.EMPTY, BigDecimal("1.23"), emptyList(), emptyList(), emptyList()),
        )
        Mockito.`when`(security.overview(1, day, 1, null, null, null, null)).thenReturn(
            SecurityMonitoringResult(
                mapOf(day to SecurityTotals(50, 5)), emptyMap(), emptyMap(), emptyMap(), emptyMap(),
                0, null, emptyList(), 0, 1, 20, 50, 5, 5, 0, emptyMap(),
                PrivacyResult(0, 0, 0, 0, 0, 0, 0, 0), emptyMap(),
            ),
        )
        val response = controller.daily("Bearer $token", day)
        assertEquals(200, response.statusCode.value())
        val body = requireNotNull(response.body)
        assertEquals(day, body.requests.from)
        assertEquals(day, body.jobs.to)
        assertEquals("1.230000", body.costs.actualUsd)
        assertEquals(50L, body.security.daily.single().checks)
        assertEquals(5L, body.security.protection.jointChecks)
    }
}
