package ai.govbiz.core._common.helper

import org.springframework.http.HttpRequest
import org.springframework.http.client.ClientHttpResponse

/** 사용량과 보안 통계에는 동일한 수집 대상 추적만 연결한다. */
object AiTraceIdHelper {
    const val TRACE_HEADER = "X-GovBiz-Usage-Trace-Id"
    private val AI_ROOT_PATHS = setOf("/internal/v1/gov-agent/decide", "/internal/v1/support-program-conversation/interpret")
    private val TRACE_ID = Regex("[0-9a-f]{32}")
    private val TRACE_PARENT = Regex("^00-([0-9a-f]{32})-([0-9a-f]{16})-01$")

    fun resolve(request: HttpRequest, response: ClientHttpResponse): String? {
        val parent = request.headers.getFirst("traceparent")
        if (parent != null || request.uri.path !in AI_ROOT_PATHS) return traceIdOf(parent)
        return response.headers.getFirst(TRACE_HEADER)?.takeIf { TRACE_ID.matches(it) && it.any { digit -> digit != '0' } }
    }

    fun traceIdOf(header: String?): String? {
        val match = TRACE_PARENT.matchEntire(header ?: return null) ?: return null
        val (traceId, spanId) = match.destructured
        return traceId.takeIf { it.any { digit -> digit != '0' } && spanId.any { digit -> digit != '0' } }
    }
}
