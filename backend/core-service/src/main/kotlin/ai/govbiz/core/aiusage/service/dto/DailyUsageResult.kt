package ai.govbiz.core.aiusage.service.dto

import ai.govbiz.core.aiusage.domain.AiTraceCoverage
import ai.govbiz.core.aiusage.domain.AiUsageGroup
import ai.govbiz.core.aiusage.domain.AiUsageTotals
import java.math.BigDecimal

data class DailyUsageResult(
    val totals: AiUsageTotals,
    val actualUsd: BigDecimal?,
    val byFeature: List<AiUsageGroup>,
    val byModel: List<AiUsageGroup>,
    val coverage: List<AiTraceCoverage>,
)
