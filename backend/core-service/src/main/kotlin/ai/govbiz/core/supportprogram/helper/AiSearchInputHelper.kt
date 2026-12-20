package ai.govbiz.core.supportprogram.helper

import java.security.MessageDigest
import java.util.HexFormat

/** 원문을 응답에 돌려보내지 않고도 마스킹된 질문과 요청의 대응을 확인한다. */
object AiSearchInputHelper {
    fun matches(original: String, received: String?, inputDigest: String?): Boolean {
        if (inputDigest == null) return original == received
        if (received.isNullOrBlank() || received == original) return false
        val bytes = (original + '\u0000' + received).toByteArray(Charsets.UTF_8)
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes)) == inputDigest
    }
}
