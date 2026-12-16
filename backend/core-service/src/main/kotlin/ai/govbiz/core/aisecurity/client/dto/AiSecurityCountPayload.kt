package ai.govbiz.core.aisecurity.client.dto

data class AiSecurityCountPayload(
    val stage: String,
    val checks: Int,
    val instruction: Int = 0,
    val credential: Int = 0,
    val personal: Int = 0,
)
