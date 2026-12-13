package ai.govbiz.core.aisecurity.controller

import ai.govbiz.core.admin.web.AdminPrincipal
import ai.govbiz.core.aisecurity.controller.dto.AiSecurityResponse
import ai.govbiz.core.aisecurity.service.AiSecurityService
import org.springframework.http.CacheControl
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.RestController

@RestController
class AdminAiSecurityController(private val service: AiSecurityService) {
    @GetMapping("/api/v1/admin/ai-security")
    fun summary(admin: AdminPrincipal): ResponseEntity<AiSecurityResponse> =
        ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(service.summary())
}
