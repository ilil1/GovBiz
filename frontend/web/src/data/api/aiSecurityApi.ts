import { z } from 'zod'
import { getCoreApiBaseUrl } from './coreApiConfig'
import { coreFetch } from './coreFetch'

const count = z.number().int().nonnegative()
const summary = z.object({
  startedAt: z.iso.datetime({ offset: true }), input: count, document: count, tool: count, output: count,
  instruction: count, credential: count, personal: count,
})

export type SecuritySummary = z.infer<typeof summary>

export async function getSecuritySummary(signal: AbortSignal, onExpired: () => void): Promise<SecuritySummary> {
  const response = await coreFetch(getCoreApiBaseUrl() + '/api/v1/admin/ai-security', {
    credentials: 'include', cache: 'no-store', signal,
  })
  if (response.status === 401 || response.status === 403) onExpired()
  if (!response.ok) throw new Error('AI 보안 통계 조회 실패')
  return summary.parse(await response.json())
}
