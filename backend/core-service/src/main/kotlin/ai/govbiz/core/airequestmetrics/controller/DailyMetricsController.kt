package ai.govbiz.core.airequestmetrics.controller

import ai.govbiz.core.airequestmetrics.controller.dto.*
import ai.govbiz.core.airequestmetrics.service.AiJobMetricsService
import ai.govbiz.core.airequestmetrics.service.AiRequestMetricService
import ai.govbiz.core.aisecurity.controller.dto.SecurityMonitoringResponse
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
import ai.govbiz.core.aiusage.controller.dto.AdminAiTraceCoverageResponse
import ai.govbiz.core.aiusage.controller.dto.AdminAiUsageGroupResponse
import ai.govbiz.core.aiusage.controller.dto.AdminAiUsageTotalsResponse
import ai.govbiz.core.aiusage.service.AiUsageService
import java.math.RoundingMode
import java.security.MessageDigest
import java.time.LocalDate
import java.time.ZoneOffset
import org.springframework.beans.factory.annotation.Value
import org.springframework.http.CacheControl
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.RequestHeader
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController

@RestController
class DailyMetricsController(
    private val requests: AiRequestMetricService,
    private val jobs: AiJobMetricsService,
    private val usage: AiUsageService,
    private val security: SecurityMonitoringService,
    @param:Value("\${GOVBIZ_METRICS_TOKEN:}") private val token: String,
) {
    @GetMapping("/internal/v1/llmops/daily")
    fun daily(
        @RequestHeader("Authorization", required = false) auth: String?,
        @RequestParam day: LocalDate,
    ): ResponseEntity<DailyMetricsResponse> {
        if (token.isBlank() || token.length < 32 ||
            !MessageDigest.isEqual("Bearer $token".toByteArray(), auth.orEmpty().toByteArray())
        ) return ResponseEntity.status(401).build()
        if (day.year < 1001 || day >= LocalDate.now(ZoneOffset.UTC)) return ResponseEntity.badRequest().build()
        val cost = usage.dailyUsage(day)
        val overview = SecurityMonitoringResponse.from(security.overview(1, day, 1, null, null, null, null))
        val checks = overview.daily.single()
        val engines = overview.protection
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(
            DailyMetricsResponse(
                AiRequestMetricsResponse(day, day, features = requests.summary(day, day).map(AiRequestMetricResponse::from)),
                AiJobMetricsResponse(day, day, features = jobs.summary(day, day).map(AiJobFeatureResponse::from)),
                AdminAiTraceCoverageResponse.from(day, day, cost.coverage),
                DailyCostsResponse(
                    day, day, AdminAiUsageTotalsResponse.from(cost.totals),
                    cost.actualUsd?.setScale(6, RoundingMode.HALF_UP)?.toPlainString(),
                    cost.byFeature.map(AdminAiUsageGroupResponse::from), cost.byModel.map(AdminAiUsageGroupResponse::from),
                ),
                DailyChecksResponse(
                    listOf(CheckCountsResponse(checks.date, checks.checks, checks.blocked)),
                    ProtectionCountsResponse(engines.masked, engines.nemoChecks, engines.presidioChecks, engines.jointChecks),
                ),
            ),
        )
    }
}
