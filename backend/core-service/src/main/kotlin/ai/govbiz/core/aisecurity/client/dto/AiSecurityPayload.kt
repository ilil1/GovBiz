package ai.govbiz.core.aisecurity.client.dto

data class AiSecurityPayload(
    val startedAt: String?,
    val input: Long?,
    val document: Long?,
    val tool: Long?,
    val output: Long?,
    val instruction: Long?,
    val credential: Long?,
    val personal: Long?,
)
