package ai.govbiz.core.aisecurity.client.dto

data class AiSecurityReviewPayload(val question: String?, val answer: String?, val noticeExcerpt: String? = null)

data class AiSecurityCountPayload(
    val stage: String,
    val checks: Int,
    val instruction: Int = 0,
    val credential: Int = 0,
    val personal: Int = 0,
    val policy: Int = 0,
    val toolNotAllowed: Int = 0,
    val invalidArgs: Int = 0,
    val intentMismatch: Int = 0,
    val missingCallId: Int = 0,
    val duplicateCallId: Int = 0,
    val resultIdError: Int = 0,
    val duplicateResult: Int = 0,
    val nameMismatch: Int = 0,
    val nemo: Int = 0,
    val presidio: Int = 0,
    val masked: Int = 0,
    val joint: Int? = null,
    val cheezone: Int = 0,
    val cheezoneMs: Long = 0,
    val cheezoneIncomplete: Int = 0,
    val detections: List<Int> = emptyList(),
    val person: Int = 0, val address: Int = 0, val bankAccount: Int = 0,
    val task: String? = null,
    val email: Int = 0, val phone: Int = 0, val residentNumber: Int = 0, val businessNumber: Int = 0,
)
