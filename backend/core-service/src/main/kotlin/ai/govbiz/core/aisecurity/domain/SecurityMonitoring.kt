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

enum class SecurityStage { INPUT, DOCUMENT, TOOL_CALL, TOOL, OUTPUT }
enum class BlockReason { INSTRUCTION, CREDENTIAL, PERSONAL, POLICY }
enum class SecurityEngine { GOVBIZ, NEMO, PRESIDIO }
enum class ReviewVerdict { CONFIRMED, FALSE_POSITIVE, DEFERRED }

data class StageChecks(
    val stage: SecurityStage, val checks: Int, val blocked: Map<BlockReason, Int>,
    val nemo: Int = 0, val presidio: Int = 0, val masked: Int = 0, val joint: Int? = null,
) {
    init {
        require(checks > 0 && blocked.values.all { it >= 0 })
        require(nemo in 0..checks && presidio in 0..checks && masked in 0..presidio)
        require(joint == null || (joint in 0..minOf(nemo, presidio) && nemo - joint <= checks - presidio))
        require(masked == 0 || stage == SecurityStage.TOOL)
        require(blocked.values.sumOf { it.toLong() } + masked <= checks)
        require(stage == SecurityStage.OUTPUT || blocked.getOrDefault(BlockReason.PERSONAL, 0) == 0)
        val policy = blocked.getOrDefault(BlockReason.POLICY, 0)
        require(policy == 0 || (stage == SecurityStage.TOOL_CALL || stage == SecurityStage.TOOL) && policy <= nemo)
        require(nemo == 0 || policy.toLong() + blocked.getOrDefault(BlockReason.INSTRUCTION, 0) <= nemo)
        require(presidio == 0 || blocked.getOrDefault(BlockReason.PERSONAL, 0) <= presidio)
    }

    // 구버전 응답은 한 엔진이 전부 참여했거나 하나도 참여하지 않았을 때만 교집합이 확정된다.
    fun jointChecks(): Int? = joint ?: when {
        nemo == 0 || presidio == 0 -> 0
        nemo == checks -> presidio
        presidio == checks -> nemo
        else -> null
    }

    // 구버전 AI가 보낸 검사에는 엔진 카운터가 없다. 새 엔진의 실적으로 소급하지 않는다.
    fun engine(reason: BlockReason): SecurityEngine = when (reason) {
        BlockReason.INSTRUCTION, BlockReason.POLICY -> if (nemo > 0) SecurityEngine.NEMO else SecurityEngine.GOVBIZ
        BlockReason.PERSONAL -> if (presidio > 0) SecurityEngine.PRESIDIO else SecurityEngine.GOVBIZ
        BlockReason.CREDENTIAL -> SecurityEngine.GOVBIZ
    }
}

data class SecurityMetric(
    val date: LocalDate,
    val feature: SecurityFeature,
    val stage: SecurityStage,
    val checks: Long,
    val lastReceivedAt: LocalDateTime,
    val nemo: Long,
    val presidio: Long,
    val masked: Long,
    val joint: Long?,
)

data class BlockCount(
    val date: LocalDate,
    val feature: SecurityFeature,
    val stage: SecurityStage,
    val reason: BlockReason,
    val verdict: ReviewVerdict?,
    val count: Long,
    val engine: SecurityEngine,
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
    val engine: SecurityEngine,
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
