package ai.govbiz.core.aisecurity.domain

import java.time.LocalDate
import java.time.LocalDateTime

enum class SecurityFeature {
    GOV_AGENT, SEARCH, EVIDENCE, ASSISTANT, APPLICATION, COMBINATION, INDEX, OTHER;

    companion object {
        /** 요청 경로 원문을 보관하지 않는다. */
        fun of(path: String): SecurityFeature = when (path.removePrefix("/internal/v1/").substringBefore('/')) {
            "gov-agent" -> GOV_AGENT
            "support-program-index" -> if (path.endsWith("/search")) SEARCH else INDEX
            "support-program-conversation", "support-program-rankings" -> SEARCH
            "support-program-evidence" -> if (path.endsWith("/chunks")) INDEX else EVIDENCE
            "assistant" -> ASSISTANT
            "application-preparations" -> APPLICATION
            "combination-reviews" -> COMBINATION
            else -> OTHER
        }
    }
}

enum class SecurityStage { INPUT, DOCUMENT, TOOL, OUTPUT }
enum class BlockReason { INSTRUCTION, CREDENTIAL, PERSONAL }
enum class ReviewVerdict { CONFIRMED, FALSE_POSITIVE, DEFERRED }

data class StageChecks(val stage: SecurityStage, val checks: Int, val blocked: Map<BlockReason, Int>) {
    init {
        require(checks > 0 && blocked.values.all { it >= 0 })
        require(blocked.values.sumOf { it.toLong() } <= checks)
        require(stage == SecurityStage.OUTPUT || blocked.getOrDefault(BlockReason.PERSONAL, 0) == 0)
    }
}

data class SecurityMetric(
    val date: LocalDate,
    val feature: SecurityFeature,
    val stage: SecurityStage,
    val checks: Long,
    val lastReceivedAt: LocalDateTime,
)

data class BlockCount(
    val date: LocalDate,
    val feature: SecurityFeature,
    val stage: SecurityStage,
    val reason: BlockReason,
    val verdict: ReviewVerdict?,
    val count: Long,
)

data class SecurityEvent(
    val id: Long,
    val occurredAt: LocalDateTime,
    val feature: SecurityFeature,
    val stage: SecurityStage,
    val reason: BlockReason,
    val traceId: String?,
    val version: Int,
    val verdict: ReviewVerdict?,
)

data class SecurityReview(
    val version: Int,
    val verdict: ReviewVerdict,
    val reviewerId: Long,
    val reviewedAt: LocalDateTime,
)

data class SecurityEventFilter(
    val start: LocalDateTime,
    val until: LocalDateTime,
    val feature: SecurityFeature? = null,
    val stage: SecurityStage? = null,
    val reason: BlockReason? = null,
    val unreviewed: Boolean = false,
    val verdict: ReviewVerdict? = null,
)
