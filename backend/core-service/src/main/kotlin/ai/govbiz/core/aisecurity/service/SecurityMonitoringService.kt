package ai.govbiz.core.aisecurity.service

import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.ReviewVerdict
import ai.govbiz.core.aisecurity.domain.SecurityEngine
import ai.govbiz.core.aisecurity.domain.SecurityEventFilter
import ai.govbiz.core.aisecurity.domain.SecurityEventType
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityReview
import ai.govbiz.core.aisecurity.domain.SecurityReviewContext
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import ai.govbiz.core.aisecurity.domain.StageChecks
import ai.govbiz.core.aisecurity.repository.AiSecurityRepository
import ai.govbiz.core.aisecurity.service.dto.CheezOneResult
import ai.govbiz.core.aisecurity.service.dto.PrivacyResult
import ai.govbiz.core.aisecurity.service.dto.SecurityMonitoringResult
import ai.govbiz.core.aisecurity.service.dto.SecurityTotals
import java.time.Clock
import java.time.LocalDate
import java.time.LocalDateTime
import org.springframework.scheduling.annotation.Scheduled
import org.springframework.stereotype.Service
import org.springframework.transaction.annotation.Transactional

class SecurityEventMissing : RuntimeException()
class SecurityReviewConflict : RuntimeException()

@Service
class SecurityMonitoringService(private val repository: AiSecurityRepository, private val clock: Clock) {
    fun record(feature: SecurityFeature, checks: List<StageChecks>, traceId: String?, context: SecurityReviewContext? = null) {
        require(checks.isNotEmpty() && checks.distinctBy { it.stage to it.task }.size == checks.size)
        require(checks.none { it.task != null } ||
            (feature == SecurityFeature.ASSISTANT && checks.filter { it.stage in setOf(SecurityStage.TOOL_CALL, SecurityStage.TOOL) }
                .all { it.task != null }))
        require(checks.sumOf { it.blocked.values.sumOf(Int::toLong) + it.detections.size } <= 512)
        repository.record(LocalDateTime.now(clock), feature, checks, traceId, context)
    }

    fun context(id: Long) = repository.context(id, LocalDateTime.now(clock).minusDays(RETENTION_DAYS))
        ?: throw SecurityEventMissing()

    @Scheduled(fixedDelayString = "PT1H", initialDelayString = "PT1M")
    fun expireExcerpts() {
        repository.expireExcerpts(LocalDateTime.now(clock).minusDays(RETENTION_DAYS))
    }

    @Transactional(readOnly = true)
    fun overview(
        days: Int, end: LocalDate?, page: Int, feature: SecurityFeature?, stage: SecurityStage?,
        reason: BlockReason?, review: String?,
        eventType: SecurityEventType = SecurityEventType.BLOCK, task: SecurityTask? = null,
    ): SecurityMonitoringResult {
        val today = LocalDate.now(clock)
        val to = end ?: today
        require(days in 1..31 && page > 0 && !to.isAfter(today) && to.year >= 1001)
        val from = to.minusDays(days - 1L)
        val filter = SecurityEventFilter(
            from.atStartOfDay(), to.plusDays(1).atStartOfDay(), feature, stage, reason,
            review == "PENDING", review?.takeUnless { it == "PENDING" }?.let(ReviewVerdict::valueOf),
            eventType, task,
        )
        // 지표 전체와 필터가 적용되는 이력 목록은 동일한 DB 스냅샷에서 읽는다.
        val metrics = repository.metrics(from, to)
        val (blocks, detections) = repository.eventCounts(from, to).partition { it.type == SecurityEventType.BLOCK }
        // 일부만 집계된 값을 조회 기간 전체의 공동 검사 수로 표시하지 않는다.
        val jointChecks = metrics.mapNotNull { it.joint }.takeIf { it.size == metrics.size }?.sum()
        val daily = (0 until days).associate { index ->
            val date = from.plusDays(index.toLong())
            date to SecurityTotals(
                metrics.filter { it.date == date }.sumOf { it.checks },
                blocks.filter { it.date == date }.sumOf { it.count },
            )
        }
        val stages = SecurityStage.entries.associateWith { key ->
            SecurityTotals(metrics.filter { it.stage == key }.sumOf { it.checks }, blocks.filter { it.stage == key }.sumOf { it.count })
        }
        val features = SecurityFeature.entries.associateWith { key ->
            SecurityTotals(metrics.filter { it.feature == key }.sumOf { it.checks }, blocks.filter { it.feature == key }.sumOf { it.count })
        }
        val taskChecks = repository.taskChecks(from, to)
        val total = repository.count(filter)
        val currentPage = page.coerceAtMost(((total - 1).coerceAtLeast(0) / PAGE_SIZE + 1).coerceAtMost(Int.MAX_VALUE.toLong()).toInt())
        return SecurityMonitoringResult(
            daily, stages, features,
            BlockReason.entries.associateWith { key -> blocks.filter { it.reason == key }.sumOf { it.count } },
            ReviewVerdict.entries.associateWith { key -> blocks.filter { it.verdict == key }.sumOf { it.count } },
            blocks.filter { it.verdict == null }.sumOf { it.count }, metrics.maxOfOrNull { it.lastReceivedAt },
            repository.events(filter, (currentPage - 1L) * PAGE_SIZE, PAGE_SIZE), total, currentPage, PAGE_SIZE,
            metrics.sumOf { it.nemo }, metrics.sumOf { it.presidio }, jointChecks, metrics.sumOf { it.masked },
            SecurityEngine.entries.filterNot { it == SecurityEngine.CHEEZONE }
                .associateWith { engine -> blocks.filter { it.engine == engine }.sumOf { it.count } },
            CheezOneResult(
                metrics.sumOf { it.cheezone }, metrics.sumOf { it.cheezoneMs }, metrics.sumOf { it.cheezoneIncomplete },
                detections.sumOf { it.count }, detections.filter { it.verdict == null }.sumOf { it.count },
                ReviewVerdict.entries.associateWith { key -> detections.filter { it.verdict == key }.sumOf { it.count } },
            ),
            PrivacyResult(
                metrics.filter { it.stage == SecurityStage.INPUT }.sumOf { it.masked },
                metrics.sumOf { it.person }, metrics.sumOf { it.address }, metrics.sumOf { it.bankAccount },
                metrics.sumOf { it.email }, metrics.sumOf { it.phone }, metrics.sumOf { it.residentNumber }, metrics.sumOf { it.businessNumber },
            ),
            SecurityTask.entries.associateWith { key ->
                SecurityTotals(taskChecks[key] ?: 0, blocks.filter { it.task == key }.sumOf { it.count })
            },
        )
    }

    fun history(id: Long): List<SecurityReview> {
        if (repository.version(id) == null) throw SecurityEventMissing()
        return repository.history(id)
    }

    fun review(id: Long, expectedVersion: Int, verdict: ReviewVerdict, reviewerId: Long) {
        require(expectedVersion in 0 until Int.MAX_VALUE)
        val review = SecurityReview(expectedVersion + 1, verdict, reviewerId, LocalDateTime.now(clock))
        if (repository.appendReview(id, review)) return
        val current = history(id).firstOrNull()
        if (current?.version != review.version || current.reviewerId != reviewerId || current.verdict != verdict) {
            throw SecurityReviewConflict()
        }
    }

    private companion object {
        const val PAGE_SIZE = 10
        const val RETENTION_DAYS = 30L
    }
}
