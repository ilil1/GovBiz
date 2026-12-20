package ai.govbiz.core.aisecurity.client

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.SecurityAnswerState
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityReviewContext
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.repository.AiSecurityRepository
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
import java.time.Clock
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.util.Base64
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Test
import org.mockito.Mockito
import org.springframework.http.HttpStatus
import org.springframework.test.web.client.MockRestServiceServer
import org.springframework.test.web.client.match.MockRestRequestMatchers.header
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
    private fun counts(stage: SecurityStage, personal: Int = 0) = StageChecks(
        stage, 1, BlockReason.entries.associateWith { if (it == BlockReason.PERSONAL) personal else 0 },
    )

    @Test
    fun recordsEachIdentifierOnceEvenWhenTheSameCheckMasksSeveralTypes() {
        server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.OK)
            .header("X-GovBiz-AI-Security", """[{"stage":"input","checks":1,"presidio":1,"masked":1,"email":1,"phone":1,"residentNumber":1,"businessNumber":1}]"""))
        client.post().uri(path).retrieve().toBodilessEntity()
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, listOf(
            counts(SecurityStage.INPUT).copy(presidio = 1, masked = 1, email = 1, phone = 1, residentNumber = 1, businessNumber = 1),
        ), null)
    }

    @Test
    fun keepsTaskBoundariesForChecksInTheSameStage() {
        val url = "http://ai.test/internal/v1/assistant/agent"
        val header = """[{"stage":"tool_call","task":"SAVED_PROGRAMS","checks":1,"nemo":1,"joint":0},
            {"stage":"tool_call","task":"PARTNER_MATCH","checks":1,"nemo":1,"joint":0,"policy":1,"intentMismatch":1}]""".replace("\n", "")
        server.expect(requestTo(url)).andRespond(withStatus(HttpStatus.UNPROCESSABLE_CONTENT)
            .header("X-GovBiz-AI-Security", header))
        assertThrows(HttpClientErrorException::class.java) { client.post().uri(url).retrieve().toBodilessEntity() }
        val base = counts(SecurityStage.TOOL_CALL).copy(nemo = 1, joint = 0)
        Mockito.verify(repository).record(at, SecurityFeature.ASSISTANT, listOf(
            base.copy(task = SecurityTask.SAVED_PROGRAMS),
            base.copy(task = SecurityTask.PARTNER_MATCH, blocked = base.blocked + (BlockReason.INTENT_MISMATCH to 1)),
        ), null)
    }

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
    fun attributesEachToolCallBlockToOneReasonBeforeReturning422() {
        val url = "http://ai.test/internal/v1/assistant/agent"
        val cases = mapOf(
            "" to BlockReason.POLICY,
            ""","toolNotAllowed":1""" to BlockReason.TOOL_NOT_ALLOWED,
            ""","invalidArgs":1""" to BlockReason.INVALID_ARGS,
            ""","intentMismatch":1""" to BlockReason.INTENT_MISMATCH,
            ""","missingCallId":1""" to BlockReason.MISSING_CALL_ID,
            ""","duplicateCallId":1""" to BlockReason.DUPLICATE_CALL,
        )
        val review = Base64.getEncoder().encodeToString("""{"question":"모집 현황"}""".toByteArray())
        for (detail in cases.keys) {
            server.expect(requestTo(url)).andRespond(withStatus(HttpStatus.UNPROCESSABLE_CONTENT)
                .header("X-GovBiz-AI-Security", """[{"stage":"tool_call","checks":2,"nemo":2,"joint":0,"policy":1$detail}]""")
                .header("X-GovBiz-AI-Review", review))
        }
        val base = counts(SecurityStage.TOOL_CALL)
        for (reason in cases.values) {
            assertThrows(HttpClientErrorException::class.java) { client.post().uri(url).retrieve().toBodilessEntity() }
            val check = base.copy(checks = 2, blocked = base.blocked + (reason to 1), nemo = 2, joint = 0)
            Mockito.verify(repository).record(at, SecurityFeature.ASSISTANT, listOf(check), null,
                SecurityReviewContext("모집 현황", null, SecurityAnswerState.NOT_GENERATED))
        }
    }

    @Test
    fun recordsEachViolationInTheReplyBatchWithoutDoubleCountingPolicy() {
        val url = "http://ai.test/internal/v1/assistant/agent"
        val header = """[{"stage":"tool","checks":6,"nemo":6,"joint":0,"policy":3,"resultIdError":1,"duplicateResult":1,"nameMismatch":1}]"""
        val review = Base64.getEncoder().encodeToString("""{"question":"모집 현황"}""".toByteArray())
        server.expect(requestTo(url)).andRespond(withStatus(HttpStatus.UNPROCESSABLE_CONTENT)
            .header("X-GovBiz-AI-Security", header).header("X-GovBiz-AI-Review", review))
        assertThrows(HttpClientErrorException::class.java) { client.post().uri(url).retrieve().toBodilessEntity() }
        val base = counts(SecurityStage.TOOL)
        val blocked = base.blocked + mapOf(
            BlockReason.RESULT_ID_ERROR to 1, BlockReason.DUPLICATE_RESULT to 1, BlockReason.NAME_MISMATCH to 1,
        )
        Mockito.verify(repository).record(at, SecurityFeature.ASSISTANT,
            listOf(base.copy(checks = 6, blocked = blocked, nemo = 6, joint = 0)), null,
            SecurityReviewContext("모집 현황", null, SecurityAnswerState.NOT_GENERATED))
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
    fun cheezoneScoresAreRecordedWithoutCreatingABlock() {
        val header = """[{"stage":"input","checks":1,"nemo":1,"presidio":1,"masked":1,"bankAccount":1,"joint":1,"cheezone":1,"cheezoneMs":37,"detections":[9584]}]"""
        server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.OK).header("X-GovBiz-AI-Security", header))
        assertEquals(200, client.get().uri(path).retrieve().toBodilessEntity().statusCode.value())
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, listOf(
            counts(SecurityStage.INPUT).copy(nemo = 1, presidio = 1, masked = 1, bankAccount = 1, joint = 1, cheezone = 1, cheezoneMs = 37, detections = listOf(9584)),
        ), null)
    }

    @Test
    fun capturesOnlyMaskedExcerptsForTheSameResponseAndPreservesTheOriginalBody() {
        val context = Base64.getEncoder().encodeToString(
            """{"question":"신청 안내 demo@example.invalid","answer":"문의 010-0000-0000"}""".toByteArray(),
        )
        server.expect(requestTo(path)).andExpect(header("X-GovBiz-AI-Review", "v1"))
            .andRespond(withStatus(HttpStatus.OK).body("ok")
                .header("X-GovBiz-AI-Review", context)
                .header("X-GovBiz-AI-Security",
                    """[{"stage":"input","checks":1,"nemo":1,"joint":1,"cheezone":1,"detections":[9584]},{"stage":"output","checks":1}]"""))
        assertEquals("ok", client.post().uri(path).retrieve().body(String::class.java))
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, listOf(
            counts(SecurityStage.INPUT).copy(nemo = 1, joint = 1, cheezone = 1, detections = listOf(9584)),
            counts(SecurityStage.OUTPUT),
        ), null, SecurityReviewContext("신청 안내 [이메일]", "문의 [전화번호]", SecurityAnswerState.GENERATED))
    }

    @Test
    fun onlyPublicNoticeDetectionsKeepTheMaskedPassage() {
        val context = Base64.getEncoder().encodeToString(
            """{"question":"접수처","answer":"온라인","noticeExcerpt":"접수 demo@example.invalid"}""".toByteArray(),
        )
        val header = """[{"stage":"document","checks":1,"nemo":1,"joint":1,"cheezone":1,"detections":[9947]},{"stage":"output","checks":1}]"""
        val application = "http://ai.test/internal/v1/application-preparations/draft"
        for (url in listOf(path, application)) {
            server.expect(requestTo(url)).andRespond(withStatus(HttpStatus.OK)
                .header("X-GovBiz-AI-Security", header).header("X-GovBiz-AI-Review", context))
        }
        for (url in listOf(path, application)) client.post().uri(url).retrieve().toBodilessEntity()
        val doc = counts(SecurityStage.DOCUMENT).copy(nemo = 1, joint = 1, cheezone = 1, detections = listOf(9947))
        val checks = listOf(doc, counts(SecurityStage.OUTPUT))
        val review = SecurityReviewContext("접수처", "온라인", SecurityAnswerState.GENERATED)
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, checks, null, review.copy(noticeExcerpt = "접수 [이메일]"))
        Mockito.verify(repository).record(at, SecurityFeature.APPLICATION, checks, null, review)
    }

    @Test
    fun inputBlockCannotHaveAnAnswerAndBadExcerptsDoNotDropTheCounters() {
        val context = Base64.getEncoder().encodeToString("""{"question":"신청 기간","answer":"연결 금지"}""".toByteArray())
        for (value in listOf(context, "!!")) {
            server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.UNPROCESSABLE_CONTENT)
                .header("X-GovBiz-AI-Review", value)
                .header("X-GovBiz-AI-Security", """[{"stage":"input","checks":1,"instruction":1}]"""))
        }
        repeat(2) { assertThrows(HttpClientErrorException::class.java) { client.post().uri(path).retrieve().toBodilessEntity() } }
        val input = counts(SecurityStage.INPUT)
        val checks = listOf(input.copy(blocked = input.blocked + (BlockReason.INSTRUCTION to 1)))
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, checks, null,
            SecurityReviewContext("신청 기간", null, SecurityAnswerState.NOT_GENERATED))
        Mockito.verify(repository).record(at, SecurityFeature.EVIDENCE, checks, null, null)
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
            """[{"stage":"tool","checks":1,"nemo":1,"policy":1,"toolNotAllowed":1}]""",
            """[{"stage":"tool_call","checks":1,"policy":1,"invalidArgs":1}]""",
            """[{"stage":"tool_call","checks":2,"nemo":2,"policy":1,"toolNotAllowed":1,"invalidArgs":1}]""",
            """[{"stage":"tool_call","checks":1,"nemo":1,"policy":1,"duplicateResult":1}]""",
            """[{"stage":"tool","checks":1,"nemo":1,"policy":1,"intentMismatch":1}]""",
            """[{"stage":"tool","checks":3,"nemo":3,"policy":1,"nameMismatch":1,"resultIdError":1}]""",
            """[{"stage":"output","checks":1,"presidio":2}]""",
            """[{"stage":"input","checks":1,"presidio":1,"person":2}]""",
            """[{"stage":"input","checks":1,"presidio":1,"phone":2}]""",
            """[{"stage":"output","checks":1,"presidio":1,"businessNumber":-1}]""",
            """[{"stage":"tool","checks":3,"nemo":2,"presidio":1,"joint":-1}]""",
            """[{"stage":"tool","checks":3,"nemo":2,"presidio":1,"joint":2}]""",
            """[{"stage":"output","checks":1,"nemo":1,"presidio":1,"joint":0}]""",
            """[{"stage":"unknown","checks":1}]""",
            """[{"stage":"input","checks":1,"nemo":1,"cheezone":1,"joint":0}]""",
            """[{"stage":"input","checks":1,"nemo":1,"cheezone":1,"joint":1,"detections":[10001]}]""",
            """[{"stage":"document","checks":1,"nemo":1,"cheezoneIncomplete":1,"detections":[9500]}]""",
            """[{"stage":"tool","checks":1,"nemo":1,"joint":1,"cheezone":1,"instruction":1}]""",
            """[{"stage":"output","checks":1,"nemo":1,"joint":1,"cheezone":1}]""",
        )
        invalid.forEach { server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.OK).header("X-GovBiz-AI-Security", it)) }
        repeat(invalid.size) { client.post().uri(path).retrieve().toBodilessEntity() }
        Mockito.verifyNoInteractions(repository)
    }
}
