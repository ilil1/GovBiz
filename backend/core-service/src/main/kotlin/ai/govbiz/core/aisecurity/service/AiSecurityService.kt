package ai.govbiz.core.aisecurity.service

import ai.govbiz.core._common.exception.AiServiceCallException
import ai.govbiz.core.aisecurity.client.AiSecurityClient
import ai.govbiz.core.aisecurity.controller.dto.AiSecurityResponse
import java.time.Instant
import java.time.format.DateTimeParseException
import org.springframework.stereotype.Service

@Service
class AiSecurityService(private val client: AiSecurityClient) {
    fun summary(): AiSecurityResponse {
        val data = client.summary()
        val start = try {
            Instant.parse(data.startedAt ?: invalid())
        } catch (_: DateTimeParseException) {
            invalid()
        }
        fun count(value: Long?) = value?.takeIf { it in 0..9007199254740991L } ?: invalid()
        val result = AiSecurityResponse(
            start, count(data.input), count(data.document), count(data.tool), count(data.output),
            count(data.instruction), count(data.credential), count(data.personal),
            count(data.toolCall), count(data.policy),
        )
        with(result) {
            if (input + document + toolCall + tool + output != instruction + credential + personal + policy) invalid()
        }
        return result
    }

    private fun invalid(): Nothing =
        throw AiServiceCallException.invalidResponse("Invalid AI security summary", null)
}
