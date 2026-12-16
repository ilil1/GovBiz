import { z } from 'zod'

const base = '/api/v1/ops'
const productionDecisionSchema = z.enum(['yes', 'no', 'unknown'])
const productionAnswerStatusSchema = z.enum(['ANSWERED', 'INSUFFICIENT_EVIDENCE'])
const productionReviewSchema = z.object({
  id: z.uuid(), verdict: z.enum(['acceptable', 'issue', 'unassessable']),
  grounded: productionDecisionSchema, relevant: productionDecisionSchema, complete: productionDecisionSchema,
  note: z.string(), reference_answer: z.string(), expected_status: productionAnswerStatusSchema.nullable(),
  expected_citation_ids: z.array(z.string()), reviewer: z.string(), created_at: z.iso.datetime({ offset: true }),
}).refine((value) => value.verdict === ([value.grounded, value.relevant, value.complete].includes('no') ? 'issue'
  : [value.grounded, value.relevant, value.complete].every((decision) => decision === 'yes') ? 'acceptable' : 'unassessable'))
export const productionScopes = ['support-program-evidence-answer', 'assistant-agent', 'support-program-search', 'application-document-generation', 'combination-review'] as const
const productionScopeSchema = z.enum(productionScopes)
export type ProductionScope = z.infer<typeof productionScopeSchema>
const productionCriteriaSchema = z.array(z.object({ key: z.enum(['grounded', 'relevant', 'complete']), label: z.string().min(1), description: z.string().min(1) })).length(3)
  .refine((values) => new Set(values.map((value) => value.key)).size === 3)
const evidenceCriteria = [
  { key: 'grounded' as const, label: '근거 일치', description: '답변의 주장이 저장된 근거에 의해 뒷받침됩니까?' },
  { key: 'relevant' as const, label: '질문 관련성', description: '질문에 필요한 내용을 답했습니까?' },
  { key: 'complete' as const, label: '중요 조건 포함', description: '지원 자격·제한 등 중요한 조건을 빠뜨리지 않았습니까?' },
]
const productionSampleBaseSchema = z.object({
  id: z.uuid(), captured_at: z.iso.datetime({ offset: true }), source_document_id: z.string(), sample_rate_bps: z.number().int().min(0).max(10000),
  checks_status: z.enum(['pending', 'checked', 'error']), check_codes: z.array(z.string()), review_version: z.number().int().nonnegative(),
  review: productionReviewSchema.nullable(), regression_candidate_id: z.uuid().nullable(),
})
const evidenceSampleSchema = productionSampleBaseSchema.extend({
  scope: z.literal('support-program-evidence-answer').default('support-program-evidence-answer'),
  review_criteria: productionCriteriaSchema.default(evidenceCriteria), regression_supported: z.literal(true).default(true),
})
const featureSampleSchema = productionSampleBaseSchema.extend({
  scope: z.enum(['assistant-agent', 'support-program-search', 'application-document-generation', 'combination-review']),
  review_criteria: productionCriteriaSchema, regression_supported: z.literal(false), regression_candidate_id: z.null(),
})
const productionSampleSchema = z.union([evidenceSampleSchema, featureSampleSchema])
const productionQualitySchema = z.object({
  scope: z.union([z.literal('all'), productionScopeSchema]), enabled: z.boolean(), retention_days: z.number().int().positive(), daily_limit: z.number().int().positive(),
  summary: z.object({ stored: z.number().int().nonnegative(), checked: z.number().int().nonnegative(), pending: z.number().int().nonnegative(), reviewed: z.number().int().nonnegative(), issues: z.number().int().nonnegative(), unassessable: z.number().int().nonnegative() }),
  days: z.array(z.object({ date: z.iso.date(), samples: z.number().int().nonnegative(), reviewed: z.number().int().nonnegative(), acceptable: z.number().int().nonnegative(), issues: z.number().int().nonnegative(), unassessable: z.number().int().nonnegative() })
    .refine((value) => value.reviewed <= value.samples && value.reviewed === value.acceptable + value.issues + value.unassessable)),
  results: z.array(productionSampleSchema), count: z.number().int().nonnegative(), next: z.boolean(), page: z.number().int().positive(),
}).refine((value) => value.scope === 'all' || value.results.every((sample) => sample.scope === value.scope))
const productionDetailFields = {
  material_sha256: z.string().regex(/^[a-f0-9]{64}$/), redacted: z.boolean(),
  trace_id: z.string().regex(/^[a-f0-9]{32}$/).nullable().default(null),
  trace_url: z.url().refine((value) => /^https?:\/\//.test(value)).nullable(), release: z.string().nullable(),
  review_history: z.array(productionReviewSchema).default([]),
}
const productionDetailSchema = z.union([
  evidenceSampleSchema.extend({
    ...productionDetailFields,
    material: z.object({ question: z.string(), chunks: z.array(z.object({ id: z.string(), document_id: z.string(), order: z.number().int().nonnegative(), text: z.string() })), answer: z.string(), answer_status: productionAnswerStatusSchema, citation_chunk_ids: z.array(z.string()) }),
  }),
  featureSampleSchema.extend({
    ...productionDetailFields,
    material: z.object({ question: z.string(), contexts: z.array(z.object({ id: z.string(), label: z.string(), text: z.string() })), output: z.string(), output_status: z.enum(['COMPLETED', 'NO_RESULTS', 'INSUFFICIENT_EVIDENCE']), context_truncated: z.boolean(), output_truncated: z.boolean() }),
  }),
])
export type ProductionQuality = z.infer<typeof productionQualitySchema>
export type ProductionSample = z.infer<typeof productionDetailSchema>
export type ProductionReviewInput = Pick<NonNullable<ProductionSample['review']>, 'grounded' | 'relevant' | 'complete' | 'note' | 'reference_answer' | 'expected_status' | 'expected_citation_ids'> & { request_id: string; version: number; material_sha256: string }
const dashboardMetricsSchema = z.object({ status: z.number().min(0).max(1).nullable(), citation: z.number().min(0).max(1).nullable(), faithfulness: z.number().min(0).max(1).nullable().default(null), relevancy: z.number().min(0).max(1).nullable().default(null), latency: z.number().nonnegative().nullable(), input_tokens: z.number().nonnegative().nullable(), output_tokens: z.number().nonnegative().nullable() })
const dashboardSamplesSchema = z.object({ status: z.number().int().nonnegative().nullable(), citation: z.number().int().nonnegative().nullable(), faithfulness: z.number().int().nonnegative().nullable().default(null), relevancy: z.number().int().nonnegative().nullable().default(null), latency: z.number().int().nonnegative().nullable(), input_tokens: z.number().int().nonnegative().nullable(), output_tokens: z.number().int().nonnegative().nullable() })
const dashboardCoverageSchema = z.object({ status: z.string().nullable(), citation: z.string().nullable(), faithfulness: z.string().nullable().default(null), relevancy: z.string().nullable().default(null), latency: z.string().nullable(), input_tokens: z.string().nullable(), output_tokens: z.string().nullable() })
const dashboardSchema = z.object({
  as_of: z.iso.datetime({ offset: true }), configured_model: z.string(),
  // 이전 Ops 응답도 읽되, 서버가 알리지 않은 실행 모델을 임의로 추가하지 않는다.
  allowed_models: z.array(z.string().min(1)).default([]),
  window: z.object({ limit: z.number().int().positive(), loaded: z.number().int().nonnegative(), total: z.number().int().nonnegative(), truncated: z.boolean() }),
  states: z.object({ completed: z.number().int().nonnegative(), failed: z.number().int().nonnegative(), active: z.number().int().nonnegative(), cancelled: z.number().int().nonnegative() }),
  excluded: z.object({ replay: z.number().int().nonnegative(), incomplete: z.number().int().nonnegative(), unverifiable: z.number().int().nonnegative(), duplicate: z.number().int().nonnegative() }),
  series: z.array(z.object({
    id: z.string(), dataset_id: z.string(), dataset_label: z.string(), model: z.string(),
    scope: z.literal('fixed-answer-context-only'),
    fixture_sha256: z.string(), evaluator_version: z.string(), case_ids: z.array(z.string()).min(1),
    points: z.array(z.object({
      run_id: z.uuid(), source_run_id: z.uuid().nullable(), mode: z.enum(['live', 'recovery', 'judge']),
      measured_at: z.iso.datetime({ offset: true }), evaluated_at: z.iso.datetime({ offset: true }), prompt_sha256: z.string().nullable(),
      generation_config_sha256: z.string().regex(/^[a-f0-9]{64}$/).nullable().default(null),
      values: dashboardMetricsSchema, samples: dashboardSamplesSchema, coverage: dashboardCoverageSchema,
    })).min(1),
  })),
})
export type PerformanceDashboard = z.infer<typeof dashboardSchema>
export type PerformanceSeries = PerformanceDashboard['series'][number]
export type PerformancePoint = PerformanceSeries['points'][number]
const dashboardReviewStatusSchema = z.object({
  run_id: z.uuid(), checked_at: z.iso.datetime({ offset: true }),
  review: z.object({
    cases: z.object({ total: z.number().int().positive(), suitable: z.number().int().nonnegative(), unsuitable: z.number().int().nonnegative(), deferred: z.number().int().nonnegative(), unreviewed: z.number().int().nonnegative(), stale: z.number().int().nonnegative() })
      .refine((value) => value.total === value.suitable + value.unsuitable + value.deferred + value.unreviewed + value.stale),
    reference_approved: z.boolean(), reference_review_required: z.boolean().optional(),
    compatible_prior_pass: z.boolean().optional(), approval: z.enum(['approved', 'pending', 'not_required']),
    quality: z.enum(['PASS', 'FAIL', 'NEEDS_REVIEW', 'NOT_EVALUATED', 'STALE', 'UNAVAILABLE']),
  }),
  baseline: z.object({ status: z.enum(['active', 'needs_review', 'none', 'unavailable']), run_id: z.uuid().nullable(), version: z.number().int().nonnegative() })
    .refine((value) => value.status === 'none' ? value.run_id === null : value.run_id !== null),
})
export type DashboardReviewStatus = z.infer<typeof dashboardReviewStatusSchema>
const scheduleSettingsChangeSchema = z.object({
  request_id: z.uuid(), revision: z.number().int().positive(), enabled: z.boolean(), previous_enabled: z.boolean(),
  actor: z.string().min(1), reason: z.string().max(500), created_at: z.iso.datetime({ offset: true }),
})
const scheduleSettingsSchema = z.object({
  enabled: z.boolean(), revision: z.number().int().nonnegative(), source: z.enum(['environment', 'admin']),
  live_enabled: z.boolean(), changes: z.array(scheduleSettingsChangeSchema),
}).refine((value) => (value.source === 'environment' ? value.revision === 0 : value.revision > 0)
  && value.changes.every((change) => change.revision <= value.revision))
export type ScheduleSettings = z.infer<typeof scheduleSettingsSchema>
export type ScheduleSettingsInput = { request_id: string; expected_revision: number; enabled: boolean; reason: string }
const scheduleUsageSchema = z.object({ calls: z.number().int().positive(), input_tokens: z.number().int().positive(), output_tokens: z.number().int().positive() })
const promptSnapshotSchema = z.object({ id: z.string(), name: z.string(), text: z.string(), sha256: z.string().regex(/^[a-f0-9]{64}$/), version: z.number().int().positive().optional() })
const promptSchema = promptSnapshotSchema.extend({
  created_at: z.string(), source: z.enum(['langfuse', 'legacy']),
}).refine((prompt) => prompt.source === 'langfuse' ? prompt.version !== undefined : prompt.version === undefined)
export type EvaluationPrompt = z.infer<typeof promptSchema>
const liveConfigSchema = z.object({
  experiment: z.object({ judge_model: z.string(), before_id: z.string().nullable() }).optional(),
  faithfulness_enabled: z.literal(true).optional(), faithfulness_version: z.literal('4.3.7').optional(),
  answer_relevancy_enabled: z.literal(true).optional(), answer_relevancy_version: z.literal('4.3.7').optional(),
  prompt: promptSnapshotSchema.optional(),
  document_vectors: z.record(z.string(), z.object({
    key: z.string().regex(/^[a-f0-9]{64}$/), sha256: z.string().regex(/^[a-f0-9]{64}$/).nullable(), source_case_id: z.string(),
  })).optional(),
  max_input_tokens: z.number().int().positive().optional(),
  embedding_model: z.string().optional(), embedding_dimensions: z.number().int().positive().optional(),
  source_mode: z.literal('fixed-source-and-chunks').optional(),
  max_total_input_tokens: z.number().int().positive().optional(), max_total_output_tokens: z.number().int().positive().optional(),
  model: z.string(), fixture_sha256: z.string(), max_model_calls: z.number().int().positive(), max_output_tokens: z.number().int().positive(),
})
export const supportsMandatoryEvaluation = (config: z.infer<typeof liveConfigSchema>, expectedCalls?: number) =>
  config.faithfulness_enabled === true && config.faithfulness_version === '4.3.7'
  && config.answer_relevancy_enabled === true && config.answer_relevancy_version === '4.3.7'
  && (expectedCalls === undefined || config.max_model_calls === expectedCalls)

const sessionSchema = z.object({
  user: z.object({ id: z.string(), username: z.string() }).nullable(),
  csrf_token: z.string(),
  live_enabled: z.boolean(),
  search_traces_url: z.url().refine((value) => /^https?:\/\//.test(value)).nullable().default(null),
})
const evaluationCatalogSchema = z.object({
  datasets: z.array(z.object({
    id: z.string(), label: z.string(), case_ids: z.array(z.string()).min(1),
    selection_guide: z.object({
      category: z.enum(['quality', 'development', 'historical']),
      title: z.string().min(1), purpose: z.string().min(1), material: z.string().min(1), limitations: z.string().min(1),
    }).nullish(),
    evaluation_scope: z.string().nullable().default(null),
    captures: z.array(z.object({ id: z.string(), label: z.string() })).min(1),
    baseline: z.object({ id: z.string(), label: z.string(), version: z.number().int().nonnegative() }).nullable(),
    fixture: z.string(), live_config: liveConfigSchema.nullable(),
    unavailable_reason: z.string().min(1).nullable().optional(),
    live_options: z.array(z.object({ live_config: liveConfigSchema, execution_profile: z.string().regex(/^[a-f0-9]{64}$/) }))
      .refine((options) => new Set(options.map((option) => option.live_config.model)).size === options.length).optional(),
    faithfulness_options: z.array(z.object({ live_config: liveConfigSchema, execution_profile: z.string().regex(/^[a-f0-9]{64}$/) }))
      .refine((options) => new Set(options.map((option) => option.live_config.model)).size === options.length
        && options.every((option) => option.live_config.faithfulness_enabled === true && option.live_config.faithfulness_version === '4.3.7')).optional(),
    execution_profiles: z.object({ replay: z.string().regex(/^[a-f0-9]{64}$/), live: z.string().regex(/^[a-f0-9]{64}$/).nullable() }),
  })),
})
const datasetAnswerSchema = z.object({ text: z.string(), status: z.enum(['ANSWERED', 'INSUFFICIENT_EVIDENCE']), citation_orders: z.array(z.number().int().nonnegative()) })
const managedDatasetContentSchema = z.object({
  title: z.string(), description: z.string(),
  documents: z.array(z.object({ id: z.string(), title: z.string(), source_url: z.string(), chunks: z.array(z.string()).max(5) })).max(3),
  cases: z.array(z.object({ id: z.string(), document_id: z.string(), question: z.string(), expected_status: z.enum(['ANSWERED', 'INSUFFICIENT_EVIDENCE']),
    expected_citation_orders: z.array(z.number().int().nonnegative()), reference_facts: z.array(z.string()), forbidden_claims: z.array(z.string()), answer: datasetAnswerSchema.nullable(),
  })).max(12),
})
const managedDatasetSchema = z.object({
  id: z.uuid(), version: z.number().int().positive(), archived: z.boolean(), content: managedDatasetContentSchema,
  created_at: z.string(), updated_at: z.string(),
  revisions: z.array(z.object({ id: z.string(), number: z.number().int().positive(), created_at: z.string(), label: z.string() })),
})
export type ManagedDatasetContent = z.infer<typeof managedDatasetContentSchema>
export type ManagedDataset = z.infer<typeof managedDatasetSchema>
export type ManagedDatasetWrite = { request_id: string; expected_version: number; content: ManagedDatasetContent }
export type ManagedDatasetAction = { request_id: string; expected_version: number }
const regressionCandidateSchema = z.object({
  id: z.uuid(), sample_id: z.uuid(), captured_at: z.string(), expires_at: z.string(), source_document_id: z.string().nullable(),
  question: z.string(), reference_answer: z.string(), expected_status: z.enum(['ANSWERED', 'INSUFFICIENT_EVIDENCE']),
  chunks: z.array(z.object({ id: z.string(), order: z.number().int().nonnegative(), text: z.string() })),
  expected_citation_ids: z.array(z.string()), imported_dataset_id: z.uuid().nullable(),
})
export type DatasetRegressionCandidate = z.infer<typeof regressionCandidateSchema>
const externalUrl = z.url().refine((value) => /^https?:\/\//.test(value)).nullable()
const executionSchema = z.object({
  run_id: z.string(), model: z.string(), prompt_sha256: z.string().nullable(), runner_sha256: z.string().nullable(),
  capture_sha256: z.string(), started_at: z.string().nullable(), source_case_ids: z.array(z.string()),
  faithfulness_judge_sha256: z.string().regex(/^[a-f0-9]{64}$/).nullable().optional(),
  answer_relevancy_judge_sha256: z.string().regex(/^[a-f0-9]{64}$/).nullable().optional(),
})
const observationSchema = z.object({ outcome: z.enum(['success', 'error', 'missing']), status_match: z.number().nullable(), citation_recall: z.number().nullable(), semantic_faithfulness: z.number().min(0).max(1).nullable().optional(), semantic_faithfulness_reasons: z.array(z.string().max(2000)).optional(), semantic_answer_relevancy: z.number().min(0).max(1).nullable().optional(), semantic_answer_relevancy_reasons: z.array(z.string().max(2000)).optional() })
const fixedComparisonSchema = z.object({
  scope: z.string().nullable().default(null),
  retrieval_evaluated: z.boolean().nullable().default(null),
  schema_version: z.literal(2), comparison: z.enum(['self-replay', 'candidate-reference']), case_ids: z.array(z.string()),
  candidate_execution: executionSchema, reference_execution: executionSchema,
  metrics: z.array(z.object({
    key: z.enum(['statusAccuracy', 'referenceCitationRecall', 'failureRate', 'missingRate', 'meanLatencyMs', 'meanInputTokens', 'meanOutputTokens', 'semanticFaithfulness', 'semanticAnswerRelevancy']),
    reference: z.number().nullable(), candidate: z.number().nullable(), delta: z.number().nullable(),
  })),
  cases: z.array(z.object({ case_id: z.string(), reference: observationSchema, candidate: observationSchema })),
})
const comparisonSchema = fixedComparisonSchema
const runSchema = z.object({
  is_scheduled: z.boolean().optional(),
  evaluation_scope: z.string().nullable().default(null),
  can_cancel: z.boolean().default(false),
  cancel_requested_at: z.string().nullable().default(null),
  cancel_requested_by: z.string().nullable().default(null),
  execution_profile: z.string().nullable().default(null),
  execution_spec_sha256: z.string().nullable().default(null),
  execution_spec: z.object({
    dataset: z.object({ case_ids: z.array(z.string()), fixture_sha256: z.string() }),
    evaluation: z.object({ sha256: z.string() }),
    generation: z.object({ prompt_sha256: z.string(), prompt: promptSnapshotSchema.optional() }).nullable(),
  }).nullable().default(null),
  id: z.uuid(), dataset_id: z.string(), dataset_label: z.string(), requested_by: z.string(), requested_by_id: z.string(), can_retry: z.boolean(),
  baseline_version: z.number().int().positive().nullable().default(null),
  candidate_capture_id: z.string(), reference_capture_id: z.string(), candidate_label: z.string(), reference_label: z.string(),
  comparison: comparisonSchema.nullable(),
  execution_mode: z.enum(['replay', 'live', 'recovery', 'judge']), live_config: liveConfigSchema.nullable(),
  source_run_id: z.uuid().nullable().default(null),
  recovery_kind: z.enum(['recovery', 'reassessment', 'judge']).nullable().default(null),
  source_evaluator_version: z.string().nullable().default(null),
  source_approved_evaluator_version: z.string().nullable().default(null),
  postprocessing: z.object({
    attempts: z.array(z.object({ id: z.uuid(), status: z.string(), status_label: z.string(), recovery_kind: z.enum(['recovery', 'reassessment', 'judge']).nullable().default(null) })),
  }).nullable().default(null),
  status: z.enum(['REQUESTED', 'QUEUED', 'RUNNING', 'CANCELLING', 'COMPLETED', 'FAILED', 'CANCELLED', 'CRASHED', 'RESULT_ERROR']),
  status_label: z.string(), created_at: z.string(), started_at: z.string().nullable(),
  finished_at: z.string().nullable(), synced_at: z.string().nullable(),
  sync_attempted_at: z.string().nullable().default(null), status_stale: z.boolean().default(false),
  error_code: z.string(), error_message: z.string(),
  summary: z.object({
    caseCount: z.number().optional(), observedCaseCount: z.number().optional(),
    statusAccuracy: z.number().nullable().optional(), referenceCitationRecall: z.number().nullable().optional(),
    semanticFaithfulness: z.number().nullable().optional(), semanticAnswerRelevancy: z.number().min(0).max(1).nullable().optional(),
  }),
  model_api_calls: z.number().nullable(), evaluation_run_id: z.string().nullable(),
  trace_links: z.array(z.object({ case_id: z.string(), url: z.url().refine((value) => /^https?:\/\//.test(value)) })),
  prefect_flow_run_id: z.uuid().nullable(), prefect_url: externalUrl, langfuse_url: externalUrl,
  report_url: z.string().regex(/^\/api\/v1\/ops\/evaluations\/[a-f0-9-]+\/report$/).nullable(),
})
const pageSchema = z.object({ count: z.number(), next: z.string().nullable(), previous: z.string().nullable(), results: z.array(runSchema) })
const budgetAmountsSchema = z.object({ input_tokens: z.number().int().nonnegative().nullable().optional(), calls: z.number().int().nonnegative(), output_tokens: z.number().int().nonnegative() })
const budgetBreakdownSchema = z.object({
  legacy_calls: z.number().int().nonnegative().optional(),
  legacy_input_tokens: z.number().int().nonnegative().optional(),
  legacy_output_tokens: z.number().int().nonnegative().optional(),
  unknown_input_tokens: z.number().int().optional(), unapproved_input_tokens: z.number().int().optional(),
  pending_release_input_tokens: z.number().int().optional(), allocated_input_tokens: z.number().int().optional(),
  unbounded_input_calls: z.number().int().nonnegative().optional(), unbounded_input_reservations: z.number().int().nonnegative().optional(),
  settled_calls: z.number().int(), confirmed_input_tokens: z.number().int(), confirmed_output_tokens: z.number().int(),
  unknown_calls: z.number().int(), unknown_output_tokens: z.number().int(),
  unapproved_calls: z.number().int(), unapproved_output_tokens: z.number().int(),
  pending_release_output_tokens: z.number().int(), allocated_calls: z.number().int(), allocated_output_tokens: z.number().int(),
}).refine((data) => [data.legacy_calls, data.legacy_input_tokens, data.legacy_output_tokens].every((value) => value === undefined)
  || [data.legacy_calls, data.legacy_input_tokens, data.legacy_output_tokens].every((value) => value !== undefined))
const budgetChangeSchema = z.object({
  request_id: z.uuid(), actor: z.string(), source: z.enum(['CLI', 'CORE_ADMIN']), reason: z.string(),
  previous_limits: budgetAmountsSchema.nullable(), limits: budgetAmountsSchema, created_at: z.string(),
})
const budgetSummarySchema = z.object({
  limits_revision: z.string().regex(/^[a-f0-9]{64}$/).optional(),
  input_state: z.enum(['enforced', 'unconfigured', 'legacy_unknown']).optional(),
  state: z.enum(['consistent', 'inconsistent', 'unconfigured']),
  limits: budgetAmountsSchema.nullable(), allocated: budgetAmountsSchema.nullable(), remaining: budgetAmountsSchema.nullable(),
  breakdown: budgetBreakdownSchema.nullable(), reservation_count: z.number().int().nonnegative(),
  legacy_live_run_count: z.number().int().nonnegative(), change_count: z.number().int().nonnegative(),
  legacy_accounted_run_count: z.number().int().nonnegative().optional(),
  recent_changes: z.array(budgetChangeSchema),
})
const budgetReservationSchema = z.object({
  max_input_tokens: z.number().int().positive().nullable().optional(),
  reserved_input_tokens: z.number().int().nonnegative().nullable().optional(),
  reserved_output_tokens: z.number().int().nonnegative().optional(),
  run_id: z.uuid(), dataset_id: z.string(), created_at: z.string(), closed_at: z.string().nullable(),
  max_calls: z.number().int().positive(), max_output_tokens: z.number().int().nonnegative(), breakdown: budgetBreakdownSchema,
})
const budgetPageSchema = z.object({
  as_of: z.string(), summary: budgetSummarySchema,
  count: z.number().int().nonnegative(), next: z.string().nullable(), previous: z.string().nullable(), results: z.array(budgetReservationSchema),
})
const cleanupAmountsSchema = z.object({
  global_input_tokens: z.number().int().nonnegative().optional(), reservation_input_tokens: z.number().int().nonnegative().optional(),
  global_calls: z.number().int().nonnegative(), global_output_tokens: z.number().int().nonnegative(),
  reservation_calls: z.number().int().nonnegative(), reservation_output_tokens: z.number().int().nonnegative(),
})
const inputDeltaMatches = (before: z.infer<typeof cleanupAmountsSchema>, after: z.infer<typeof cleanupAmountsSchema>) => {
  const values = [before.global_input_tokens, after.global_input_tokens, before.reservation_input_tokens, after.reservation_input_tokens]
  return values.every((value) => value === undefined) || values.every((value) => value !== undefined)
    && before.global_input_tokens! - after.global_input_tokens! === before.reservation_input_tokens! - after.reservation_input_tokens!
}
const budgetCleanupSchema = z.object({
  request_id: z.uuid(), actor: z.string(), source: z.literal('CLI'), reason: z.string(), created_at: z.string(),
  evidence: z.object({
    source: z.literal('PREFECT'), flow_id: z.uuid(), run_id: z.uuid(), spec_sha256: z.string(),
    parameters_sha256: z.string(), state_id: z.uuid(), state_type: z.enum(['COMPLETED', 'FAILED', 'CRASHED', 'CANCELLED']),
    state_timestamp: z.string(), observed_at: z.string(),
  }),
  before: cleanupAmountsSchema,
  after: cleanupAmountsSchema.extend({ unknown_calls: z.number().int().nonnegative(), unknown_output_tokens: z.number().int().nonnegative() }),
}).refine(({ before, after }) => inputDeltaMatches(before, after)
  && (before.global_input_tokens === undefined || after.global_input_tokens! <= before.global_input_tokens)
  && after.reservation_calls <= before.reservation_calls
  && after.reservation_output_tokens <= before.reservation_output_tokens
  && after.unknown_calls <= after.reservation_calls && after.unknown_output_tokens <= after.reservation_output_tokens
  && before.global_calls - after.global_calls === before.reservation_calls - after.reservation_calls
  && before.global_output_tokens - after.global_output_tokens === before.reservation_output_tokens - after.reservation_output_tokens)
const correctionAmountsSchema = cleanupAmountsSchema.extend({
  unknown_calls: z.number().int().nonnegative(), unknown_output_tokens: z.number().int().nonnegative(),
})
const usageCorrectionSchema = z.object({
  request_id: z.string().uuid(), run_id: z.string().uuid(), sequence: z.number().int().nonnegative(),
  source: z.enum(['WORKER_RESPONSE', 'WORKER_EMBEDDING_RESPONSE']), actor: z.string().min(1), reason: z.string().min(1),
  evidence_sha256: z.string().regex(/^[a-f0-9]{64}$/), response_id: z.string().regex(/^resp_[A-Za-z0-9_-]{1,180}$/).nullable(),
  provider_request_id: z.string().regex(/^[A-Za-z0-9][A-Za-z0-9_-]{0,199}$/).optional(),
  input_tokens: z.number().int().nonnegative(), output_tokens: z.number().int().nonnegative(),
  before: correctionAmountsSchema, after: correctionAmountsSchema, created_at: z.string().datetime({ offset: true }),
}).refine((record) => record.source === 'WORKER_RESPONSE'
  ? record.response_id !== null && record.provider_request_id === undefined
  : record.response_id === null && record.provider_request_id !== undefined && record.output_tokens === 0)
  .refine(({ before, after }) => inputDeltaMatches(before, after) && before.global_calls === after.global_calls
  && before.reservation_calls === after.reservation_calls && before.unknown_calls - after.unknown_calls === 1
  && before.global_output_tokens >= after.global_output_tokens
  && before.global_output_tokens - after.global_output_tokens === before.reservation_output_tokens - after.reservation_output_tokens)
const legacyAmountsSchema = z.object({
  calls: z.number().int().nonnegative(), input_tokens: z.number().int().nonnegative(), output_tokens: z.number().int().nonnegative(),
})
const unaccountedRunsSchema = z.object({
  as_of: z.string().datetime({ offset: true }), count: z.number().int().nonnegative(),
  next: z.string().nullable(), previous: z.string().nullable(),
  results: z.array(z.object({
    run_id: z.uuid(), dataset_id: z.string(), dataset_label: z.string(),
    status: z.enum(['REQUESTED', 'QUEUED', 'RUNNING', 'CANCELLING', 'COMPLETED', 'FAILED', 'CANCELLED', 'CRASHED', 'RESULT_ERROR']),
    status_label: z.string(), created_at: z.string().datetime({ offset: true }),
  })),
})
const legacyPreviewBase = z.object({
  as_of: z.string().datetime({ offset: true }), run_id: z.uuid(), applied: z.literal(false),
})
const legacyPreviewSchema = z.discriminatedUnion('state', [
  legacyPreviewBase.extend({
    state: z.literal('unavailable'), blockers: z.array(z.string().min(1)).min(1),
  }),
  legacyPreviewBase.extend({
    state: z.literal('verified'), can_apply: z.boolean(), blockers: z.array(z.string().min(1)),
    source: z.literal('SAVED_CAPTURE'), provider_receipt_verified: z.literal(false),
    evidence_sha256: z.string().regex(/^[a-f0-9]{64}$/), capture_sha256: z.string().regex(/^[a-f0-9]{64}$/),
    usage: legacyAmountsSchema.extend({ calls: z.number().int().positive() }),
    before: legacyAmountsSchema.nullable(), after: legacyAmountsSchema.nullable(),
  }),
]).refine((data) => data.state === 'unavailable' || data.can_apply === (data.blockers.length === 0)
  && (data.before === null ? data.after === null && !data.can_apply
    : data.after !== null && (['calls', 'input_tokens', 'output_tokens'] as const)
      .every((key) => data.after![key] - data.before![key] === data.usage[key])))
const legacyUsageSchema = z.object({
  actor_source: z.enum(['CLI', 'CORE_ADMIN']).optional(),
  request_id: z.uuid(), run_id: z.uuid(), source: z.literal('SAVED_CAPTURE'), provider_receipt_verified: z.literal(false),
  actor: z.string().trim().min(1), reason: z.string().trim().min(1),
  capture_sha256: z.string().regex(/^[a-f0-9]{64}$/), evidence_sha256: z.string().regex(/^[a-f0-9]{64}$/),
  usage: legacyAmountsSchema.extend({ calls: z.number().int().positive() }),
  before: legacyAmountsSchema, after: legacyAmountsSchema, created_at: z.string().datetime({ offset: true }),
}).refine(({ before, after, usage }) => (['calls', 'input_tokens', 'output_tokens'] as const)
  .every((key) => after[key] - before[key] === usage[key]))
const runBudgetSchema = z.object({
  as_of: z.string(), state: z.enum(['recorded', 'legacy_recorded', 'missing', 'not_applicable']), reservation: budgetReservationSchema.nullable(),
  legacy_usage: legacyUsageSchema.nullable().optional(),
  cleanup: budgetCleanupSchema.nullable().optional(),
  corrections: z.array(usageCorrectionSchema).optional(),
  calls: z.array(z.object({
    sequence: z.number().int().nonnegative(), authorized_at: z.string(), settled_at: z.string().nullable(),
    max_input_tokens: z.number().int().nonnegative().nullable().optional(),
    max_output_tokens: z.number().int().nonnegative().optional(),
    counted_input_tokens: z.number().int().nonnegative().nullable().optional(),
    operation_id: z.string().regex(/^(answer|document_embedding|query_embedding):[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$/).nullable().optional(),
    input_tokens: z.number().int().nonnegative().nullable(), output_tokens: z.number().int().nonnegative().nullable(),
  }).refine((call) => call.settled_at === null
    ? call.input_tokens === null && call.output_tokens === null
    : call.input_tokens !== null && call.output_tokens !== null)),
}).refine((data) => data.state === 'recorded' ? data.reservation !== null : data.reservation === null && data.calls.length === 0)
  .refine((data) => data.state === 'legacy_recorded'
    ? Boolean(data.legacy_usage) && !data.cleanup && !data.corrections?.length
    : !data.legacy_usage)
  .refine((data) => !data.cleanup || Boolean(data.reservation?.closed_at && data.cleanup.evidence.run_id === data.reservation.run_id))
  .refine((data) => {
    const corrections = data.corrections ?? []
    return new Set(corrections.map((record) => record.sequence)).size === corrections.length
      && new Set(corrections.map((record) => record.source + ':' + (record.provider_request_id ?? record.response_id))).size === corrections.length
      && corrections.every((record) => {
        const reservation = data.reservation
        const call = data.calls.find((item) => item.sequence === record.sequence)
        const inputCap = call?.max_input_tokens ?? reservation?.max_input_tokens
        const outputCap = call?.max_output_tokens ?? reservation?.max_output_tokens
        const embedding = record.source === 'WORKER_EMBEDDING_RESPONSE'
        const kindMatches = embedding
          ? /^(document_embedding|query_embedding):/.test(call?.operation_id ?? '')
            && call?.max_input_tokens != null && call.max_output_tokens === 0
            && record.before.reservation_input_tokens !== undefined && record.after.reservation_input_tokens !== undefined
            && record.before.reservation_input_tokens - record.after.reservation_input_tokens === call.max_input_tokens - record.input_tokens
          : !call?.operation_id || call.operation_id.startsWith('answer:')
        return kindMatches && outputCap !== undefined && reservation?.closed_at && reservation.run_id === record.run_id && call?.settled_at === null
          && (inputCap == null || record.input_tokens <= inputCap)
          && record.output_tokens <= outputCap
          && record.before.unknown_output_tokens - record.after.unknown_output_tokens === outputCap
          && record.before.reservation_output_tokens - record.after.reservation_output_tokens === outputCap - record.output_tokens
      })
  })
const qualityReasons = z.array(z.object({ code: z.string(), case_id: z.string().nullable(), message: z.string() }))
const qualitySchema = z.object({
  status: z.enum(['NOT_EVALUATED', 'NEEDS_REVIEW', 'FAIL', 'PASS']), is_current: z.boolean(),
  preview: z.object({ status: z.enum(['NEEDS_REVIEW', 'FAIL', 'PASS']), reasons: qualityReasons }).nullable().optional(),
  current_id: z.number().nullable(), input_sha256: z.string().nullable(), blocked_reason: z.string(),
  policy: z.object({ definition: z.object({ version: z.string() }), code_sha256: z.string() }).nullable(),
  fixture_version: z.number().int().nonnegative(), fixture_rubric_version: z.string(),
  fixture_reviews: z.array(z.object({
    id: z.number(), version: z.number(), decision: z.enum(['APPROVED', 'CHANGES_REQUESTED', 'DEFERRED']),
    comment: z.string(), fixture_sha256: z.string(), case_ids: z.array(z.string()), rubric_version: z.string(),
    reviewed_by: z.string(), created_at: z.string(),
  })),
  history: z.array(z.object({
    id: z.number(), status: z.enum(['PASS', 'FAIL', 'NEEDS_REVIEW']),
    policy: z.object({ definition: z.object({ version: z.string() }) }),
    policy_sha256: z.string(), input_sha256: z.string(), assessed_by: z.string(), created_at: z.string(),
    reasons: qualityReasons,
  })),
  compatible_prior_pass: z.object({
    assessment_id: z.number().int().positive(), input_sha256: z.string().regex(/^[a-f0-9]{64}$/),
    policy_version: z.literal('fixed-evidence-quality-v1'),
  }).nullable().optional(),
}).refine((quality) => !quality.compatible_prior_pass || ((!quality.is_current || quality.status === 'PASS') && quality.history.some((item) =>
  item.id === quality.compatible_prior_pass!.assessment_id && item.status === 'PASS'
  && item.input_sha256 === quality.compatible_prior_pass!.input_sha256
  && item.policy.definition.version === quality.compatible_prior_pass!.policy_version)))
const reviewSchema = z.object({
  quality: qualitySchema.nullable().default(null), can_promote: z.boolean().default(false),
  fixture_review_impact: z.object({ has_active_baseline: z.boolean(), has_quality_assessments: z.boolean() }).nullable().optional(),
  is_baseline: z.boolean(), material_error: z.string(), baseline_version: z.number().int().nonnegative(),
  review_version: z.number().int().nonnegative(), can_approve: z.boolean(), approval_current: z.boolean(), baseline_requires_review: z.boolean(),
  rubric: z.object({ version: z.string(), criteria: z.array(z.string()) }),
  case_reviews: z.array(z.object({
    id: z.number().int(), case_id: z.string(), version: z.number().int().positive(),
    decision: z.enum(['SUITABLE', 'UNSUITABLE', 'DEFERRED']), comment: z.string(),
    capture_sha256: z.string(), fixture_sha256: z.string(), rubric_version: z.string(),
    reviewed_by: z.string(), created_at: z.string(),
  })),
  baseline_history: z.array(z.object({
    version: z.number().int().positive(), previous_run_id: z.uuid().nullable(), run_id: z.uuid().nullable(),
    capture_sha256: z.string().nullable(), fixture_sha256: z.string().nullable(), changed_by: z.string(), reason: z.string(), created_at: z.string(),
  })),
  reviews: z.array(z.object({
    id: z.number().int(), decision: z.enum(['APPROVED', 'CHANGES_REQUESTED']), comment: z.string(),
    capture_sha256: z.string(), reviewed_by: z.string(), created_at: z.string(),
    fixture_sha256: z.string(), rubric_version: z.string(), version: z.number().int().nullable(), case_review_ids: z.array(z.number().int()),
  })),
  material: z.object({
    capture_sha256: z.string(), fixture_sha256: z.string(),
    data_type: z.enum(['synthetic', 'official-html-snapshot', 'admin-provided', 'official-excerpts', 'official-body']).optional(),
    reference_source: z.enum(['ai-authored', 'admin-authored', 'rule-extracted', 'ai-generated']).optional(),
    candidate_origin: z.enum(['recorded-answer', 'historical-answer-projection', 'admin-entered-answer', 'extracted-example', 'generated-example']).optional(),
    recorded_model: z.string().optional(), recorded_at: z.string().nullable().optional(),
    reference_revision: z.object({
      previous_dataset_id: z.string(), previous_fixture_sha256: z.string().regex(/^[a-f0-9]{64}$/),
      changed_case_ids: z.array(z.string()), reason: z.string(), source_quote: z.string(),
    }).nullable().optional(),
    cases: z.array(z.object({
      case_id: z.string(), question: z.string(), document_title: z.string(),
      source_url: z.url().refine((value) => /^https?:\/\//.test(value)).nullish(),
      source: z.object({
        url: z.url().refine((value) => value.startsWith('https://www.bizinfo.go.kr/')),
        collected_at: z.iso.datetime({ offset: true }), html_sha256: z.string().regex(/^[a-f0-9]{64}$/),
        content_sha256: z.string().regex(/^[a-f0-9]{64}$/), scope: z.literal('frozen-title-and-body-html-no-attachments'),
      }).nullable().optional(),
      evidence: z.array(z.object({ order: z.number().int(), text: z.string() })),
      answer: z.string(), answer_status: z.string(), cited_orders: z.array(z.number().int()),
      reference_answer: z.string(), expected_status: z.string(), expected_citation_orders: z.array(z.number().int()),
      reference_facts: z.array(z.string()), forbidden_claims: z.array(z.string()),
    })),
  }).nullable(),
})

const readinessAmountsSchema = z.object({
  calls: z.number().int().nonnegative(), input_tokens: z.number().int().nonnegative(), output_tokens: z.number().int().nonnegative(),
})
const readinessIssueSchema = z.object({ code: z.string().min(1), message: z.string().min(1) })
const liveReadinessSchema = z.object({
  as_of: z.iso.datetime({ offset: true }), dataset_id: z.string(), execution_profile: z.string().regex(/^[a-f0-9]{64}$/),
  evaluation_scope: z.literal('fixed-answer-context-only'), model: z.string().min(1),
  state: z.enum(['blocked', 'checked']),
  required: readinessAmountsSchema.extend({ calls: z.number().int().positive(), input_tokens: z.number().int().positive(), output_tokens: z.number().int().positive() }),
  remaining: readinessAmountsSchema.extend({ input_tokens: z.number().int().nonnegative().nullable() }).nullable(),
  blockers: z.array(readinessIssueSchema), warnings: z.array(readinessIssueSchema),
}).refine((value) => {
  if ((value.state === 'blocked') !== (value.blockers.length > 0)) return false
  if (value.state === 'blocked') return true
  const left = value.remaining
  return left !== null && left.input_tokens !== null
    && left.calls >= value.required.calls
    && left.input_tokens >= value.required.input_tokens
    && left.output_tokens >= value.required.output_tokens
}, '실행 설정·예산 점검 결과가 일치하지 않습니다.')

export type LiveReadiness = z.infer<typeof liveReadinessSchema>
export type OpsSession = z.infer<typeof sessionSchema>
export type EvaluationCatalog = z.infer<typeof evaluationCatalogSchema>

// 모델과 프롬프트는 같은 자료에 대해 서버가 정한 호출 계획을 사용한다.
export function liveOptions(dataset?: EvaluationCatalog['datasets'][number]) {
  if (!dataset) return []
  const { live_config, live_options, execution_profiles } = dataset
  const options = live_options ?? (live_config && execution_profiles.live
    ? [{ live_config, execution_profile: execution_profiles.live }] : [])
  return options.filter((option) => supportsMandatoryEvaluation(option.live_config, live_config?.max_model_calls))
}

const scheduleSchema = z.object({
  id: z.uuid(), dataset_id: z.string(), dataset_label: z.string().optional(), requested_by: z.string(),
  request: z.object({
    dataset_id: z.string(), reference_capture_id: z.string(), baseline_version: z.number().int().positive().nullable(),
    execution_profile: z.string().regex(/^[a-f0-9]{64}$/), live_config: liveConfigSchema,
    confirm_paid_run: z.literal(true), execution_mode: z.literal('live'), candidate_capture_id: z.literal('new-model-response'),
  }),
  max_usage: scheduleUsageSchema, daily_at: z.string().regex(/^\d{2}:\d{2}$/),
  starts_on: z.iso.date(), ends_on: z.iso.date(), reason: z.string(), created_at: z.string(),
  state: z.enum(['active', 'paused', 'expired']), paused_at: z.string().nullable(), paused_by: z.string().nullable(), pause_reason: z.string(),
  occurrences: z.array(z.object({
    id: z.uuid(), scheduled_on: z.iso.date(), status: z.enum(['PENDING', 'SUBMITTED', 'BLOCKED']),
    reason_code: z.string(), run_id: z.uuid().nullable(), run_status: z.string().nullable(),
    production_prompt_version: z.number().int().positive().nullable().optional(),
  })),
})
const schedulesPageSchema = z.object({ enabled: z.boolean(), timezone: z.literal('Asia/Seoul'), page: z.number().int().positive(), total: z.number().int().nonnegative(), results: z.array(scheduleSchema) })
export type EvaluationSchedule = z.infer<typeof scheduleSchema>
export type SchedulesPage = z.infer<typeof schedulesPageSchema>
export type ScheduleInput = Pick<EvaluationSchedule, 'daily_at' | 'starts_on' | 'ends_on' | 'reason'>
  & Omit<EvaluationSchedule['request'], 'execution_mode' | 'candidate_capture_id'> & { request_id: string }
export type EvaluationRun = z.infer<typeof runSchema>
const evaluationLogsSchema = z.object({
  run_id: z.uuid(), prefect_flow_run_id: z.uuid(), offset: z.number().int().nonnegative(),
  next_offset: z.number().int().positive().nullable(),
  results: z.array(z.object({
    id: z.uuid(), timestamp: z.iso.datetime({ offset: true }), level: z.number().int(),
    name: z.string(), message: z.string(), task_name: z.string().nullable().optional(),
  })).max(100),
})
export type EvaluationLogs = z.infer<typeof evaluationLogsSchema>
export type EvaluationPage = z.infer<typeof pageSchema>
export type BudgetBreakdown = z.infer<typeof budgetBreakdownSchema>
export type BudgetSummary = z.infer<typeof budgetSummarySchema>
export type BudgetLimitsInput = { request_id: string; expected_revision: string; calls: number; input_tokens: number | null; output_tokens: number; reason: string }
export type LegacyUsageInput = { request_id: string; evidence_sha256: string; reason: string }
export type BudgetPage = z.infer<typeof budgetPageSchema>
export type RunBudget = z.infer<typeof runBudgetSchema>
export type UnaccountedRuns = z.infer<typeof unaccountedRunsSchema>
export type LegacyUsagePreview = z.infer<typeof legacyPreviewSchema>
export type EvaluationReview = z.infer<typeof reviewSchema>
export type CaseReviewDecision = EvaluationReview['case_reviews'][number]['decision']
export type ReviewStamp = { capture_sha256: string; fixture_sha256: string; rubric_version: string; review_version: number }

/** 서버가 인정한 과거 합격만 원본 판정 이력과 함께 확인한다. */
export function hasCompatiblePriorPass(quality: EvaluationReview['quality']): boolean {
  const prior = quality?.compatible_prior_pass
  return !!prior && Number.isSafeInteger(prior.assessment_id) && prior.assessment_id > 0
    && /^[a-f0-9]{64}$/.test(prior.input_sha256) && (!quality.is_current || quality.status === 'PASS') && quality.history.some((item) =>
    item.id === prior.assessment_id && item.status === 'PASS' && item.input_sha256 === prior.input_sha256
    && item.policy.definition.version === 'fixed-evidence-quality-v1' && prior.policy_version === item.policy.definition.version)
}

/** 미판정 이력의 계산값은 최종 승인에만 사용한다. 운영 적용은 저장된 합격 기록이 필요하다. */
export function reviewQuality(quality: EvaluationReview['quality']) {
  const current = quality?.is_current ? quality.history.find((item) => item.id === quality.current_id
    && item.status === quality.status && item.input_sha256 === quality.input_sha256) : undefined
  const compatible = !quality?.is_current && hasCompatiblePriorPass(quality)
  const preview = !quality?.is_current && !compatible ? quality?.preview : null
  const invalid = !quality?.input_sha256 || !!quality.blocked_reason || (quality.is_current
    ? !current : !quality.history.length && quality.status !== 'NOT_EVALUATED')
  const passed = !invalid && (current?.status === 'PASS' || compatible)
  return { current, compatible, preview, invalid, passed, canApprove: passed || (!invalid && preview?.status === 'PASS') }
}

export class OpsApiError extends Error {
  readonly status: number
  readonly code?: string
  constructor(message: string, status: number, code?: string) { super(message); this.status = status; this.code = code }
}

async function request<T>(path: string, schema: z.ZodType<T>, options: RequestInit = {}, dispatch = false): Promise<T> {
  let response: Response
  try {
    response = await fetch(base + path, {
      ...options, credentials: 'same-origin', cache: 'no-store',
      signal: options.signal ? AbortSignal.any([options.signal, AbortSignal.timeout(15_000)]) : AbortSignal.timeout(15_000),
    })
  } catch (error) {
    if (options.signal?.aborted) throw error
    throw new OpsApiError('운영 서버에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.', 0)
  }
  const body = await response.json().catch(() => null)
  const admissionMessage = response.status === 503 && body?.code === 'EVALUATION_ADMISSION_PAUSED'
    ? '점검을 위해 새 평가 접수가 중지되어 있습니다. 접수 재개 후 다시 시도해 주세요.'
    : response.status === 503 && body?.code === 'EVALUATION_ADMISSION_UNAVAILABLE'
    ? '평가 접수 상태를 확인할 수 없어 접수하지 않았습니다. 운영자에게 확인해 주세요.'
    : null
  if (admissionMessage) throw new OpsApiError(admissionMessage, response.status)
  // 접수가 불확실한 503에는 저장된 요청이 담긴다. 요청 ID를 보존해 재확인한다.
  if (!response.ok && !(dispatch && response.status === 503)) {
    const error = body
    const message = error?.code === 'LIVE_BUDGET_UNAVAILABLE'
      ? '평가 예산 또는 실행 설정을 확인할 수 없어 접수하지 않았습니다.'
      : ['BUDGET_CHANGE_CONFLICT', 'LEGACY_USAGE_CONFLICT', 'SCHEDULE_SETTINGS_CONFLICT', 'PREFECT_SCHEDULE_UNCONFIRMED', 'SCHEDULE_DISABLED', 'SCHEDULE_BUDGET_UNAVAILABLE', 'EXECUTION_PROFILE_CHANGED', 'REVIEWED_BASELINE_REQUIRED', 'ACTIVE_SCHEDULE_EXISTS'].includes(error?.code) && typeof error?.detail === 'string'
        ? error.detail
      : path.startsWith('/experiments') && typeof error?.detail === 'string' ? error.detail
      : path.startsWith('/datasets') && ['DATASET_VALIDATION_ERROR', 'DATASET_CONFLICT'].includes(error?.code) && typeof error?.detail === 'string' ? error.detail
      : path.startsWith('/datasets/regression-candidates') && response.status === 404 ? '회귀 후보를 찾을 수 없습니다. 보존 기간이 지났는지 확인하고 목록을 다시 불러오세요.'
      : path.startsWith('/datasets') && response.status === 404 ? '평가 자료를 찾을 수 없습니다. 목록을 새로고침하세요.'
      : path === '/evaluation-catalog' && error?.code === 'VECTOR_CACHE_UNAVAILABLE' ? '평가 자료에 연결된 저장 벡터를 확인할 수 없습니다. 잠시 후 다시 조회하세요.'
      : error?.code === 'INVALID_RAG_REVIEW' ? '검토 항목과 의견을 확인하세요. 미측정 항목은 판단 보류만 저장할 수 있습니다.'
      : error?.code === 'INVALID_RAG_REFERENCE_REVIEW' ? '전체 대상 자료의 확인과 참조 검토 근거를 입력하세요.'
      : error?.code === 'RAG_EVALUATION_RETIRED' ? '이전 근거 검색 평가는 더 이상 사용할 수 없습니다.'
      : error?.code === 'CANCEL_FORBIDDEN' ? '평가를 요청한 계정만 취소할 수 있습니다.'
      : error?.code === 'CANCEL_CONFLICT' ? '이미 종료된 평가입니다. 상태를 다시 확인하세요.'
      : error?.code === 'PROMPT_RELEASES_DISABLED' ? '이 환경에서는 운영 프롬프트 관리가 꺼져 있습니다.'
      : error?.code === 'PROMPT_RELEASE_CONFLICT' ? '운영 버전 또는 평가 승인이 변경되었습니다. 현재 버전과 승인 상태를 다시 확인해 주세요.'
      : path.startsWith('/prompts/production') && error?.code === 'PROMPT_STORE_UNAVAILABLE' ? '운영 프롬프트를 확인할 수 없습니다. Langfuse 연결을 확인하고 현재 버전을 다시 조회해 주세요.'
      : error?.code === 'INVALID_PROMPT_RELEASE' ? '적용할 프롬프트와 변경 사유를 확인해 주세요.'
      : error?.code === 'RESULTS_UNAVAILABLE' ? '저장된 검토 자료와 평가 결과의 무결성을 확인할 수 없습니다. 운영자에게 확인해 주세요.'
      : error?.code === 'PREFECT_LOGS_UNAVAILABLE' ? '기록을 가져오지 못했습니다. 잠시 후 다시 확인하세요.'
      : error?.code === 'PREFECT_RUN_NOT_SUBMITTED' ? '아직 실행이 접수되지 않았습니다. 상태를 다시 확인하세요.'
      : response.status === 401 ? '로그인이 만료되었습니다.'
      : response.status === 403 ? '관리자 계정만 운영 화면을 이용할 수 있습니다.'
      : path.startsWith('/production-quality') && response.status === 404 ? '운영 표본 또는 회귀 후보를 찾을 수 없습니다. 보존 기간과 저장 상태를 확인하세요.'
      : path.startsWith('/production-quality') && response.status === 409 ? '운영 표본이나 검토 기록이 변경되었습니다. 상세 새로고침 후 다시 확인하세요.'
      : path.startsWith('/production-quality') && error?.code === 'STRUCTURAL_ISSUES_REQUIRE_REVIEW' ? '구조 오류나 저장 자료의 누락·잘림이 있는 표본은 적합으로 저장할 수 없습니다. 확인할 수 없는 기준은 판단 불가로 검토하세요.'
      : path.startsWith('/production-quality') && error?.code === 'REGRESSION_SCOPE_UNSUPPORTED' ? '이 기능은 사람 검토만 저장할 수 있으며 회귀 후보용 정답과 인용은 지원하지 않습니다.'
      : path.startsWith('/production-quality') && ['INVALID_SAMPLE_SCOPE', 'INVALID_SAMPLE_QUERY', 'INVALID_SAMPLE_PAGE'].includes(error?.code ?? '') ? '표본 조회 기능과 페이지 조건을 확인한 뒤 다시 조회하세요.'
      : path.startsWith('/production-quality') && response.status === 400 ? '검토 기준과 근거를 확인하세요. 회귀 후보를 작성했다면 참조 답변·기대 상태·인용 조건도 확인하세요.'
      : path === '/session' && response.status === 502 ? '운영 서버에 연결할 수 없어 관리자 로그인을 확인하지 못했습니다.'
      : path === '/session' && response.status === 504 ? '관리자 로그인 확인 시간이 초과되었습니다.'
      : response.status === 503 ? '관리자 인증 또는 운영 서버에 연결할 수 없습니다.'
      : response.status === 404 ? '평가 실행을 찾을 수 없습니다.'
      : response.status === 409 ? '평가 조건이나 검토 기록이 변경되었습니다. 새로고침 후 확인하세요.'
      : response.status === 400 ? '평가 조건 또는 실행 설정이 변경되었습니다. 새로고침 후 자료와 예산을 확인하세요.'
      : '요청을 처리하지 못했습니다. 다시 시도해 주세요.'
    throw new OpsApiError(message, response.status, typeof error?.code === 'string' ? error.code : undefined)
  }
  const parsed = schema.safeParse(body)
  if (!parsed.success) throw new OpsApiError('운영 서버 응답을 확인할 수 없습니다.', response.status)
  return parsed.data
}

export const getOpsSession = (signal?: AbortSignal) => request('/session', sessionSchema, { signal })
export const getEvaluationCatalog = (signal?: AbortSignal, managedOnly = false) => request(`/evaluation-catalog${managedOnly ? '?managed_only=1' : ''}`, evaluationCatalogSchema, { signal })
const productionPromptSchema = z.object({
  environment: z.string().min(1),
  release: z.object({
    version: z.number().int().nonnegative(), name: z.string().min(1), text: z.string().min(1),
    source: z.enum(['direct', 'evaluation', 'default']).optional(),
    prompt_id: z.uuid().nullish(), source_prompt_id: z.uuid().nullish(),
    previous_prompt_id: z.uuid().nullish(), restored_prompt_id: z.uuid().nullish(),
    sha256: z.string().regex(/^[a-f0-9]{64}$/), evaluation_version: z.number().int().positive().nullable(),
    run_id: z.uuid().nullable(), review_id: z.number().int().positive().nullable(),
    previous_version: z.number().int().nonnegative().nullable(), restored_version: z.number().int().nonnegative().nullable(),
    actor: z.string().nullable(), reason: z.string().nullable(), created_at: z.iso.datetime({ offset: true }).nullable(),
  }),
})
export type ProductionPrompt = z.infer<typeof productionPromptSchema>
type PromptChange = { expected_version: number; environment: string; reason: string }
  & ({ run_id: string; review_id: number; target_sha256: string }
    | { restore_version: number; target_sha256: string }
    | { direct_prompt: { name: string; text: string } })

export const getProductionPrompt = (version?: number, signal?: AbortSignal) =>
  request('/prompts/production' + (version === undefined ? '' : `?version=${version}`), productionPromptSchema, { signal })
export const changeProductionPrompt = (change: PromptChange, owner: string) =>
  post('/prompts/production', change, productionPromptSchema, false, owner)

export const getEvaluationPrompts = (signal?: AbortSignal) => request('/prompts', z.object({ prompts: z.array(promptSchema) }), { signal })
export const getDefaultEvaluationPrompt = (signal?: AbortSignal) => request('/prompts/default', z.object({ text: z.string().min(1), sha256: z.string().regex(/^[a-f0-9]{64}$/) }), { signal })
export const createEvaluationPrompt = (name: string, text: string, owner: string) => post('/prompts', { name, text }, promptSchema, false, owner)
export const getPromptProfile = (datasetId: string, model: string, promptId: string, signal?: AbortSignal, faithfulnessEnabled = false) => request(
  `/prompt-profile?${new URLSearchParams({ dataset_id: datasetId, model, prompt_id: promptId, ...(faithfulnessEnabled ? { faithfulness_enabled: 'true' } : {}) })}`,
  z.object({ live_config: liveConfigSchema, execution_profile: z.string().regex(/^[a-f0-9]{64}$/) }).refine((value) => value.live_config.model === model && value.live_config.prompt?.id === promptId && (value.live_config.faithfulness_enabled === true) === faithfulnessEnabled && (faithfulnessEnabled ? value.live_config.faithfulness_version === '4.3.7' && value.live_config.answer_relevancy_enabled === true && value.live_config.answer_relevancy_version === '4.3.7' : value.live_config.faithfulness_version === undefined)), { signal },
)
export const getManagedDatasets = (signal?: AbortSignal) => request('/datasets', z.object({ datasets: z.array(managedDatasetSchema), builtin_count: z.number().int().nonnegative().optional() }), { signal })
export const getManagedDataset = (id: string, signal?: AbortSignal) => request(`/datasets/${encodeURIComponent(id)}`, managedDatasetSchema.refine((value) => value.id === id), { signal })
export const getDatasetRegressionCandidates = (page: number, signal?: AbortSignal) => request(`/datasets/regression-candidates?page=${page}`, z.object({ results: z.array(regressionCandidateSchema), page: z.number().int().positive(), has_next: z.boolean() }).refine((value) => value.page === page), { signal })
export const importDatasetRegressionCandidate = (id: string, requestId: string, owner: string, referenceAnswer?: string) => post(`/datasets/regression-candidates/${encodeURIComponent(id)}/import`, { request_id: requestId, ...(referenceAnswer === undefined ? {} : { reference_answer: referenceAnswer }) }, managedDatasetSchema, false, owner)
export const createManagedDataset = (data: ManagedDatasetWrite, owner: string) => post('/datasets', data, managedDatasetSchema, false, owner)
export const saveManagedDataset = (id: string, data: ManagedDatasetWrite, owner: string) => post(`/datasets/${encodeURIComponent(id)}`, data, managedDatasetSchema.refine((value) => value.id === id), false, owner, 'PUT')
export const publishManagedDataset = (id: string, data: ManagedDatasetAction, owner: string) => post(`/datasets/${encodeURIComponent(id)}/publish`, data, managedDatasetSchema.refine((value) => value.id === id), false, owner)
export const archiveManagedDataset = (id: string, data: ManagedDatasetAction & { archived: boolean }, owner: string) => post(`/datasets/${encodeURIComponent(id)}/archive`, data, managedDatasetSchema.refine((value) => value.id === id), false, owner)

export const getProductionQuality = (page: number, signal?: AbortSignal, scope: ProductionScope | '' = '', period?: { from: string; to: string }) => {
  const query = new URLSearchParams({ page: String(page), ...(scope ? { scope } : {}), ...(period ?? {}) })
  return request(`/production-quality?${query}`, productionQualitySchema.refine((value) => value.page === page && (scope ? value.scope === scope : value.scope === 'all' || value.scope === 'support-program-evidence-answer')), { signal })
}
export const getProductionSample = (id: string, signal?: AbortSignal) => request(`/production-quality/${encodeURIComponent(id)}`, productionDetailSchema.refine((value) => value.id === id), { signal })
export const saveProductionReview = (id: string, data: ProductionReviewInput, owner: string) => post(`/production-quality/${encodeURIComponent(id)}/review`, data, productionDetailSchema.refine((value) => value.id === id && value.review?.reviewer === owner), false, owner)
type ProductionCandidateInput = { request_id: string; version: number; material_sha256: string } & (
  | { reference_answer: string; expected_status: 'ANSWERED' | 'INSUFFICIENT_EVIDENCE'; expected_citation_ids: string[] }
  | { reference_answer?: never; expected_status?: never; expected_citation_ids?: never }
)
export const saveProductionRegressionCandidate = (id: string, data: ProductionCandidateInput, owner: string) => post(`/production-quality/${encodeURIComponent(id)}/regression-candidate`, data, productionDetailSchema.refine((value) => value.id === id && value.regression_candidate_id !== null), false, owner)
export const getEvaluationSchedules = (page = 1, signal?: AbortSignal) => request(`/schedules?page=${page}`, schedulesPageSchema, { signal })
export const getScheduleSettings = (signal?: AbortSignal) => request('/schedules/settings', scheduleSettingsSchema, { signal })
export const setScheduleSettings = (data: ScheduleSettingsInput, owner: string, signal?: AbortSignal) => post('/schedules/settings', data,
  scheduleSettingsSchema.safeExtend({ change: scheduleSettingsChangeSchema }).refine(({ change, revision, enabled }) =>
    change.request_id === data.request_id && change.actor === owner && change.reason === data.reason
    && change.enabled === data.enabled && change.revision === data.expected_revision + 1
    && revision >= change.revision && (revision !== change.revision || enabled === change.enabled)), false, owner, 'POST', signal)
export const createEvaluationSchedule = (data: ScheduleInput, owner: string) => post('/schedules', data,
  scheduleSchema.refine((value) => value.id === data.request_id && value.requested_by === owner
    && value.daily_at === data.daily_at && value.starts_on === data.starts_on && value.ends_on === data.ends_on
    && value.reason === data.reason && value.request.execution_profile === data.execution_profile
    && value.request.reference_capture_id === data.reference_capture_id && value.request.baseline_version === data.baseline_version
    && value.dataset_id === data.dataset_id), false, owner)
export const pauseEvaluationSchedule = (id: string, data: { request_id: string; reason: string }, owner: string) => post(`/schedules/${encodeURIComponent(id)}/pause`, data,
  scheduleSchema.refine((value) => value.id === id && value.state === 'paused' && value.paused_by === owner && value.pause_reason === data.reason), false, owner)
export const getBudgetSummary = (signal?: AbortSignal) => request('/budget', budgetSummarySchema.extend({ as_of: z.string() }), { signal })
export const getLiveReadiness = (datasetId: string, executionProfile: string, signal?: AbortSignal, model?: string, promptId?: string, faithfulnessEnabled = false, expectedCalls?: number) => request(
  `/evaluations/live-readiness?${new URLSearchParams({ dataset_id: datasetId, execution_profile: executionProfile, ...(model ? { model } : {}), ...(promptId ? { prompt_id: promptId } : {}), ...(faithfulnessEnabled ? { faithfulness_enabled: 'true' } : {}) })}`,
  liveReadinessSchema.refine((value) => value.dataset_id === datasetId && value.execution_profile === executionProfile && (!model || value.model === model)
    && (expectedCalls === undefined || value.required.calls === expectedCalls), '선택한 실행 설정과 점검 결과가 다릅니다.'), { signal },
)
export const getBudgetReservations = (page: number, signal?: AbortSignal) => request(`/budget/reservations?page=${page}`, budgetPageSchema, { signal })
export const getUnaccountedRuns = (page: number, signal?: AbortSignal) => request(`/budget/unaccounted-runs?page=${page}`, unaccountedRunsSchema, { signal })
export const getLegacyUsagePreview = (id: string, signal?: AbortSignal) => request(`/evaluations/${encodeURIComponent(id)}/legacy-usage-preview`,
  legacyPreviewSchema.refine((data) => data.run_id === id), { signal })
export const getRunBudget = (id: string, signal?: AbortSignal) => request(`/evaluations/${encodeURIComponent(id)}/budget`,
  runBudgetSchema.refine((data) => !data.legacy_usage || data.legacy_usage.run_id === id), { signal })

export const setBudgetLimits = (data: BudgetLimitsInput, owner: string) => post('/budget/limits', data,
  z.object({ change: budgetChangeSchema }).refine(({ change }) => change.source === 'CORE_ADMIN'
    && change.actor === owner && change.request_id === data.request_id && change.reason === data.reason
    && change.limits.calls === data.calls && change.limits.output_tokens === data.output_tokens
    && change.limits.input_tokens === data.input_tokens), false, owner)
export const applyLegacyUsage = (runId: string, data: LegacyUsageInput, owner: string) => post(
  `/evaluations/${encodeURIComponent(runId)}/legacy-usage`, data,
  z.object({ applied: z.literal(true), replayed: z.boolean(), record: legacyUsageSchema }).refine(({ record }) =>
    record.actor_source === 'CORE_ADMIN' && record.actor === owner && record.run_id === runId
    && record.request_id === data.request_id && record.reason === data.reason
    && record.evidence_sha256 === data.evidence_sha256), false, owner)

async function post<T>(path: string, data: unknown, schema: z.ZodType<T>, dispatch = false, owner?: string, method = 'POST', signal?: AbortSignal) {
  // 쓰기 전 Core 관리자 세션과 최신 CSRF 토큰을 확인한다. 토큰·비밀번호는 저장하지 않는다.
  const session = await getOpsSession(signal)
  signal?.throwIfAborted()
  if (!session.user) throw new OpsApiError('로그인이 만료되었습니다.', 401)
  if (owner && session.user.id !== owner) throw new OpsApiError('로그인 계정이 변경되었습니다. 요청 계정을 다시 확인하세요.', 403)
  return request(path, schema, {
    method, ...(signal ? { signal } : {}), headers: { 'Content-Type': 'application/json', 'X-CSRFToken': session.csrf_token },
    body: JSON.stringify(data),
  }, dispatch)
}

export const listEvaluations = (page: number, signal?: AbortSignal) => request(`/evaluations?page=${page}`, pageSchema, { signal })
export const getPerformanceDashboard = (signal?: AbortSignal) => request('/dashboard', dashboardSchema, { signal })
export async function getDashboardReviewStatus(runId: string, signal?: AbortSignal) {
  const result = await request(`/dashboard/runs/${encodeURIComponent(runId)}/review-status`, dashboardReviewStatusSchema, { signal })
  if (result.run_id !== runId) throw new OpsApiError('선택한 평가의 검토 상태를 확인할 수 없습니다.', 502)
  return result
}
export const getEvaluation = (id: string, signal?: AbortSignal) => request(`/evaluations/${encodeURIComponent(id)}`, runSchema, { signal })
export const getEvaluationLogs = (id: string, flowId: string, offset = 0, signal?: AbortSignal) => request(
  `/evaluations/${encodeURIComponent(id)}/logs?offset=${offset}`,
  evaluationLogsSchema.refine((value) => value.run_id === id && value.prefect_flow_run_id === flowId
    && value.offset === offset && (value.next_offset === null || (value.next_offset === offset + 100 && value.results.length === 100))),
  { signal },
)
export const getEvaluationReview = (id: string, signal?: AbortSignal) => request(`/evaluations/${encodeURIComponent(id)}/review`, reviewSchema, { signal })
export const assessEvaluationQuality = (id: string, inputSha256: string) => post(`/evaluations/${encodeURIComponent(id)}/quality`, { input_sha256: inputSha256 }, reviewSchema)
export const saveFixtureReview = (id: string, data: { decision: 'APPROVED' | 'CHANGES_REQUESTED' | 'DEFERRED'; comment: string; fixture_sha256: string; case_ids: string[]; rubric_version: string; fixture_version: number }) => post(`/evaluations/${encodeURIComponent(id)}/fixture-review`, data, reviewSchema)
export const saveEvaluationReview = (id: string, decision: 'APPROVED' | 'CHANGES_REQUESTED', comment: string, stamp: ReviewStamp) => post(`/evaluations/${encodeURIComponent(id)}/review`, { decision, comment, ...stamp }, reviewSchema)
export const saveEvaluationCaseReview = (id: string, caseId: string, decision: CaseReviewDecision, comment: string, stamp: ReviewStamp) => post(`/evaluations/${encodeURIComponent(id)}/case-review`, { case_id: caseId, decision, comment, ...stamp }, reviewSchema)
export const promoteEvaluationBaseline = (id: string, reviewId: number, version: number) => post(`/evaluations/${encodeURIComponent(id)}/baseline`, { review_id: reviewId, baseline_version: version }, reviewSchema)
export const clearEvaluationBaseline = (id: string, version: number, reason: string) => post(`/evaluations/${encodeURIComponent(id)}/baseline`, { baseline_version: version, reason }, reviewSchema, false, undefined, 'DELETE')
export const cancelEvaluation = (id: string, owner: string) => post(`/evaluations/${encodeURIComponent(id)}/cancel`, {}, runSchema, false, owner)
export const submitEvaluation = (requestId: string, datasetId: string, candidateCaptureId: string, referenceCaptureId: string, liveConfig: z.infer<typeof liveConfigSchema> | null = null, baselineVersion: number | null = null, owner?: string, executionProfile: string | null = null) => post('/evaluations', {
  request_id: requestId, dataset_id: datasetId, candidate_capture_id: candidateCaptureId, reference_capture_id: referenceCaptureId,
  execution_mode: liveConfig ? 'live' : 'replay', live_config: liveConfig ?? {}, confirm_paid_run: liveConfig !== null, baseline_version: baselineVersion, execution_profile: executionProfile,
}, runSchema, true, owner)


export const evaluationSubmissionSchema = z.object({
  request_id: z.uuid(), dataset_id: z.string().min(1).max(100),
  candidate_capture_id: z.string().min(1).max(100), reference_capture_id: z.string().min(1).max(100),
  execution_profile: z.string().regex(/^[a-f0-9]{64}$/).nullable().default(null),
  live_config: liveConfigSchema.nullable(), baseline_version: z.number().int().positive().nullable(),
})
export type EvaluationSubmission = z.infer<typeof evaluationSubmissionSchema>

const experimentHistory = z.object({ id: z.string(), created_at: z.string(), prompts: z.array(z.string()) })
const experimentSource = z.object({ token: z.string(), title: z.string(), url: z.string(), sha256: z.string(), characters: z.number() })
const experimentMaterial = z.object({
  title: z.string(), url: z.string(), error: z.string().nullable(),
  questions: z.array(z.object({
    type: z.enum(['fact', 'eligibility', 'reasoning', 'insufficient']),
    question: z.string(), answer: z.string(), facts: z.array(z.string()), forbidden: z.array(z.string()),
    evidence: z.array(z.object({ chunk: z.number().int().nonnegative(), quote: z.string() })),
  })),
})
const experimentPlan = z.object({
  preparation_calls: z.number().optional(), preparation_calls_used: z.number().optional(),
  preparation_error: z.string().optional(), materials: z.array(experimentMaterial).optional(),
  sources: z.array(z.object({ title: z.string(), url: z.string(), source: z.string(), sha256: z.string() })),
  prompts: z.array(z.object({ name: z.string(), sha256: z.string(), version: z.number().optional() })),
  model: z.string(), judge_model: z.string(), repeats: z.number(), cases: z.number(), datasets: z.number(), usage: scheduleUsageSchema,
})
const experimentResult = z.object({
  id: z.string(), created_at: z.string(), state: z.enum(['RUNNING', 'COMPLETED', 'FAILED']), complete: z.number(),
  plan: experimentPlan,
  pairs: z.array(z.object({ dataset: z.string(), repeat: z.number(), before: z.string(), after: z.string(), statuses: z.array(z.string()), errors: z.array(z.string()) })),
  metrics: z.array(z.object({ key: z.string(), before: z.number().nullable(), after: z.number().nullable(), delta: z.number().nullable(), measured: z.number(), total: z.number() })),
  wins: z.object({ before: z.number(), after: z.number(), tie: z.number(), uncertain: z.number() }).nullable(),
  cases: z.array(z.object({ pair: z.number(), case_id: z.string(), question: z.string(), winner: z.string(), before_status: z.number().nullable(), after_status: z.number().nullable() })),
})
export type ExperimentSelection = { sources: string[]; before: string | null; after: string | null; model: string; judge_model: string; repeats: number }
export type ExperimentResult = z.infer<typeof experimentResult>
export const getExperiments = (signal?: AbortSignal) => request('/experiments', z.object({ models: z.array(z.string()), experiments: z.array(experimentHistory) }), { signal })
export const getExperiment = (id: string, signal?: AbortSignal) => request(`/experiments/${encodeURIComponent(id)}`, experimentResult.refine((value) => value.id === id), { signal })
export const getExperimentSource = (source_code: string, source_id: string, owner: string, signal?: AbortSignal) => post('/experiments/source', { source_code, source_id }, experimentSource, false, owner, 'POST', signal)
export const previewExperiment = (data: ExperimentSelection, owner: string) => post('/experiments/preview', data, experimentPlan.extend({ plan_hash: z.string() }), false, owner)
export const startExperiment = (data: ExperimentSelection & { request_id: string; plan_hash: string; confirm_paid_run: true }, owner: string) => post('/experiments', data, experimentResult.refine((value) => value.id === data.request_id), false, owner)
