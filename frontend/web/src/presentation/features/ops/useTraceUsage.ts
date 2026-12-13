import { useEffect, useRef, useState } from 'react'
import { z } from 'zod'
import { createMonitoringRequest } from './monitoringRequest'

const totalsSchema = z.object({
  calls: z.number().int().nonnegative(), inputTokens: z.number().int().nonnegative(), outputTokens: z.number().int().nonnegative(),
  estimatedUsd: z.string().regex(/^\d+(\.\d+)?$/), unpricedCalls: z.number().int().nonnegative(), incompleteUsageCalls: z.number().int().nonnegative(),
})
export type Totals = z.infer<typeof totalsSchema>

type UsageState = { loading?: boolean; data?: Totals; error?: boolean }

export function useTraceUsage(onExpired: () => void, scope: unknown) {
  const [results, setResults] = useState<Record<string, UsageState>>({})
  const pending = useRef(new Map<string, ReturnType<typeof createMonitoringRequest>>())
  useEffect(() => {
    const requests = pending.current
    setResults({})
    return () => {
      requests.forEach((request) => request.cancel())
      requests.clear()
    }
  }, [scope])

  async function load(traceId: string) {
    if (pending.current.has(traceId)) return
    const request = createMonitoringRequest()
    pending.current.set(traceId, request)
    const update = (value: UsageState) => {
      if (request.isActive()) setResults((previous) => ({ ...previous, [traceId]: value }))
    }
    update({ loading: true })
    try {
      const response = await fetch(`/api/v1/admin/ai-costs/traces/${encodeURIComponent(traceId)}`, { credentials: 'same-origin', cache: 'no-store', signal: request.signal })
      if (!request.isActive()) return
      if (response.status === 401 || response.status === 403) { update({}); onExpired(); return }
      if (!response.ok) throw new Error('unavailable')
      update({ data: totalsSchema.parse(await response.json()) })
    } catch {
      update({ error: true })
    } finally {
      if (request.isActive()) pending.current.delete(traceId)
      request.finish()
    }
  }
  return { results, load }
}
