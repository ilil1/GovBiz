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

// 복합 질문의 도구 검사에만 기록한다. 단일 질문과 이전 이력은 null이다.
enum class SecurityTask { SAVED_PROGRAMS, COMPANY_PROFILE, PARTNER_MATCH }
enum class SecurityStage { INPUT, DOCUMENT, TOOL_CALL, TOOL, OUTPUT }
enum class BlockReason(val toolStage: SecurityStage? = null) {
    INSTRUCTION, CREDENTIAL, PERSONAL, POLICY,
    TOOL_NOT_ALLOWED(SecurityStage.TOOL_CALL), INVALID_ARGS(SecurityStage.TOOL_CALL),
    INTENT_MISMATCH(SecurityStage.TOOL_CALL), MISSING_CALL_ID(SecurityStage.TOOL_CALL),
    DUPLICATE_CALL(SecurityStage.TOOL_CALL),
    RESULT_ID_ERROR(SecurityStage.TOOL), DUPLICATE_RESULT(SecurityStage.TOOL), NAME_MISMATCH(SecurityStage.TOOL),
}
enum class SecurityEngine { GOVBIZ, NEMO, PRESIDIO, CHEEZONE }
enum class SecurityEventType { BLOCK, DETECTION }
enum class ReviewVerdict { CONFIRMED, FALSE_POSITIVE, DEFERRED }
enum class SecurityAnswerState { GENERATED, BLOCKED, NOT_GENERATED, UNAVAILABLE }

data class SecurityReviewContext(
    val question: String?,
    val answer: String?,
    val answerState: SecurityAnswerState?,
    val noticeExcerpt: String? = null,
)

data class StageChecks(
    val stage: SecurityStage, val checks: Int, val blocked: Map<BlockReason, Int>,
    val nemo: Int = 0, val presidio: Int = 0, val masked: Int = 0, val joint: Int? = null,
    val cheezone: Int = 0, val cheezoneMs: Long = 0, val cheezoneIncomplete: Int = 0,
    val detections: List<Int> = emptyList(),
    val person: Int = 0, val address: Int = 0, val bankAccount: Int = 0,
    val task: SecurityTask? = null,
    val email: Int = 0, val phone: Int = 0, val residentNumber: Int = 0, val businessNumber: Int = 0,
) {
    init {
        require(task == null || stage == SecurityStage.TOOL_CALL || stage == SecurityStage.TOOL)
        require(checks > 0 && blocked.values.all { it >= 0 })
        require(nemo in 0..checks && presidio in 0..checks && masked in 0..presidio)
        // CheezOne은 NeMo를 통과한 텍스트만 검사한다. 세 엔진이 모두 참여해도 공동 검사는 한 건이다.
        require(cheezone in 0..nemo && cheezoneIncomplete in 0..(nemo - cheezone))
        require(cheezone + cheezoneIncomplete == 0 || stage in setOf(SecurityStage.INPUT, SecurityStage.DOCUMENT, SecurityStage.TOOL))
        require(cheezoneMs in 0..(cheezone * 60_000L))
        require(detections.size <= cheezone && detections.all { it in 0..10_000 })
        require(cheezone == 0 || joint != null)
        require(joint == null || (joint in cheezone..nemo && joint - cheezone <= presidio && nemo - joint <= checks - presidio))
        require(masked == 0 || stage == SecurityStage.TOOL || stage == SecurityStage.INPUT)
        require(person in 0..presidio && address in 0..presidio && bankAccount in 0..presidio)
        require(email in 0..presidio && phone in 0..presidio && residentNumber in 0..presidio && businessNumber in 0..presidio)
        require(blocked.values.sumOf { it.toLong() } + masked <= checks)
        require(blocked.values.sumOf { it.toLong() } + cheezone + cheezoneIncomplete <= checks)
        require(stage == SecurityStage.OUTPUT || blocked.getOrDefault(BlockReason.PERSONAL, 0) == 0)
        val details = blocked.filterKeys { it.toolStage != null }
        require(details.all { (reason, count) -> count == 0 || stage == reason.toolStage })
        // 호출 ID를 GovBiz에서 거부한 경우에도 해당 호출의 스키마는 NeMo가 검사했다.
        val policy = blocked.getOrDefault(BlockReason.POLICY, 0) + details.values.sumOf(Int::toLong)
        require(policy == 0L || (stage == SecurityStage.TOOL_CALL || stage == SecurityStage.TOOL) && policy <= nemo)
        require(nemo == 0 || policy + blocked.getOrDefault(BlockReason.INSTRUCTION, 0) <= nemo)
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
        BlockReason.TOOL_NOT_ALLOWED, BlockReason.INVALID_ARGS, BlockReason.INTENT_MISMATCH,
        BlockReason.RESULT_ID_ERROR, BlockReason.DUPLICATE_RESULT, BlockReason.NAME_MISMATCH -> SecurityEngine.NEMO
        BlockReason.INSTRUCTION, BlockReason.POLICY -> if (nemo > 0) SecurityEngine.NEMO else SecurityEngine.GOVBIZ
        BlockReason.PERSONAL -> if (presidio > 0) SecurityEngine.PRESIDIO else SecurityEngine.GOVBIZ
        BlockReason.CREDENTIAL, BlockReason.MISSING_CALL_ID, BlockReason.DUPLICATE_CALL -> SecurityEngine.GOVBIZ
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
    val cheezone: Long,
    val cheezoneMs: Long,
    val cheezoneIncomplete: Long,
    val person: Long = 0, val address: Long = 0, val bankAccount: Long = 0,
    val email: Long = 0, val phone: Long = 0, val residentNumber: Long = 0, val businessNumber: Long = 0,
)

data class SecurityEventCount(
    val date: LocalDate,
    val feature: SecurityFeature,
    val stage: SecurityStage,
    val reason: BlockReason,
    val verdict: ReviewVerdict?,
    val count: Long,
    val engine: SecurityEngine,
    val type: SecurityEventType,
    val task: SecurityTask? = null,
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
    val type: SecurityEventType,
    val scoreBps: Int?,
    val task: SecurityTask? = null,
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
    val type: SecurityEventType = SecurityEventType.BLOCK,
    val task: SecurityTask? = null,
)
