package ai.govbiz.core._common.ai_config

import ai.govbiz.core._common.helper.buildRestClient
import ai.govbiz.core.aisecurity.client.AiSecurityRecordingInterceptor
import ai.govbiz.core.aiusage.client.AiUsageRecordingInterceptor
import org.springframework.boot.context.properties.EnableConfigurationProperties
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Configuration
import org.springframework.web.client.RestClient

/**
 * 모든 AI 클라이언트가 응답의 보안 검사 통계와 모델 사용량을 각각 수집합니다.
 * 인터셉터 빈이 없는 좁은 테스트 문맥에서는 기록 없이 만듭니다.
 */
@Configuration(proxyBeanMethods = false)
@EnableConfigurationProperties(AiServiceClientProperties::class)
class AiServiceClientConfig(
    private val usageInterceptor: AiUsageRecordingInterceptor?,
    private val securityInterceptor: AiSecurityRecordingInterceptor?,
) {
    @Bean
    fun aiApplicationFormDiscoveryRestClient(restClientBuilder: RestClient.Builder, properties: AiServiceClientProperties): RestClient =
        buildRestClient(recorded(restClientBuilder), properties.baseUrl, properties.connectTimeout, properties.applicationFormDiscoveryReadTimeout)

    @Bean
    fun aiCombinationReviewRestClient(
        restClientBuilder: RestClient.Builder,
        properties: AiServiceClientProperties,
    ): RestClient = buildRestClient(
        recorded(restClientBuilder),
        properties.baseUrl,
        properties.connectTimeout,
        properties.combinationReviewReadTimeout,
    )

    @Bean
    fun aiRankingRestClient(
        restClientBuilder: RestClient.Builder,
        properties: AiServiceClientProperties,
    ): RestClient = buildRestClient(
        recorded(restClientBuilder),
        properties.baseUrl,
        properties.connectTimeout,
        properties.rankingReadTimeout,
    )

    @Bean
    fun aiSemanticSearchRestClient(
        restClientBuilder: RestClient.Builder,
        properties: AiServiceClientProperties,
    ): RestClient = buildRestClient(
        recorded(restClientBuilder),
        properties.baseUrl,
        properties.connectTimeout,
        properties.semanticSearchReadTimeout,
    )

    @Bean
    fun aiServiceRestClient(
        restClientBuilder: RestClient.Builder,
        properties: AiServiceClientProperties,
    ): RestClient = buildRestClient(
        recorded(restClientBuilder),
        properties.baseUrl,
        properties.connectTimeout,
        properties.readTimeout,
    )

    private fun recorded(builder: RestClient.Builder): RestClient.Builder {
        val client = builder.clone()
        usageInterceptor?.let { client.requestInterceptor(it) }
        securityInterceptor?.let { client.requestInterceptor(it) }
        return client
    }
}
