package ai.govbiz.core.aisecurity.repository.mapper

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.ReviewVerdict
import ai.govbiz.core.aisecurity.domain.SecurityAnswerState
import ai.govbiz.core.aisecurity.domain.SecurityEngine
import ai.govbiz.core.aisecurity.domain.SecurityEventFilter
import ai.govbiz.core.aisecurity.domain.SecurityEventType
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import java.time.LocalDate
import java.time.LocalDateTime
import org.apache.ibatis.annotations.Mapper
import org.apache.ibatis.annotations.Param

data class SecurityMetricDbRow(
    var date: LocalDate? = null,
    var feature: SecurityFeature? = null,
    var stage: SecurityStage? = null,
    var checks: Long = 0,
    var lastReceivedAt: LocalDateTime? = null,
    var nemo: Long = 0,
    var presidio: Long = 0,
    var masked: Long = 0,
    var joint: Long? = null,
    var cheezone: Long = 0,
    var cheezoneMs: Long = 0,
    var cheezoneIncomplete: Long = 0,
    var person: Long = 0, var address: Long = 0, var bankAccount: Long = 0,
    var email: Long = 0, var phone: Long = 0, var residentNumber: Long = 0, var businessNumber: Long = 0,
)

data class SecurityTaskDbRow(
    var task: SecurityTask? = null,
    var checks: Long = 0,
)

data class SecurityEventCountDbRow(
    var date: LocalDate? = null,
    var feature: SecurityFeature? = null,
    var stage: SecurityStage? = null,
    var reason: BlockReason? = null,
    var task: SecurityTask? = null,
    var verdict: ReviewVerdict? = null,
    var count: Long = 0,
    var engine: SecurityEngine? = null,
    var type: SecurityEventType? = null,
)

data class SecurityEventDbRow(
    var id: Long = 0,
    var occurredAt: LocalDateTime? = null,
    var feature: SecurityFeature? = null,
    var stage: SecurityStage? = null,
    var reason: BlockReason? = null,
    var task: SecurityTask? = null,
    var traceId: String? = null,
    var engine: SecurityEngine? = null,
    var type: SecurityEventType = SecurityEventType.BLOCK,
    var scoreBps: Int? = null,
    var noticeExcerpt: String? = null,
    var version: Int = 0,
    var verdict: ReviewVerdict? = null,
)

data class SecurityContextDbRow(
    var id: Long = 0,
    var question: String? = null,
    var answer: String? = null,
    var answerState: SecurityAnswerState? = null,
    var noticeExcerpt: String? = null,
)

data class SecurityReviewDbRow(
    var eventId: Long = 0,
    var version: Int = 0,
    var verdict: ReviewVerdict? = null,
    var reviewerId: Long = 0,
    var reviewedAt: LocalDateTime? = null,
)

@Mapper
interface AiSecurityMapper {
    fun increment(@Param("rows") rows: List<SecurityMetricDbRow>): Int
    fun incrementTasks(@Param("date") date: LocalDate, @Param("rows") rows: List<SecurityTaskDbRow>): Int
    fun taskChecks(@Param("from") from: LocalDate, @Param("to") to: LocalDate): List<SecurityTaskDbRow>
    fun insertEvents(
        @Param("rows") rows: List<SecurityEventDbRow>,
        @Param("question") question: String?, @Param("answer") answer: String?,
        @Param("answerState") answerState: SecurityAnswerState?,
    ): Int
    fun context(@Param("id") id: Long, @Param("since") since: LocalDateTime): SecurityContextDbRow?
    fun expireExcerpts(@Param("before") before: LocalDateTime): Int
    fun metrics(@Param("from") from: LocalDate, @Param("to") to: LocalDate): List<SecurityMetricDbRow>
    fun eventCounts(@Param("start") start: LocalDateTime, @Param("until") until: LocalDateTime): List<SecurityEventCountDbRow>
    fun events(
        @Param("filter") filter: SecurityEventFilter, @Param("offset") offset: Long, @Param("size") size: Int,
    ): List<SecurityEventDbRow>
    fun count(@Param("filter") filter: SecurityEventFilter): Long
    fun version(@Param("id") id: Long): Int?
    fun advance(@Param("id") id: Long, @Param("version") version: Int): Int
    fun insertReview(row: SecurityReviewDbRow): Int
    fun history(@Param("id") id: Long): List<SecurityReviewDbRow>
}
