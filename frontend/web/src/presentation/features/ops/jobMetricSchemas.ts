import { z } from 'zod'

const count = z.number().int().nonnegative()
const jobSchema = z.object({
  feature: z.enum(['APPLICATION_DISCOVERY', 'APPLICATION_DOCUMENT', 'COMBINATION_REVIEW']),
  total: count, queued: count, running: count, succeeded: count, failed: count,
  interrupted: count, unknown: count, durationSamples: count,
  averageDurationMs: z.number().finite().nonnegative().nullable(),
}).refine((row) => row.total === row.queued + row.running + row.succeeded + row.failed + row.interrupted + row.unknown
  && row.durationSamples <= row.total && (row.durationSamples > 0 || row.averageDurationMs === null))

export const jobMetricsResponseSchema = z.object({
  from: z.iso.date(), to: z.iso.date(), scope: z.literal('stored-ai-jobs'), features: z.array(jobSchema),
}).refine((value) => new Set(value.features.map((row) => row.feature)).size === value.features.length)
