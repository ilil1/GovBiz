package ai.govbiz.core.airequestmetrics.controller.dto

import ai.govbiz.core.aiusage.controller.dto.AdminAiTraceCoverageResponse
import ai.govbiz.core.aiusage.controller.dto.AdminAiUsageGroupResponse
import ai.govbiz.core.aiusage.controller.dto.AdminAiUsageTotalsResponse
import java.time.LocalDate

data class DailyMetricsResponse(
    val requests: AiRequestMetricsResponse,
    val jobs: AiJobMetricsResponse,
    val coverage: AdminAiTraceCoverageResponse,
    val costs: DailyCostsResponse,
    val security: DailyChecksResponse,
)

data class DailyCostsResponse(
    val from: LocalDate, val to: LocalDate,
    val totals: AdminAiUsageTotalsResponse, val actualUsd: String?,
    val byFeature: List<AdminAiUsageGroupResponse>, val byModel: List<AdminAiUsageGroupResponse>,
)

data class DailyChecksResponse(val daily: List<CheckCountsResponse>, val protection: ProtectionCountsResponse)
data class CheckCountsResponse(val date: LocalDate, val checks: Long, val blocked: Long)
data class ProtectionCountsResponse(val masked: Long, val nemoChecks: Long, val presidioChecks: Long, val jointChecks: Long?)
