package ai.govbiz.core.aisecurity.client.dto

data class AiSecurityCountPayload(
    val stage: String,
    val checks: Int,
    val instruction: Int = 0,
    val credential: Int = 0,
    val personal: Int = 0,
    val policy: Int = 0,
    val nemo: Int = 0,
    val presidio: Int = 0,
    val masked: Int = 0,
    val joint: Int? = null,
)
