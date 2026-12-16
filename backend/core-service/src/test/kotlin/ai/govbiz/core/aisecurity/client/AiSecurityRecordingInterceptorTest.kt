package ai.govbiz.core.aisecurity.client

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.repository.AiSecurityRepository
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
import java.time.Clock
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Test
import org.mockito.Mockito
import org.springframework.http.HttpStatus
import org.springframework.test.web.client.MockRestServiceServer
import org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo
import org.springframework.test.web.client.response.MockRestResponseCreators.withStatus
import org.springframework.web.client.HttpClientErrorException
import org.springframework.web.client.RestClient
import tools.jackson.databind.json.JsonMapper
import tools.jackson.module.kotlin.KotlinModule

class AiSecurityRecordingInterceptorTest {
    private val repository = Mockito.mock(AiSecurityRepository::class.java)
    private val clock = Clock.fixed(Instant.parse("2026-12-15T15:02:03Z"), ZoneId.of("Asia/Seoul"))
    private val builder = RestClient.builder().requestInterceptor(AiSecurityRecordingInterceptor(
        SecurityMonitoringService(repository, clock), JsonMapper.builder().addModule(KotlinModule.Builder().build()).build(),
    ))
    private val server = MockRestServiceServer.bindTo(builder).build()
    private val client = builder.build()
    private val path = "http://ai.test/internal/v1/support-program-evidence/answers"
    private val trace = "d".repeat(32)
    private val at = LocalDateTime.now(clock)
    private fun counts(stage: SecurityStage, personal: Int = 0) = StageChecks(stage, 1, mapOf(
        BlockReason.INSTRUCTION to 0, BlockReason.CREDENTIAL to 0, BlockReason.PERSONAL to personal, BlockReason.POLICY to 0,
    ))

    @Test
    fun recordsBlockedResponseBeforeErrorHandlingAndKeepsTheActualTrace() {
        server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.UNPROCESSABLE_CONTENT)
            .header("X-GovBiz-AI-Security", """[{"stage":"input","checks":1},{"stage":"output","checks":1,"personal":1}]"""))
        val error = assertThrows(HttpClientErrorException::class.java) {
            client.post().uri(path).header("traceparent", "00-$trace-1234567890abcdef-01").retrieve().toBodilessEntity()
        }
        assertEquals(422, error.statusCode.value())
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE,
            listOf(counts(SecurityStage.INPUT), counts(SecurityStage.OUTPUT, 1)), trace)
    }

    @Test
    fun storesPassedChecksWithoutTraceOrModelUsageAndPreservesResponseOnWriteFailure() {
        server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.OK)
            .header("X-GovBiz-AI-Security", """[{"stage":"document","checks":1}]"""))
        val checks = listOf(counts(SecurityStage.DOCUMENT))
        Mockito.doThrow(IllegalStateException()).`when`(repository).record(at, SecurityFeature.EVIDENCE, checks, null)
        assertEquals(200, client.post().uri(path).retrieve().toBodilessEntity().statusCode.value())
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, checks, null)
    }

    @Test
    fun keepsTheToolAndFinalAnswerCountersFromOneResponse() {
        val url = "http://ai.test/internal/v1/assistant/agent"
        val header = """[{"stage":"tool_call","checks":1,"nemo":1},""" +
            """{"stage":"tool","checks":2,"nemo":2,"presidio":1,"masked":1,"joint":1},""" +
            """{"stage":"output","checks":1,"presidio":1,"personal":1}]"""
        server.expect(requestTo(url)).andRespond(withStatus(HttpStatus.UNPROCESSABLE_CONTENT)
            .header("X-GovBiz-AI-Security", header))
        assertThrows(HttpClientErrorException::class.java) { client.post().uri(url).retrieve().toBodilessEntity() }
        Mockito.verify(repository).record(at, SecurityFeature.ASSISTANT, listOf(
            counts(SecurityStage.TOOL_CALL).copy(nemo = 1),
            counts(SecurityStage.TOOL).copy(checks = 2, nemo = 2, presidio = 1, masked = 1, joint = 1),
            counts(SecurityStage.OUTPUT, 1).copy(presidio = 1),
        ), null)
    }

    @Test
    fun distinguishesZeroJointChecksFromUnknownParticipationInLegacyHeaders() {
        val header = """[{"stage":"tool","checks":2,"nemo":1,"presidio":1,"joint":0},""" +
            """{"stage":"output","checks":3,"nemo":2,"presidio":3}]"""
        server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.OK).header("X-GovBiz-AI-Security", header))
        client.post().uri(path).retrieve().toBodilessEntity()
        val tool = counts(SecurityStage.TOOL).copy(checks = 2, nemo = 1, presidio = 1, joint = 0)
        val output = counts(SecurityStage.OUTPUT).copy(checks = 3, nemo = 2, presidio = 3)
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, listOf(tool, output), null)
        assertEquals(0, tool.jointChecks())
        assertNull(tool.copy(joint = null).jointChecks())
        assertEquals(2, output.jointChecks())
    }

    @Test
    fun inconsistentOrDuplicateStagesDoNotCreatePartialStatistics() {
        val invalid = listOf(
            """[{"stage":"input","checks":1,"credential":2}]""",
            """[{"stage":"input","checks":1},{"stage":"input","checks":1}]""",
            """[{"stage":"tool","checks":1,"personal":1}]""",
            """[{"stage":"tool","checks":1,"masked":1}]""",
            """[{"stage":"tool","checks":1,"presidio":1,"masked":1,"nemo":1,"policy":1}]""",
            """[{"stage":"input","checks":1,"nemo":1,"policy":1}]""",
            """[{"stage":"output","checks":1,"presidio":2}]""",
            """[{"stage":"tool","checks":3,"nemo":2,"presidio":1,"joint":-1}]""",
            """[{"stage":"tool","checks":3,"nemo":2,"presidio":1,"joint":2}]""",
            """[{"stage":"output","checks":1,"nemo":1,"presidio":1,"joint":0}]""",
            """[{"stage":"unknown","checks":1}]""",
        )
        invalid.forEach { server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.OK).header("X-GovBiz-AI-Security", it)) }
        repeat(invalid.size) { client.post().uri(path).retrieve().toBodilessEntity() }
        Mockito.verifyNoInteractions(repository)
    }
}
