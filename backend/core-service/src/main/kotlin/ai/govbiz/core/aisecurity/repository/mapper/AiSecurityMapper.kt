package ai.govbiz.core.aisecurity.repository.mapper

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.ReviewVerdict
import ai.govbiz.core.aisecurity.domain.SecurityEngine
import ai.govbiz.core.aisecurity.domain.SecurityEventFilter
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityStage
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
)

data class SecurityBlockCountDbRow(
    var date: LocalDate? = null,
    var feature: SecurityFeature? = null,
    var stage: SecurityStage? = null,
    var reason: BlockReason? = null,
    var verdict: ReviewVerdict? = null,
    var count: Long = 0,
    var engine: SecurityEngine? = null,
)

data class SecurityEventDbRow(
    var id: Long = 0,
    var occurredAt: LocalDateTime? = null,
    var feature: SecurityFeature? = null,
    var stage: SecurityStage? = null,
    var reason: BlockReason? = null,
    var traceId: String? = null,
    var engine: SecurityEngine? = null,
    var version: Int = 0,
    var verdict: ReviewVerdict? = null,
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
    fun insertEvents(@Param("rows") rows: List<SecurityEventDbRow>): Int
    fun metrics(@Param("from") from: LocalDate, @Param("to") to: LocalDate): List<SecurityMetricDbRow>
    fun blocks(@Param("start") start: LocalDateTime, @Param("until") until: LocalDateTime): List<SecurityBlockCountDbRow>
    fun events(
        @Param("filter") filter: SecurityEventFilter, @Param("offset") offset: Long, @Param("size") size: Int,
    ): List<SecurityEventDbRow>
    fun count(@Param("filter") filter: SecurityEventFilter): Long
    fun version(@Param("id") id: Long): Int?
    fun advance(@Param("id") id: Long, @Param("version") version: Int): Int
    fun insertReview(row: SecurityReviewDbRow): Int
    fun history(@Param("id") id: Long): List<SecurityReviewDbRow>
}
