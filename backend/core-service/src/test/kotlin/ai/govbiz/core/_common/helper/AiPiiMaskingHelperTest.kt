package ai.govbiz.core._common.helper

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class AiPiiMaskingHelperTest {
    @Test
    fun requiresBusinessContextInsteadOfRelyingOnTheCheckDigit() {
        assertEquals("1234567891", AiPiiMaskingHelper.mask("1234567891"))
        assertEquals("1234567890", AiPiiMaskingHelper.mask("1234567890"))
        assertEquals("사업자 등록 번호는 [사업자등록번호]입니다.", AiPiiMaskingHelper.mask("사업자 등록 번호는 1234567890입니다."))
        assertEquals("사업자번호: [사업자등록번호]", AiPiiMaskingHelper.mask("사업자번호: 1234567890"))
        assertEquals("사업자 등록 번호 [사업자등록번호]", AiPiiMaskingHelper.mask("사업자 등록 번호 0123456789"))
        assertEquals("[사업자등록번호]이 제 사업자등록번호입니다.", AiPiiMaskingHelper.mask("1234567890이 제 사업자등록번호입니다."))
        assertEquals("BRN [사업자등록번호]", AiPiiMaskingHelper.mask("BRN 1234567890"))
        assertEquals("연락처 [전화번호] 원문 확인", AiPiiMaskingHelper.mask("연락처 0101234567 원문 확인"))
    }

    @Test
    fun usesOnlyThePreviousMessageForAnUnlabelledReply() {
        val prompt = "사업자등록번호를 알려 주세요."
        assertEquals("[사업자등록번호]", AiPiiMaskingHelper.mask("1234567890", previousMessage = prompt))
        assertEquals("[사업자등록번호]입니다.", AiPiiMaskingHelper.mask("1234567891입니다.", previousMessage = prompt))
        assertEquals("1234567891", AiPiiMaskingHelper.mask("1234567891", previousMessage = "[사업자등록번호]"))
        assertEquals("1234567891", AiPiiMaskingHelper.mask("1234567891", previousMessage = "사업자 유형을 알려 주세요."))
        assertEquals("연락처 [전화번호]", AiPiiMaskingHelper.mask("연락처 0101234567", previousMessage = prompt))
    }

    @Test
    fun keepsOrdinaryNumbersEvenWhenTheCheckDigitMatches() {
        val texts = listOf(
            "공고번호 1234567891", "접수 번호가 1234567891입니다.", "주문번호: 1234567891", "과제 ID 1234567891",
            "총 1234567891원", "예산은 1234567891", "PBLN_1234567891", "91234567891", "12345678912",
            "접수 번호 0123456789", "공고 번호가 제1234567891호인 사업은 무엇인가요?", "제1234567891호 공고",
        )
        for (text in texts) {
            assertEquals(text, AiPiiMaskingHelper.mask(text))
            assertEquals(text, AiPiiMaskingHelper.mask(text, previousMessage = "사업자번호는요?"))
        }
    }

    @Test
    fun keepsToolAndReviewMaskingStrict() {
        assertEquals("공고번호 [사업자등록번호]", AiPiiMaskingHelper.mask("공고번호 1234567890", maskAllTenDigits = true))
        assertEquals("[사업자등록번호]", AiPiiMaskingHelper.mask("123-45-67890"))
    }
}
