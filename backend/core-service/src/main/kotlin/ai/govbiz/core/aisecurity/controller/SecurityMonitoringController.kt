package ai.govbiz.core.aisecurity.controller

import ai.govbiz.core.admin.web.AdminPrincipal
import ai.govbiz.core.aisecurity.controller.dto.SecurityContextResponse
import ai.govbiz.core.aisecurity.controller.dto.SecurityMonitoringResponse
import ai.govbiz.core.aisecurity.controller.dto.SecurityReviewRequest
import ai.govbiz.core.aisecurity.controller.dto.SecurityReviewResponse
import ai.govbiz.core.aisecurity.domain.BlockReason
import ai.govbiz.core.aisecurity.domain.SecurityEventType
import ai.govbiz.core.aisecurity.domain.SecurityFeature
import ai.govbiz.core.aisecurity.domain.SecurityStage
import ai.govbiz.core.aisecurity.domain.SecurityTask
import ai.govbiz.core.aisecurity.service.SecurityEventMissing
import ai.govbiz.core.aisecurity.service.SecurityMonitoringService
import ai.govbiz.core.aisecurity.service.SecurityReviewConflict
import java.time.LocalDate
import org.springframework.http.CacheControl
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.ExceptionHandler
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController

@RestController
@RequestMapping("/api/v1/admin/ai-security")
class SecurityMonitoringController(private val service: SecurityMonitoringService) {
    @GetMapping("/overview")
    fun overview(
        admin: AdminPrincipal,
        @RequestParam(defaultValue = "7") days: Int,
        @RequestParam(required = false) end: LocalDate?,
        @RequestParam(defaultValue = "1") page: Int,
        @RequestParam(required = false) feature: SecurityFeature?,
        @RequestParam(required = false) stage: SecurityStage?,
        @RequestParam(required = false) reason: BlockReason?,
        @RequestParam(required = false) review: String?,
        @RequestParam(defaultValue = "BLOCK") eventType: SecurityEventType,
        @RequestParam(required = false) task: SecurityTask? = null,
    ): ResponseEntity<SecurityMonitoringResponse> {
        val result = service.overview(days, end, page, feature, stage, reason, review, eventType, task)
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(SecurityMonitoringResponse.from(result))
    }

    @GetMapping("/events/{id}/context")
    fun context(admin: AdminPrincipal, @PathVariable id: Long): ResponseEntity<SecurityContextResponse> {
        val context = service.context(id)
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(
            SecurityContextResponse(context.question, context.answer, context.answerState, context.noticeExcerpt),
        )
    }

    @GetMapping("/events/{id}/reviews")
    fun history(admin: AdminPrincipal, @PathVariable id: Long): ResponseEntity<List<SecurityReviewResponse>> =
        ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(service.history(id).map(SecurityReviewResponse::from))

    @PostMapping("/events/{id}/reviews")
    fun review(admin: AdminPrincipal, @PathVariable id: Long, @RequestBody request: SecurityReviewRequest): ResponseEntity<Void> {
        service.review(id, requireNotNull(request.expectedVersion), requireNotNull(request.verdict), admin.account.id)
        return ResponseEntity.noContent().cacheControl(CacheControl.noStore()).build()
    }

    @ExceptionHandler(IllegalArgumentException::class)
    fun invalid(): ResponseEntity<Void> = ResponseEntity.badRequest().cacheControl(CacheControl.noStore()).build()

    @ExceptionHandler(SecurityEventMissing::class)
    fun missing(): ResponseEntity<Void> = ResponseEntity.status(404).cacheControl(CacheControl.noStore()).build()

    @ExceptionHandler(SecurityReviewConflict::class)
    fun conflict(): ResponseEntity<Void> = ResponseEntity.status(409).cacheControl(CacheControl.noStore()).build()
}
