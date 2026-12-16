package ai.govbiz.core.aisecurity.client

import ai.govbiz.core._common.helper.AiTraceIdHelper
import ai.govbiz.core.aisecurity.client.dto.AiSecurityCountPayload
import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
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
        val response = execution.execute(request, body)
        val raw = response.headers.getFirst("X-GovBiz-AI-Security") ?: return response
        val feature = SecurityFeature.of(request.uri.path)
        try {
            require(raw.length <= 2048)
            val checks = json.readValue(raw, Array<AiSecurityCountPayload>::class.java).map {
                StageChecks(SecurityStage.valueOf(it.stage.uppercase()), it.checks, mapOf(
                    BlockReason.INSTRUCTION to it.instruction,
                    BlockReason.CREDENTIAL to it.credential,
                    BlockReason.PERSONAL to it.personal,
                    BlockReason.POLICY to it.policy,
                ), it.nemo, it.presidio, it.masked, it.joint)
            }
            service.record(feature, checks, AiTraceIdHelper.resolve(request, response))
        } catch (error: Exception) {
            // 통계 저장 장애가 원래의 차단 응답이나 정상 응답을 바꾸지 않도록 한다.
            log.warn("ai_security_not_recorded feature={} error={}", feature, error.javaClass.simpleName)
        }
        return response
    }
}
