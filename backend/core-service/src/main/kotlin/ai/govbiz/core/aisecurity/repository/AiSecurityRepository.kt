package ai.govbiz.core.aisecurity.repository

import ai.govbiz.core.aisecurity.domain.BlockCount
import ai.govbiz.core.aisecurity.domain.SecurityEvent
import ai.govbiz.core.aisecurity.domain.SecurityEventFilter
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityMetric
import ai.govbiz.core.aisecurity.domain.SecurityReview
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.repository.mapper.AiSecurityMapper
import ai.govbiz.core.aisecurity.repository.mapper.SecurityEventDbRow
import ai.govbiz.core.aisecurity.repository.mapper.SecurityMetricDbRow
import ai.govbiz.core.aisecurity.repository.mapper.SecurityReviewDbRow
import java.time.LocalDate
import java.time.LocalDateTime
import org.springframework.stereotype.Repository
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional

@Repository
class AiSecurityRepository(private val mapper: AiSecurityMapper) {
    // 사용자 업무가 차단으로 롤백되더라도 검사 집계와 차단 이력은 함께 남긴다.
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    fun record(at: LocalDateTime, feature: SecurityFeature, checks: List<StageChecks>, traceId: String?) {
        mapper.increment(checks.sortedBy { it.stage }.map {
            SecurityMetricDbRow(at.toLocalDate(), feature, it.stage, it.checks.toLong(), at,
                it.nemo.toLong(), it.presidio.toLong(), it.masked.toLong(), it.jointChecks()?.toLong())
        })
        val events = checks.flatMap { check ->
            check.blocked.flatMap { (reason, count) ->
                List(count) {
                    SecurityEventDbRow(occurredAt = at, feature = feature, stage = check.stage, reason = reason,
                        traceId = traceId, engine = check.engine(reason))
                }
            }
        }
        if (events.isNotEmpty()) mapper.insertEvents(events)
    }

    fun metrics(from: LocalDate, to: LocalDate) = mapper.metrics(from, to).map {
        SecurityMetric(requireNotNull(it.date), requireNotNull(it.feature), requireNotNull(it.stage),
            it.checks, requireNotNull(it.lastReceivedAt), it.nemo, it.presidio, it.masked, it.joint)
    }

    fun blocks(from: LocalDate, to: LocalDate) =
        mapper.blocks(from.atStartOfDay(), to.plusDays(1).atStartOfDay()).map {
            BlockCount(requireNotNull(it.date), requireNotNull(it.feature), requireNotNull(it.stage),
                requireNotNull(it.reason), it.verdict, it.count, requireNotNull(it.engine))
        }

    fun count(filter: SecurityEventFilter) = mapper.count(filter)

    fun events(filter: SecurityEventFilter, offset: Long, size: Int) = mapper.events(filter, offset, size).map {
        SecurityEvent(it.id, requireNotNull(it.occurredAt), requireNotNull(it.feature), requireNotNull(it.stage),
            requireNotNull(it.reason), it.traceId, it.version, it.verdict, requireNotNull(it.engine))
    }

    fun version(id: Long) = mapper.version(id)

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
