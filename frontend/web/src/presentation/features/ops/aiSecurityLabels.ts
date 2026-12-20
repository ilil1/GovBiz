import type { SecurityEvent, SecurityVerdict } from '../../../data/api/aiSecurityApi'

export const featureNames: Record<SecurityEvent['feature'], string> = {
  GOV_AGENT: 'Gov 에이전트', SEARCH: '공고 검색', EVIDENCE: '공고 근거 답변', ASSISTANT: 'AI 도우미',
  APPLICATION: '신청 준비', COMBINATION: '중복 지원 검토', INDEX: '공고 색인', OTHER: '기타',
}
export const stageNames: Record<SecurityEvent['stage'], string> = {
  INPUT: '사용자 입력', DOCUMENT: '공고·신청 자료', TOOL_CALL: '도구 호출', TOOL: '도구 결과', OUTPUT: '최종 답변',
}
export const reasonNames: Record<SecurityEvent['reason'], string> = {
  INSTRUCTION: '지시 변경·내부 지침 노출', CREDENTIAL: '인증정보', PERSONAL: '답변 내 개인정보',
  TOOL_NOT_ALLOWED: '미등록 도구 호출', INVALID_ARGS: '도구 인자 형식 오류',
  POLICY: '기타 도구 호출·응답 규칙 위반',
}
export const engineNames: Record<SecurityEvent['engine'], string> = {
  NEMO: 'NeMo Guardrails', PRESIDIO: 'Presidio', GOVBIZ: 'GovBiz 자체 규칙', CHEEZONE: 'CheezOne',
}
export const verdictNames: Record<SecurityVerdict, string> = {
  CONFIRMED: '정상 차단', FALSE_POSITIVE: '오탐', DEFERRED: '판단 보류',
}
export const reviewNames = { PENDING: '미검토', ...verdictNames }
export const detectionVerdicts = { ...verdictNames, CONFIRMED: '정상 탐지' }
export const detectionReviews = { PENDING: '미검토', ...detectionVerdicts }
export function seoulTime(value: string) {
  return new Date(value).toLocaleString('sv-SE', { timeZone: 'Asia/Seoul' })
}
export function number(value: number) {
  return value.toLocaleString('ko-KR')
}
export function rate(blocked: number, checks: number) {
  if (!checks) return '—'
  if (blocked > 0 && blocked / checks < 0.0001) return '0.01% 미만'
  return (blocked / checks * 100).toLocaleString('ko-KR', { maximumFractionDigits: 2 }) + '%'
}
