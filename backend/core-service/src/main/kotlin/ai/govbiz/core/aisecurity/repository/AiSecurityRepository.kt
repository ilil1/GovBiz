package ai.govbiz.core.aisecurity.repository

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.SecurityEngine
import ai.govbiz.core.aisecurity.domain.SecurityEvent
import ai.govbiz.core.aisecurity.domain.SecurityEventCount
import ai.govbiz.core.aisecurity.domain.SecurityEventFilter
import ai.govbiz.core.aisecurity.domain.SecurityEventType
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityMetric
import ai.govbiz.core.aisecurity.domain.SecurityReview
import ai.govbiz.core.aisecurity.domain.SecurityReviewContext
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.repository.mapper.AiSecurityMapper
import ai.govbiz.core.aisecurity.repository.mapper.SecurityEventDbRow
import ai.govbiz.core.aisecurity.repository.mapper.SecurityMetricDbRow
import ai.govbiz.core.aisecurity.repository.mapper.SecurityReviewDbRow
import ai.govbiz.core.aisecurity.repository.mapper.SecurityTaskDbRow
import java.time.LocalDate
import java.time.LocalDateTime
import org.springframework.stereotype.Repository
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional

@Repository
class AiSecurityRepository(private val mapper: AiSecurityMapper) {
    // 사용자 업무가 차단으로 롤백되더라도 검사 집계와 차단 이력은 함께 남긴다.
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    fun record(
        at: LocalDateTime, feature: SecurityFeature, checks: List<StageChecks>, traceId: String?,
        context: SecurityReviewContext? = null,
    ) {
        mapper.increment(checks.sortedBy { it.stage }.map {
            SecurityMetricDbRow(at.toLocalDate(), feature, it.stage, it.checks.toLong(), at,
                it.nemo.toLong(), it.presidio.toLong(), it.masked.toLong(), it.jointChecks()?.toLong(),
                it.cheezone.toLong(), it.cheezoneMs, it.cheezoneIncomplete.toLong(),
                it.person.toLong(), it.address.toLong(), it.bankAccount.toLong(),
                it.email.toLong(), it.phone.toLong(), it.residentNumber.toLong(), it.businessNumber.toLong())
        })
        val tasks = checks.filter { it.task != null }.groupBy { requireNotNull(it.task) }.toSortedMap()
            .map { (task, rows) -> SecurityTaskDbRow(task, rows.sumOf { it.checks.toLong() }) }
        if (tasks.isNotEmpty()) mapper.incrementTasks(at.toLocalDate(), tasks)
        val events = checks.flatMap { check ->
            check.blocked.flatMap { (reason, count) ->
                List(count) {
                    SecurityEventDbRow(occurredAt = at, feature = feature, stage = check.stage, task = check.task, reason = reason,
                        traceId = traceId, engine = check.engine(reason))
                }
            } + check.detections.map { score ->
                SecurityEventDbRow(occurredAt = at, feature = feature, stage = check.stage, task = check.task,
                    reason = BlockReason.INSTRUCTION, traceId = traceId, engine = SecurityEngine.CHEEZONE,
                    type = SecurityEventType.DETECTION, scoreBps = score,
                    noticeExcerpt = if (check.stage == SecurityStage.DOCUMENT && check.detections.size == 1) {
                        context?.noticeExcerpt
                    } else null)
            }
        }
        if (events.isNotEmpty()) mapper.insertEvents(events, context?.question, context?.answer, context?.answerState)
    }

    fun metrics(from: LocalDate, to: LocalDate) = mapper.metrics(from, to).map {
        SecurityMetric(requireNotNull(it.date), requireNotNull(it.feature), requireNotNull(it.stage),
            it.checks, requireNotNull(it.lastReceivedAt), it.nemo, it.presidio, it.masked, it.joint,
            it.cheezone, it.cheezoneMs, it.cheezoneIncomplete, it.person, it.address, it.bankAccount,
            it.email, it.phone, it.residentNumber, it.businessNumber)
    }

    fun taskChecks(from: LocalDate, to: LocalDate) =
        mapper.taskChecks(from, to).associate { requireNotNull(it.task) to it.checks }

    fun eventCounts(from: LocalDate, to: LocalDate) =
        mapper.eventCounts(from.atStartOfDay(), to.plusDays(1).atStartOfDay()).map {
            SecurityEventCount(requireNotNull(it.date), requireNotNull(it.feature), requireNotNull(it.stage),
                requireNotNull(it.reason), it.verdict, it.count, requireNotNull(it.engine), requireNotNull(it.type), it.task)
        }

    fun count(filter: SecurityEventFilter) = mapper.count(filter)

    fun events(filter: SecurityEventFilter, offset: Long, size: Int) = mapper.events(filter, offset, size).map {
        SecurityEvent(it.id, requireNotNull(it.occurredAt), requireNotNull(it.feature), requireNotNull(it.stage),
            requireNotNull(it.reason), it.traceId, it.version, it.verdict, requireNotNull(it.engine), it.type, it.scoreBps, it.task)
    }

    fun version(id: Long) = mapper.version(id)

    fun context(id: Long, since: LocalDateTime) = mapper.context(id, since)?.let {
        SecurityReviewContext(it.question, it.answer, it.answerState, it.noticeExcerpt)
    }

    fun expireExcerpts(before: LocalDateTime) = mapper.expireExcerpts(before)

    fun history(id: Long) = mapper.history(id).map {
        SecurityReview(it.version, requireNotNull(it.verdict), it.reviewerId, requireNotNull(it.reviewedAt))
    }

    @Transactional
    fun appendReview(id: Long, review: SecurityReview): Boolean {
        if (mapper.advance(id, review.version - 1) != 1) return false
        mapper.insertReview(SecurityReviewDbRow(id, review.version, review.verdict, review.reviewerId, review.reviewedAt))
        return true
    }
}
