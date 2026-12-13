package ai.govbiz.core.aisecurity.client

import ai.govbiz.core._common.exception.AiServiceCallException
import ai.govbiz.core._common.helper.executeAiServiceCall
import ai.govbiz.core.aisecurity.client.dto.AiSecurityPayload
import org.springframework.beans.factory.annotation.Qualifier
import org.springframework.stereotype.Component
import org.springframework.web.client.RestClient

@Component
class AiSecurityClient(
    @param:Qualifier("aiServiceRestClient") private val restClient: RestClient,
) {
    fun summary(): AiSecurityPayload = executeAiServiceCall {
        restClient.get().uri("/internal/v1/security/summary").retrieve().body(AiSecurityPayload::class.java)
            ?: throw AiServiceCallException.invalidResponse("Missing AI security summary", null)
    }
}
