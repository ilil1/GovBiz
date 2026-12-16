package ai.govbiz.core.aisecurity.service

import ai.govbiz.core._common.exception.AiServiceCallException
import ai.govbiz.core.aisecurity.client.AiSecurityClient
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Test
import org.springframework.http.MediaType
import org.springframework.test.web.client.MockRestServiceServer
import org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo
import org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess
import org.springframework.web.client.RestClient

class AiSecurityServiceTest {
    private val builder = RestClient.builder().baseUrl("http://ai")
    private val server = MockRestServiceServer.bindTo(builder).build()
    private val service = AiSecurityService(AiSecurityClient(builder.build()))

    private fun respond(output: Long) {
        val body = """{"startedAt":"2026-01-01T00:00:00Z","input":1,"document":0,"tool":0,"output":$output,
            "instruction":1,"credential":0,"personal":2}"""
        server.expect(requestTo("http://ai/internal/v1/security/summary"))
            .andRespond(withSuccess(body, MediaType.APPLICATION_JSON))
    }

    @Test
    fun readsValidatedCounters() {
        respond(2)
        assertEquals(2L, service.summary().personal)
        server.verify()
    }

    @Test
    fun includesToolCallsAndPolicyBlocksFromTheAiService() {
        val body = """{"startedAt":"2026-01-01T00:00:00Z","input":0,"document":0,"tool_call":1,"tool":0,
            "output":0,"instruction":0,"credential":0,"personal":0,"policy":1}"""
        server.expect(requestTo("http://ai/internal/v1/security/summary"))
            .andRespond(withSuccess(body, MediaType.APPLICATION_JSON))
        val summary = service.summary()
        assertEquals(1L, summary.toolCall)
        assertEquals(1L, summary.policy)
        server.verify()
    }

    @Test
    fun rejectsInconsistentCounts() {
        respond(0)
        assertThrows(AiServiceCallException::class.java) { service.summary() }
        server.verify()
    }
}
