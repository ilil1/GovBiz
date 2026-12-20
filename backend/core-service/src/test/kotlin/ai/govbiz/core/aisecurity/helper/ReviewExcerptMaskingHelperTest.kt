package ai.govbiz.core.aisecurity.helper

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class ReviewExcerptMaskingHelperTest {
    @Test
    fun protectsReviewStorageEvenWhenAnInternalResponseContainsUnmaskedValues() {
        val snippet = "담당자 [이름] test@example.invalid ０１０-００００-００００ 000000-1000000 12345\u200B67890 https://example.invalid/test"
        val expected = "담당자 [이름] [이메일] [전화번호] [주민등록번호] [사업자등록번호] [링크·식별자]"
        assertEquals(expected, ReviewExcerptMaskingHelper.mask(snippet))
        assertEquals(expected, ReviewExcerptMaskingHelper.mask(expected))
    }
}
