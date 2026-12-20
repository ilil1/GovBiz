package ai.govbiz.core._common.helper

/**
 * AI Service로 보내기 전에 사용자 문장 속 개인 식별 정보를 가립니다.
 * 의도 분류에는 값이 필요 없고, 모델 요청 본문에 사업자등록번호·전화·이메일·주민등록번호를 남기지 않기 위해서입니다.
 */
object AiPiiMaskingHelper {
    private val EMAIL = Regex("[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}")
    private val RESIDENT_NUMBER = Regex("(?<![0-9])[0-9]{6}-?[1-4][0-9]{6}(?![0-9])")
    private val BUSINESS_OR_PHONE = Regex(
        """(?<![0-9])(?:([0-9]{3}-?[0-9]{2}-?[0-9]{5})|0[0-9]{1,2}[-. ]?[0-9]{3,4}[-. ]?[0-9]{4})(?![0-9])""",
    )
    private const val LABEL_END = """(?:은|는|이|가)?[\s:：=#(\[“"']*"""
    private const val BUSINESS_NUMBER = """(?:사업자\s*(?:등록증?\s*)?번호|(?<![a-z])BRN(?![a-z]))"""
    private val BUSINESS_CONTEXT = Regex(BUSINESS_NUMBER, RegexOption.IGNORE_CASE)
    private val BUSINESS_LABEL = Regex(BUSINESS_NUMBER + LABEL_END + "$", RegexOption.IGNORE_CASE)
    private const val OTHER_NUMBER = """(?:(?:공고|접수|신청|주문|과제|관리|예약|송장|고객|문서|일련|거래|상품)\s*(?:번호|코드|ID)|공고|금액|예산|사업비|지원금|매출액|타임스탬프)"""
    private val OTHER_LABEL = Regex(OTHER_NUMBER + LABEL_END + """(?:제\s*)?$""", RegexOption.IGNORE_CASE)
    private val OTHER_SUFFIX = Regex("""^(?:은|는|이|가)?\s*""" + OTHER_NUMBER, RegexOption.IGNORE_CASE)
    private val PUBLIC_SUFFIX = Regex("""^\s*(?:[만억천]?원(?=$|[^가-힣]|[은을이에의도]|으로|입니|인가|인지|부터|까지)|호\s*공고)""")
    private val CODE_PREFIX = Regex("""[a-zA-Z_][_-]?$""")
    private val PHONE_LABEL = Regex("""(?:연락처|전화|휴대폰|휴대전화)(?:\s*번호)?""" + LABEL_END + "$")

    fun mask(text: String, maskAllTenDigits: Boolean = false, previousMessage: String? = null): String {
        val masked = text
            .replace(EMAIL, "[이메일]")
            .replace(RESIDENT_NUMBER, "[주민등록번호]")
        // 이전 단계에서 치환한 표기 자체가 다음 메시지의 문맥이 되지 않게 한다.
        val businessContext = !maskAllTenDigits && (hasBusinessContext(masked) || hasBusinessContext(previousMessage.orEmpty()))
        return BUSINESS_OR_PHONE.replace(masked) { match ->
            when {
                match.groups[1] == null -> "[전화번호]"
                maskAllTenDigits || '-' in match.value -> "[사업자등록번호]"
                else -> maskTenDigits(masked, match, businessContext)
            }
        }
    }

    private fun hasBusinessContext(text: String) = BUSINESS_CONTEXT.containsMatchIn(text.replace("[사업자등록번호]", ""))

    private fun maskTenDigits(text: String, match: MatchResult, businessContext: Boolean): String {
        val digits = match.value
        val start = match.range.first
        val end = match.range.last + 1
        val before = text.substring(maxOf(0, start - 32), start)
        val after = text.substring(end, minOf(text.length, end + 24))
        if (BUSINESS_LABEL.containsMatchIn(before)) return "[사업자등록번호]"
        if (OTHER_LABEL.containsMatchIn(before) || OTHER_SUFFIX.containsMatchIn(after) || PUBLIC_SUFFIX.containsMatchIn(after)) return digits
        if (digits.startsWith('0') && (!businessContext || PHONE_LABEL.containsMatchIn(before))) return "[전화번호]"
        return if (businessContext && !CODE_PREFIX.containsMatchIn(before)) "[사업자등록번호]" else digits
    }
}
