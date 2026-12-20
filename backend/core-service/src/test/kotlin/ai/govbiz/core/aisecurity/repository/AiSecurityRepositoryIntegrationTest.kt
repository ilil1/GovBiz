package ai.govbiz.core.aisecurity.repository

import ai.govbiz.core._common.test.MySqlTestContainerConfig
import ai.govbiz.core.account.domain.AccountRole
import ai.govbiz.core.account.helper.AccountTestHelper
import ai.govbiz.core.account.service.AccountSessionService
import ai.govbiz.core.admin.web.AdminPrincipalArgumentResolver
import ai.govbiz.core.aisecurity.controller.SecurityMonitoringController
import ai.govbiz.core.aisecurity.controller.dto.SecurityMonitoringResponse
import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.ReviewVerdict
import ai.govbiz.core.aisecurity.domain.SecurityAnswerState
import ai.govbiz.core.aisecurity.domain.SecurityReviewContext
import ai.govbiz.core.aisecurity.domain.SecurityEventFilter
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.service.SecurityEventMissing
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
import ai.govbiz.core.aisecurity.service.SecurityReviewConflict
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Test
import org.mockito.Mockito
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.context.annotation.Import
import org.springframework.http.HttpStatus
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.web.client.MockRestServiceServer
import org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo
import org.springframework.test.web.client.response.MockRestResponseCreators.withStatus
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.header
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.test.web.servlet.setup.MockMvcBuilders
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.client.HttpClientErrorException
import org.springframework.web.client.RestClient
import tools.jackson.databind.ObjectMapper

@SpringBootTest(properties = [
    "app.account.jwt-secret=test-jwt-secret-0123456789abcdef0123456789",
    "app.ai-service.base-url=http://127.0.0.1:1",
    "app.bizinfo.sync.enabled=false", "app.support-program-index.enabled=false",
    "app.application-document.jobs.enabled=false", "app.ai-cost.sync-enabled=false",
])
@Import(MySqlTestContainerConfig::class)
class AiSecurityRepositoryIntegrationTest {
    @Autowired private lateinit var repository: AiSecurityRepository
    @Autowired private lateinit var service: SecurityMonitoringService
    @Autowired private lateinit var transactionManager: PlatformTransactionManager
    @Autowired private lateinit var aiServiceRestClient: RestClient
    @Autowired private lateinit var json: ObjectMapper
    @Autowired private lateinit var jdbc: JdbcTemplate

    @Test
    fun countsAndFiltersMultiTaskChecksWithoutReclassifyingSingleTaskHistory() {
        val day = LocalDate.of(2004, 6, 16)
        val saved = StageChecks(SecurityStage.TOOL_CALL, 1, emptyMap(), nemo = 1, joint = 0, task = SecurityTask.SAVED_PROGRAMS)
        val partner = saved.copy(task = SecurityTask.PARTNER_MATCH, blocked = mapOf(BlockReason.INTENT_MISMATCH to 1))
        val result = StageChecks(SecurityStage.TOOL, 2, emptyMap(), nemo = 2, presidio = 1, joint = 1,
            task = SecurityTask.SAVED_PROGRAMS)
        repeat(2) {
            repository.record(day.atTime(10, it), SecurityFeature.ASSISTANT, listOf(saved, result, partner), null)
        }
        repository.record(day.atTime(12, 0), SecurityFeature.ASSISTANT, listOf(partner.copy(task = null)), null)
        val view = service.overview(1, day, 1, null, null, null, null, task = SecurityTask.PARTNER_MATCH)
        assertEquals(2L, view.matching)
        assertEquals(9L, view.daily.getValue(day).checks)
        assertEquals(3L, view.daily.getValue(day).blocked)
        assertEquals(6L, view.tasks.getValue(SecurityTask.SAVED_PROGRAMS).checks)
        assertEquals(2L, view.tasks.getValue(SecurityTask.PARTNER_MATCH).blocked)
        val payload = json.readTree(json.writeValueAsString(SecurityMonitoringResponse.from(view)))
        assertEquals("PARTNER_MATCH", payload["events"][0]["task"].asString())
        assertEquals(0L, payload["tasks"]["SAVED_PROGRAMS"]["blocked"].asLong())
        assertEquals(2L, view.jointChecks)
        assertEquals(0L, service.overview(1, day, 1, null, null, null, null, task = SecurityTask.SAVED_PROGRAMS).matching)
        assertThrows(IllegalArgumentException::class.java) { service.record(SecurityFeature.ASSISTANT, listOf(saved, saved), null) }
        assertThrows(IllegalArgumentException::class.java) { service.record(SecurityFeature.SEARCH, listOf(saved), null) }
    }

    @Test
    fun onlyAdminDetailReadsExcerptsAndExpiryPreservesReviews() {
        val sessions = Mockito.mock(AccountSessionService::class.java)
        Mockito.doReturn(AccountTestHelper.account(id = 47, role = AccountRole.ADMIN))
            .`when`(sessions).requireAccount(null)
        val mvc = MockMvcBuilders.standaloneSetup(SecurityMonitoringController(service))
            .setCustomArgumentResolvers(AdminPrincipalArgumentResolver { sessions }).build()
        val now = LocalDateTime.now(ZoneId.of("Asia/Seoul")).withNano(0)
        val context = SecurityReviewContext("지원 조건 <질문> 📝", "문의 [전화번호]", SecurityAnswerState.BLOCKED)
        val checks = listOf(
            StageChecks(SecurityStage.INPUT, 1, emptyMap(), nemo = 1, presidio = 1, joint = 1),
            StageChecks(SecurityStage.DOCUMENT, 1, emptyMap(), nemo = 1, joint = 0),
            StageChecks(SecurityStage.OUTPUT, 1, mapOf(BlockReason.PERSONAL to 1), presidio = 1),
        )
        val feature = SecurityFeature.EVIDENCE
        repository.record(now, feature, checks, null, context)
        val path = "/api/v1/admin/ai-security"
        mvc.perform(get("$path/overview").param("feature", feature.name))
            .andExpect(status().isOk).andExpect(jsonPath("$.events[0].question").doesNotExist())
            .andExpect(jsonPath("$.events[0].answer").doesNotExist())
            .andExpect(jsonPath("$.events[0].scoreBps").doesNotExist())
            .andExpect(jsonPath("$.protection.cheezone").doesNotExist())
        val event = repository.events(SecurityEventFilter(now, now.plusSeconds(1), feature), 0, 10).single()
        mvc.perform(get("$path/events/${event.id}/context"))
            .andExpect(status().isOk).andExpect(header().string("Cache-Control", "no-store"))
            .andExpect(jsonPath("$.question").value(context.question))
            .andExpect(jsonPath("$.answer").value(context.answer))
            .andExpect(jsonPath("$.answerState").value("BLOCKED"))
            .andExpect(jsonPath("$.noticeExcerpt").doesNotExist())
        val old = now.minusDays(31)
        repository.record(old, feature, checks, null, context)
        val filter = SecurityEventFilter(old, old.plusSeconds(1), feature, stage = SecurityStage.OUTPUT)
        val id = repository.events(filter, 0, 10).first().id
        service.review(id, 0, ReviewVerdict.DEFERRED, 47)
        assertEquals(context, repository.context(id, old))
        assertNull(service.context(id).question)
        service.expireExcerpts()
        assertNull(repository.context(id, old)?.answer)
        assertEquals(ReviewVerdict.DEFERRED, service.history(id).single().verdict)
        mvc.perform(get("$path/events/0/context")).andExpect(status().isNotFound)
    }

    @Test
    fun maskedInputAndOverlappingTypesAccumulateOncePerCheck() {
        val day = LocalDate.of(2006, 3, 15)
        repeat(2) {
            repository.record(day.atTime(9, it), SecurityFeature.EVIDENCE, listOf(
                StageChecks(SecurityStage.INPUT, 1, emptyMap(), nemo = 1, presidio = 1, masked = 1,
                    joint = 1, person = 1, address = 1, bankAccount = 1,
                    email = 1, phone = 1, businessNumber = 1, residentNumber = 1),
            ), null)
        }
        val result = service.overview(7, day, 1, null, null, null, null)
        val protection = SecurityMonitoringResponse.from(result).protection
        assertEquals(2L, protection.masked)
        assertEquals(2L, protection.privacy.inputMasked)
        assertEquals(2L, protection.privacy.bankAccount)
        assertEquals(2L, protection.privacy.person)
        assertEquals(2L, protection.privacy.address)
        assertEquals(2L, protection.privacy.email)
        assertEquals(2L, protection.privacy.phone)
        assertEquals(2L, protection.privacy.residentNumber)
        assertEquals(2L, protection.privacy.businessNumber)
        assertEquals(0L, result.matching)
    }

    @Test
    fun legacyDetectionsArePreservedButNeverReadOrReviewedAsBlocks() {
        val day = LocalDate.of(2007, 7, 10)
        val at = day.atTime(10, 0)
        jdbc.update("""
            INSERT INTO ai_security_metric (metric_date, feature, stage, check_count, last_received_at,
                nemo_checks, presidio_checks, joint_checks, cheezone_checks)
            VALUES (?, 'EVIDENCE', 'DOCUMENT', 1, ?, 1, 0, 1, 1)
        """.trimIndent(), day, at)
        jdbc.update("""
            INSERT INTO ai_security_event (occurred_at, feature, stage, reason, engine, event_type, score_bps,
                answer_state, notice_excerpt, review_version)
            VALUES (?, 'EVIDENCE', 'DOCUMENT', 'INSTRUCTION', 'CHEEZONE', 'DETECTION', 9800, 'UNAVAILABLE', '공고', 1)
        """.trimIndent(), at)
        val id = jdbc.queryForObject("SELECT id FROM ai_security_event WHERE occurred_at = ?", Long::class.java, at)!!
        jdbc.update("""
            INSERT INTO ai_security_review (event_id, version, verdict, reviewer_id, reviewed_at)
            VALUES (?, 1, 'FALSE_POSITIVE', 47, ?)
        """.trimIndent(), id, at)
        repository.record(at.plusMinutes(1), SecurityFeature.EVIDENCE, listOf(
            StageChecks(SecurityStage.DOCUMENT, 1, mapOf(BlockReason.INSTRUCTION to 1), nemo = 1, joint = 0),
            StageChecks(SecurityStage.INPUT, 1, emptyMap(), nemo = 1, presidio = 1, masked = 1, joint = 1),
        ), null)
        val blocks = service.overview(1, day, 1, null, null, null, null)
        assertEquals(3L, blocks.daily.getValue(day).checks)
        assertEquals(1L, blocks.daily.getValue(day).blocked)
        assertEquals(1L, blocks.jointChecks)
        assertEquals(1L, blocks.matching)
        assertEquals(1L, blocks.unreviewed)
        assertEquals(0L, blocks.verdicts[ReviewVerdict.FALSE_POSITIVE])
        assertEquals("NEMO", blocks.events.single().engine.name)
        assertThrows(SecurityEventMissing::class.java) { service.context(id) }
        assertThrows(SecurityEventMissing::class.java) { service.history(id) }
        assertThrows(SecurityEventMissing::class.java) { service.review(id, 1, ReviewVerdict.CONFIRMED, 47) }
        service.expireExcerpts()
        assertNull(jdbc.queryForObject("SELECT notice_excerpt FROM ai_security_event WHERE id = ?", String::class.java, id))
        assertEquals(1, jdbc.queryForObject("SELECT review_version FROM ai_security_event WHERE id = ?", Int::class.java, id))
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM ai_security_review WHERE event_id = ?", Int::class.java, id))
    }

    @Test
    fun ambiguousLegacyOverlapDoesNotInflateJointChecks() {
        val day = LocalDate.of(2007, 8, 10)
        jdbc.update("""
            INSERT INTO ai_security_metric (metric_date, feature, stage, check_count, last_received_at,
                nemo_checks, presidio_checks, joint_checks, cheezone_checks)
            VALUES (?, 'ASSISTANT', 'TOOL', 3, ?, 2, 1, 1, 1)
        """.trimIndent(), day, day.atStartOfDay())
        val view = service.overview(1, day, 1, null, null, null, null)
        assertNull(view.jointChecks)
        assertEquals(2L, view.nemoChecks)
        assertEquals(1L, view.presidioChecks)
    }

    @Test
    fun engineTotalsKeepLegacyBlocksSeparateAndCountMaskedToolResultsOnce() {
        val day = LocalDate.of(2005, 3, 14)
        val at = day.atTime(10, 0)
        val feature = SecurityFeature.ASSISTANT
        repository.record(at, feature, listOf(StageChecks(SecurityStage.OUTPUT, 1, mapOf(BlockReason.PERSONAL to 1))), null)
        repeat(2) {
            repository.record(at.plusMinutes(it + 1L), feature, listOf(
                StageChecks(SecurityStage.TOOL_CALL, 2, mapOf(BlockReason.POLICY to 1), nemo = 2),
                StageChecks(SecurityStage.TOOL, 2, emptyMap(), nemo = 2, presidio = 1, masked = 1, joint = 1),
                StageChecks(SecurityStage.OUTPUT, 1, mapOf(BlockReason.PERSONAL to 1), presidio = 1),
            ), null)
        }
        val view = service.overview(7, day, 1, null, SecurityStage.TOOL_CALL, BlockReason.POLICY, null)
        val data = json.readTree(json.writeValueAsString(SecurityMonitoringResponse.from(view)))
        assertEquals(2L, view.matching)
        assertEquals(11L, view.daily.getValue(day).checks)
        assertEquals(5L, view.daily.getValue(day).blocked)
        assertEquals(8L, data["protection"]["nemoChecks"].asLong())
        assertEquals(4L, data["protection"]["presidioChecks"].asLong())
        assertEquals(2L, data["protection"]["jointChecks"].asLong())
        assertEquals(2L, data["protection"]["masked"].asLong())
        assertEquals(1L, data["protection"]["blocks"]["GOVBIZ"].asLong())
        assertEquals(2L, data["protection"]["blocks"]["PRESIDIO"].asLong())
        assertEquals(2L, data["protection"]["blocks"]["NEMO"].asLong())
        assertEquals("NEMO", data["events"][0]["engine"].asString())
    }

    @Test
    fun toolCallReasonsFilterIndividualEventsWithoutChangingNemoTotals() {
        val day = LocalDate.of(2006, 4, 17)
        val reasons = listOf(BlockReason.TOOL_NOT_ALLOWED, BlockReason.INVALID_ARGS, BlockReason.POLICY)
        for (reason in reasons) {
            repository.record(day.atTime(10, 0), SecurityFeature.ASSISTANT, listOf(
                StageChecks(SecurityStage.TOOL_CALL, 1, mapOf(reason to 1), nemo = 1, joint = 0),
            ), null)
        }
        for (reason in reasons) {
            val view = service.overview(1, day, 1, null, SecurityStage.TOOL_CALL, reason, null)
            val payload = json.readTree(json.writeValueAsString(SecurityMonitoringResponse.from(view)))
            assertEquals(1L, view.matching)
            assertEquals(reason, view.events.single().reason)
            assertEquals(1L, payload["reasons"][reason.name].asLong())
            assertEquals("NEMO", payload["events"][0]["engine"].asString())
            assertEquals(3L, payload["protection"]["blocks"]["NEMO"].asLong())
            assertEquals(3L, view.daily.getValue(day).blocked)
        }
    }

    @Test
    fun storesAndFiltersBatchViolationsByStageAndActualBlockingEngine() {
        val day = LocalDate.of(2006, 4, 19)
        val calls = mapOf(BlockReason.INTENT_MISMATCH to 1, BlockReason.MISSING_CALL_ID to 1, BlockReason.DUPLICATE_CALL to 1)
        val replies = mapOf(BlockReason.RESULT_ID_ERROR to 1, BlockReason.DUPLICATE_RESULT to 1, BlockReason.NAME_MISMATCH to 1)
        repository.record(day.atTime(8, 0), SecurityFeature.ASSISTANT,
            listOf(StageChecks(SecurityStage.TOOL_CALL, 3, calls, nemo = 3, joint = 0)), null)
        repository.record(day.atTime(9, 0), SecurityFeature.ASSISTANT,
            listOf(StageChecks(SecurityStage.TOOL, 6, replies, nemo = 6, joint = 0)), null)
        for (reason in calls.keys + replies.keys) {
            val stage = if (reason in calls) SecurityStage.TOOL_CALL else SecurityStage.TOOL
            val view = service.overview(1, day, 1, null, stage, reason, null)
            val payload = json.readTree(json.writeValueAsString(SecurityMonitoringResponse.from(view)))
            val local = reason == BlockReason.MISSING_CALL_ID || reason == BlockReason.DUPLICATE_CALL
            assertEquals(1L, view.matching)
            assertEquals(reason, view.events.single().reason)
            assertEquals(if (local) "GOVBIZ" else "NEMO", payload["events"][0]["engine"].asString())
            assertEquals(4L, payload["protection"]["blocks"]["NEMO"].asLong())
            assertEquals(2L, payload["protection"]["blocks"]["GOVBIZ"].asLong())
            assertEquals(0L, view.reasons.getValue(BlockReason.POLICY))
            assertEquals(6L, view.daily.getValue(day).blocked)
        }
    }

    @Test
    fun sumsExplicitJointChecksAndDoesNotReportPartialLegacyTotals() {
        val day = LocalDate.of(2006, 6, 10)
        val at = day.atTime(12, 0)
        val feature = SecurityFeature.ASSISTANT
        val mixed = StageChecks(SecurityStage.TOOL, 4, emptyMap(), nemo = 2, presidio = 2, joint = 1)
        fun overview(days: Int) = service.overview(days, day, 1, null, null, null, null)

        assertEquals(0L, overview(7).jointChecks)
        repository.record(at, feature, listOf(mixed), null)
        repository.record(at.plusMinutes(1), feature, listOf(mixed.copy(joint = 0)), null)
        repository.record(at.minusDays(1), feature,
            listOf(StageChecks(SecurityStage.OUTPUT, 3, emptyMap(), nemo = 2, presidio = 3)), null)
        assertEquals(3L, overview(7).jointChecks)

        repository.record(at.minusDays(10), feature, listOf(mixed.copy(joint = null)), null)
        repository.record(at.minusDays(10).plusMinutes(1), feature, listOf(mixed), null)
        assertEquals(3L, overview(7).jointChecks)
        val month = overview(30)
        assertNull(month.jointChecks)
        assertEquals(10L, month.nemoChecks)
        assertEquals(11L, month.presidioChecks)
    }

    @Test
    fun reviewApiPersistsTheAdministratorsDecisionAndRejectsStaleChanges() {
        val sessions = Mockito.mock(AccountSessionService::class.java)
        Mockito.doReturn(AccountTestHelper.account(id = 47, role = AccountRole.ADMIN))
            .`when`(sessions).requireAccount(null)
        val mvc = MockMvcBuilders.standaloneSetup(SecurityMonitoringController(service))
            .setCustomArgumentResolvers(AdminPrincipalArgumentResolver { sessions }).build()
        val day = LocalDate.of(2004, 1, 15)
        repository.record(day.atTime(12, 0), SecurityFeature.SEARCH,
            listOf(StageChecks(SecurityStage.DOCUMENT, 2, mapOf(BlockReason.INSTRUCTION to 1))), null)
        val path = "/api/v1/admin/ai-security"
        val overview = mvc.perform(get("$path/overview").param("end", day.toString()).param("review", "PENDING"))
            .andExpect(status().isOk).andExpect(jsonPath("$.matching").value(1)).andReturn()
        val eventId = json.readTree(overview.response.contentAsByteArray)["events"][0]["id"].asString()
        val reviews = "$path/events/$eventId/reviews"
        mvc.perform(post(reviews).contentType(MediaType.APPLICATION_JSON)
            .content("""{"expectedVersion":0,"verdict":"FALSE_POSITIVE"}""")).andExpect(status().isNoContent)
        mvc.perform(post(reviews).contentType(MediaType.APPLICATION_JSON)
            .content("""{"expectedVersion":0,"verdict":"CONFIRMED"}""")).andExpect(status().isConflict)
        mvc.perform(get(reviews)).andExpect(status().isOk)
            .andExpect(jsonPath("$[0].verdict").value("FALSE_POSITIVE"))
            .andExpect(jsonPath("$[0].reviewerId").value("47"))
            .andExpect(jsonPath("$[0].version").value(1))
        mvc.perform(get("$path/overview").param("end", day.toString()).param("review", "PENDING"))
            .andExpect(status().isOk).andExpect(jsonPath("$.matching").value(0))
            .andExpect(jsonPath("$.verdicts.FALSE_POSITIVE").value(1)).andExpect(jsonPath("$.daily[6].blocked").value(1))
        for (days in listOf(1, 3, 31)) {
            mvc.perform(get("$path/overview").param("end", day.toString()).param("days", days.toString()))
                .andExpect(status().isOk)
                .andExpect(jsonPath("$.daily.length()").value(days))
                .andExpect(jsonPath("$.daily[0].date").value(day.minusDays(days - 1L).toString()))
                .andExpect(jsonPath("$.daily[${days - 1}].blocked").value(1))
        }
        for (days in listOf(0, 32)) {
            mvc.perform(get("$path/overview").param("days", days.toString())).andExpect(status().isBadRequest)
        }
    }

    @Test
    fun configuredClientRecordsTheResponseOnceAndSerializesTheDashboard() {
        val builder = aiServiceRestClient.mutate()
        val server = MockRestServiceServer.bindTo(builder).build()
        val path = "http://ai.test/internal/v1/gov-agent/decide"
        server.expect(requestTo(path)).andRespond(withStatus(HttpStatus.UNPROCESSABLE_CONTENT)
            .header("X-GovBiz-AI-Security", """[{"stage":"input","checks":1,"nemo":1,"instruction":1}]"""))
        val before = service.overview(7, null, 1, null, null, null, null)
        assertThrows(HttpClientErrorException::class.java) { builder.build().get().uri(path).retrieve().toBodilessEntity() }
        server.verify()
        val after = service.overview(7, null, 1, null, null, null, null)
        assertEquals(before.matching + 1, after.matching)
        val payload = json.readTree(json.writeValueAsString(SecurityMonitoringResponse.from(after)))
        assertEquals(7, payload["daily"].size())
        assertEquals(after.features.getValue(SecurityFeature.GOV_AGENT).checks, payload["features"]["GOV_AGENT"]["checks"].asLong())
        assertEquals("INPUT", payload["events"][0]["stage"].asString())
        assertEquals("NEMO", payload["events"][0]["engine"].asString())
        assertEquals(true, payload["events"][0]["verdict"].isNull)
        assertEquals(true, payload["events"][0]["traceId"].isNull)
    }

    @Test
    fun sharedChecksAcrossResponsesAndDaysRemainAfterBusinessRollback() {
        val date = LocalDate.of(2002, 2, 28)
        val time = date.atStartOfDay()
        val checks = listOf(
            StageChecks(SecurityStage.INPUT, 1, emptyMap()),
            StageChecks(SecurityStage.TOOL, 3, mapOf(BlockReason.CREDENTIAL to 2)),
        )
        val trace = "a".repeat(32)
        TransactionTemplate(transactionManager).executeWithoutResult {
            repository.record(time, SecurityFeature.ASSISTANT, checks, null)
            it.setRollbackOnly()
        }
        repository.record(time.plusHours(3), SecurityFeature.ASSISTANT, checks, trace)
        repository.record(time.minusSeconds(1), SecurityFeature.EVIDENCE, checks, null)
        repository.record(time.plusDays(1), SecurityFeature.GOV_AGENT, checks, null)
        val data = service.overview(7, date, 1, null, null, null, null)
        assertEquals(7, data.daily.size)
        assertEquals(8L, data.daily.getValue(date).checks)
        assertEquals(4L, data.daily.getValue(date).blocked)
        assertEquals(2L, data.daily.getValue(date.minusDays(1)).blocked)
        assertEquals(0L, data.daily.getValue(date.minusDays(2)).checks)
        assertEquals(6L, data.unreviewed)
        assertEquals(6L, data.reasons[BlockReason.CREDENTIAL])
        assertEquals(trace, data.events.first().traceId)
        assertNull(data.events.last().traceId)
        assertEquals(time.plusHours(3), data.lastReceivedAt)
        assertEquals(9L, data.stages.getValue(SecurityStage.TOOL).checks)
        assertEquals(0L, data.features.getValue(SecurityFeature.GOV_AGENT).checks)
    }

    @Test
    fun reviewVersionsAreAppendOnlyAndFilteringDoesNotChangeBlockCounts() {
        val day = LocalDate.of(2003, 4, 5)
        repository.record(day.atTime(14, 10), SecurityFeature.GOV_AGENT,
            listOf(StageChecks(SecurityStage.INPUT, 14, mapOf(BlockReason.INSTRUCTION to 11))), null)
        val data = service.overview(30, day, 1, null, null, null, "PENDING")
        assertEquals(11L, data.matching)
        assertEquals(10, data.events.size)
        val id = data.events.first().id
        repeat(2) { service.review(id, 0, ReviewVerdict.CONFIRMED, 18) }
        assertThrows(SecurityReviewConflict::class.java) {
            service.review(id, 0, ReviewVerdict.FALSE_POSITIVE, 19)
        }
        service.review(id, 1, ReviewVerdict.FALSE_POSITIVE, 19)
        val revised = service.overview(7, day, 1, SecurityFeature.GOV_AGENT, SecurityStage.INPUT,
            BlockReason.INSTRUCTION, "FALSE_POSITIVE")
        assertEquals(11L, revised.daily.getValue(day).blocked)
        assertEquals(10L, revised.unreviewed)
        assertEquals(1L, revised.matching)
        assertEquals(2, revised.events.single().version)
        assertEquals(listOf(19L, 18L), service.history(id).map { it.reviewerId })
        val filter = SecurityEventFilter(day.atStartOfDay(), day.plusDays(1).atStartOfDay(), unreviewed = true)
        assertEquals(10L, repository.count(filter))
        assertEquals(1, service.overview(7, day, 2, null, null, null, null).events.size)
    }
}
