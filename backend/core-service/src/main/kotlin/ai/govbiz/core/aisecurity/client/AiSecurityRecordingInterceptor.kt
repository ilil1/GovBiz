package ai.govbiz.core.aisecurity.client

import ai.govbiz.core._common.helper.AiTraceIdHelper
import ai.govbiz.core.aisecurity.client.dto.AiSecurityCountPayload
import ai.govbiz.core.aisecurity.client.dto.AiSecurityReviewPayload
import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.SecurityAnswerState
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityReviewContext
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.helper.ReviewExcerptMaskingHelper
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
import java.util.Base64
import org.slf4j.LoggerFactory
import org.springframework.http.HttpRequest
import org.springframework.http.client.ClientHttpRequestExecution
import org.springframework.http.client.ClientHttpRequestInterceptor
import org.springframework.http.client.ClientHttpResponse
import org.springframework.stereotype.Component
import tools.jackson.databind.ObjectMapper

@Component
class AiSecurityRecordingInterceptor(
    private val service: SecurityMonitoringService,
    private val json: ObjectMapper,
) : ClientHttpRequestInterceptor {
    private val log = LoggerFactory.getLogger(javaClass)

    override fun intercept(request: HttpRequest, body: ByteArray, execution: ClientHttpRequestExecution): ClientHttpResponse {
        // RestClient가 오류 상태를 예외로 바꾸기 전에 422를 포함한 모든 응답에서 집계한다.
        request.headers.set(REVIEW_HEADER, "v1")
        val response = execution.execute(request, body)
        val raw = response.headers.getFirst("X-GovBiz-AI-Security") ?: return response
        val feature = SecurityFeature.of(request.uri.path)
        try {
            require(raw.length <= 4096)
            val checks = json.readValue(raw, Array<AiSecurityCountPayload>::class.java).map {
                // policy는 세부 사유를 포함한 합계다. 구버전의 차단과 분류되지 않은 건만 POLICY로 남긴다.
                val violations = mapOf(
                    BlockReason.TOOL_NOT_ALLOWED to it.toolNotAllowed,
                    BlockReason.INVALID_ARGS to it.invalidArgs,
                    BlockReason.INTENT_MISMATCH to it.intentMismatch,
                    BlockReason.MISSING_CALL_ID to it.missingCallId,
                    BlockReason.DUPLICATE_CALL to it.duplicateCallId,
                    BlockReason.RESULT_ID_ERROR to it.resultIdError,
                    BlockReason.DUPLICATE_RESULT to it.duplicateResult,
                    BlockReason.NAME_MISMATCH to it.nameMismatch,
                )
                val detailed = violations.values.sumOf(Int::toLong)
                require(detailed in 0L..it.policy.toLong())
                StageChecks(SecurityStage.valueOf(it.stage.uppercase()), it.checks, violations + mapOf(
                    BlockReason.INSTRUCTION to it.instruction,
                    BlockReason.CREDENTIAL to it.credential,
                    BlockReason.PERSONAL to it.personal,
                    BlockReason.POLICY to it.policy - detailed.toInt(),
                ), it.nemo, it.presidio, it.masked, it.joint,
                    it.cheezone, it.cheezoneMs, it.cheezoneIncomplete, it.detections,
                    it.person, it.address, it.bankAccount, it.task?.let(SecurityTask::valueOf),
                    it.email, it.phone, it.residentNumber, it.businessNumber)
            }
            val context = response.headers.getFirst(REVIEW_HEADER)?.let { reviewContext(it, checks, request.uri.path) }
            service.record(feature, checks, AiTraceIdHelper.resolve(request, response), context)
        } catch (error: Exception) {
            // 통계 저장 장애가 원래의 차단 응답이나 정상 응답을 바꾸지 않도록 한다.
            log.warn("ai_security_not_recorded feature={} error={}", feature, error.javaClass.simpleName)
        }
        return response
    }

    // 잘못된 발췌가 도착해도 정상적인 집계와 검토 이력은 보존한다.
    private fun reviewContext(encoded: String, checks: List<StageChecks>, path: String): SecurityReviewContext? = try {
        require(encoded.length <= 4096)
        val payload = json.readValue(Base64.getDecoder().decode(encoded), AiSecurityReviewPayload::class.java)
        val output = checks.firstOrNull { it.stage == SecurityStage.OUTPUT }
        val state = when {
            output != null && output.blocked.values.any { it > 0 } -> SecurityAnswerState.BLOCKED
            output != null && !payload.answer.isNullOrBlank() -> SecurityAnswerState.GENERATED
            checks.any { check -> check.blocked.any { (reason, count) ->
                count > 0 && (check.stage != SecurityStage.TOOL || reason.toolStage == SecurityStage.TOOL)
            } } ->
                SecurityAnswerState.NOT_GENERATED
            else -> SecurityAnswerState.UNAVAILABLE
        }
        // 공고를 한 묶음으로 검사한 경로에서만 해당 구간과 점수를 한 건으로 연결한다.
        val document = checks.singleOrNull { it.stage == SecurityStage.DOCUMENT }
        val notice = if (path in NOTICE_PATHS && document?.detections?.size == 1) {
            runCatching { excerpt(payload.noticeExcerpt, 800) }.getOrNull()
        } else null
        SecurityReviewContext(
            excerpt(payload.question, 240),
            if (output == null) null else excerpt(payload.answer, 480),
            state,
            notice,
        )
    } catch (error: Exception) {
        log.warn("ai_security_review_omitted error={}", error.javaClass.simpleName)
        null
    }

    private fun excerpt(value: String?, limit: Int): String? {
        if (value.isNullOrBlank()) return null
        require(value.codePointCount(0, value.length) <= limit && value.none(Char::isISOControl))
        val masked = ReviewExcerptMaskingHelper.mask(value)
        if (CREDENTIAL.containsMatchIn(value) || CREDENTIAL.containsMatchIn(masked)) return "[인증정보 포함 · 비공개]"
        return masked.takeIf { it.codePointCount(0, it.length) <= limit }
    }

    private companion object {
        const val REVIEW_HEADER = "X-GovBiz-AI-Review"
        val NOTICE_PATHS = setOf(
            "/internal/v1/support-program-evidence/answers",
            "/internal/v1/support-program-rankings/rank",
            "/internal/v1/assistant/agent",
        )
        val CREDENTIAL = Regex("""(?i)\b(?:bearer|authorization|password|api[_ -]?key|access[_ -]?token)\b|비밀번호|인증키|접근\s*토큰|\bsk-[a-z0-9_-]{10,}""")
    }
}
