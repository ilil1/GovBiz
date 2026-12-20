package ai.govbiz.core.aisecurity.service.dto

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.ReviewVerdict
import ai.govbiz.core.aisecurity.domain.SecurityEngine
import ai.govbiz.core.aisecurity.domain.SecurityEvent
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import java.time.LocalDate
import java.time.LocalDateTime

data class SecurityTotals(val checks: Long, val blocked: Long)

data class PrivacyResult(
    val inputMasked: Long, val person: Long, val address: Long, val bankAccount: Long,
    val email: Long, val phone: Long, val residentNumber: Long, val businessNumber: Long,
)

data class CheezOneResult(
    val checks: Long, val elapsedMs: Long, val incomplete: Long, val detections: Long,
    val unreviewed: Long, val verdicts: Map<ReviewVerdict, Long>,
)

data class SecurityMonitoringResult(
    val daily: Map<LocalDate, SecurityTotals>,
    val stages: Map<SecurityStage, SecurityTotals>,
    val features: Map<SecurityFeature, SecurityTotals>,
    val reasons: Map<BlockReason, Long>,
    val verdicts: Map<ReviewVerdict, Long>,
    val unreviewed: Long,
    val lastReceivedAt: LocalDateTime?,
    val events: List<SecurityEvent>,
    val matching: Long,
    val page: Int,
    val pageSize: Int,
    val nemoChecks: Long,
    val presidioChecks: Long,
    val jointChecks: Long?,
    val masked: Long,
    val engineBlocks: Map<SecurityEngine, Long>,
    val cheezone: CheezOneResult,
    val privacy: PrivacyResult,
    val tasks: Map<SecurityTask, SecurityTotals>,
)
