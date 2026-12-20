package ai.govbiz.core.aisecurity.helper

import java.text.Normalizer

/** AI가 보낸 검토용 발췌에만 적용하는 저장 직전 보호. 모델 입력의 탐지·통계에는 관여하지 않는다. */
object ReviewExcerptMaskingHelper {
    private val EMAIL = Regex("""[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}""")
    private val RESIDENT_NUMBER = Regex("""(?<![0-9])[0-9]{6}-?[1-4][0-9]{6}(?![0-9])""")
    private val BUSINESS_NUMBER = Regex("""(?<![0-9])[0-9]{3}-?[0-9]{2}-?[0-9]{5}(?![0-9])""")
    private val PHONE_NUMBER = Regex("""(?<![0-9])0[0-9]{1,2}[-. ]?[0-9]{3,4}[-. ]?[0-9]{4}(?![0-9])""")
    private val LINK = Regex("""https?://\S+""", RegexOption.IGNORE_CASE)

    fun mask(value: String): String = Normalizer.normalize(value, Normalizer.Form.NFKC)
        .replace("\u200B", "").replace("\uFEFF", "")
        .replace(LINK, "[링크·식별자]")
        .replace(EMAIL, "[이메일]")
        .replace(RESIDENT_NUMBER, "[주민등록번호]")
        .replace(BUSINESS_NUMBER, "[사업자등록번호]")
        .replace(PHONE_NUMBER, "[전화번호]")
}
