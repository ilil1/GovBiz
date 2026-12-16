package ai.govbiz.core.aisecurity.controller.dto

data class AiSecurityResponse(
    val startedAt: java.time.Instant,
    val input: Long,
    val document: Long,
    val tool: Long,
    val output: Long,
    val instruction: Long,
    val credential: Long,
    val personal: Long,
    val toolCall: Long = 0,
    val policy: Long = 0,
)
