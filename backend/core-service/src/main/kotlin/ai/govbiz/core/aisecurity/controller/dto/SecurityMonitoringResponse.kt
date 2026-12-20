package ai.govbiz.core.aisecurity.controller.dto

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.ReviewVerdict
import ai.govbiz.core.aisecurity.domain.SecurityAnswerState
import ai.govbiz.core.aisecurity.domain.SecurityEngine
import ai.govbiz.core.aisecurity.domain.SecurityEventType
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityReview
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import ai.govbiz.core.aisecurity.service.dto.SecurityMonitoringResult
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId

data class SecurityReviewRequest(val expectedVersion: Int?, val verdict: ReviewVerdict?)

data class SecurityContextResponse(
    val question: String?, val answer: String?, val answerState: SecurityAnswerState?,
    val noticeExcerpt: String?,
)

private fun LocalDateTime.seoul() = atZone(ZoneId.of("Asia/Seoul")).toOffsetDateTime()

data class SecurityReviewResponse(
    val version: Int, val verdict: ReviewVerdict, val reviewerId: String, val reviewedAt: OffsetDateTime,
) {
    companion object {
        fun from(row: SecurityReview) = SecurityReviewResponse(row.version, row.verdict, row.reviewerId.toString(), row.reviewedAt.seoul())
    }
}

data class SecurityEventResponse(
    val id: String, val occurredAt: OffsetDateTime, val feature: SecurityFeature,
    val stage: SecurityStage, val reason: BlockReason, val traceId: String?, val version: Int, val verdict: ReviewVerdict?,
    val engine: SecurityEngine, val eventType: SecurityEventType, val scoreBps: Int?, val task: SecurityTask?,
)

data class SecurityDayResponse(val date: LocalDate, val checks: Long, val blocked: Long)
data class SecurityCountResponse(val checks: Long, val blocked: Long)
data class PrivacyResponse(
    val inputMasked: Long, val person: Long, val address: Long, val bankAccount: Long,
    val email: Long, val phone: Long, val residentNumber: Long, val businessNumber: Long,
)

data class CheezOneResponse(
    val checks: Long, val elapsedMs: Long, val incomplete: Long, val detections: Long,
    val unreviewed: Long, val verdicts: Map<ReviewVerdict, Long>,
)

data class SecurityProtectionResponse(
    val nemoChecks: Long, val presidioChecks: Long, val jointChecks: Long?,
    val masked: Long, val blocks: Map<SecurityEngine, Long>,
    val cheezone: CheezOneResponse,
    val privacy: PrivacyResponse,
)

data class SecurityMonitoringResponse(
    val daily: List<SecurityDayResponse>,
    val stages: Map<SecurityStage, SecurityCountResponse>,
    val features: Map<SecurityFeature, SecurityCountResponse>,
    val reasons: Map<BlockReason, Long>,
    val verdicts: Map<ReviewVerdict, Long>,
    val unreviewed: Long,
    val lastReceivedAt: OffsetDateTime?,
    val events: List<SecurityEventResponse>,
    val matching: Long,
    val page: Int,
    val pageSize: Int,
    val protection: SecurityProtectionResponse,
    val tasks: Map<SecurityTask, SecurityCountResponse>,
) {
    companion object {
        fun from(result: SecurityMonitoringResult) = SecurityMonitoringResponse(
            result.daily.map { (date, totals) -> SecurityDayResponse(date, totals.checks, totals.blocked) },
            result.stages.mapValues { SecurityCountResponse(it.value.checks, it.value.blocked) },
            result.features.mapValues { SecurityCountResponse(it.value.checks, it.value.blocked) },
            result.reasons, result.verdicts, result.unreviewed, result.lastReceivedAt?.seoul(),
            result.events.map {
                SecurityEventResponse(it.id.toString(), it.occurredAt.seoul(), it.feature, it.stage, it.reason,
                    it.traceId, it.version, it.verdict, it.engine, it.type, it.scoreBps, it.task)
            },
            result.matching, result.page, result.pageSize,
            SecurityProtectionResponse(result.nemoChecks, result.presidioChecks, result.jointChecks,
                result.masked, result.engineBlocks, with(result.cheezone) {
                    CheezOneResponse(checks, elapsedMs, incomplete, detections, unreviewed, verdicts)
                }, with(result.privacy) {
                    PrivacyResponse(inputMasked, person, address, bankAccount, email, phone, residentNumber, businessNumber)
                }),
            result.tasks.mapValues { SecurityCountResponse(it.value.checks, it.value.blocked) },
        )
    }
}
