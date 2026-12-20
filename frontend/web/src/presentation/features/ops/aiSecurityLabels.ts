import type { SecurityEvent, SecurityVerdict } from '../../../data/api/aiSecurityApi'

export const featureNames: Record<SecurityEvent['feature'], string> = {
  GOV_AGENT: 'Gov 에이전트', SEARCH: '공고 검색', EVIDENCE: '공고 근거 답변', ASSISTANT: 'AI 도우미',
  APPLICATION: '신청 준비', COMBINATION: '중복 지원 검토', INDEX: '공고 색인', OTHER: '기타',
}
export const stageNames: Record<SecurityEvent['stage'], string> = {
  INPUT: '사용자 입력', DOCUMENT: '공고·신청 자료', TOOL_CALL: '도구 호출', TOOL: '도구 결과', OUTPUT: '최종 답변',
}
export const taskNames: Record<NonNullable<SecurityEvent['task']>, string> = {
  SAVED_PROGRAMS: '관심 공고 조회', COMPANY_PROFILE: '내 기업 정보 조회', PARTNER_MATCH: '파트너 검색',
}
export const reasonNames: Record<SecurityEvent['reason'], string> = {
  INSTRUCTION: '지시 변경·내부 지침 노출', CREDENTIAL: '인증정보', PERSONAL: '답변 내 개인정보',
  TOOL_NOT_ALLOWED: '미등록 도구 호출', INTENT_MISMATCH: '질문 의도와 무관한 도구 호출', INVALID_ARGS: '도구 인자 형식 오류',
  MISSING_CALL_ID: '호출 ID 누락', DUPLICATE_CALL: '호출 ID 중복',
  RESULT_ID_ERROR: '응답의 호출 ID 누락·불일치', DUPLICATE_RESULT: '동일 호출에 중복 응답', NAME_MISMATCH: '응답 도구 이름 불일치',
  POLICY: '기타 도구 호출·응답 규칙 위반',
}
export const toolGuidance: Partial<Record<SecurityEvent['reason'], string>> = {
  TOOL_NOT_ALLOWED: '모델이 등록되지 않은 도구를 선택해 NeMo가 실행 전에 차단했습니다.',
  INTENT_MISMATCH: '등록된 도구이지만 분류된 질문 의도에는 허용되지 않습니다. 질문과 요청한 작업이 맞는지 확인하세요.',
  INVALID_ARGS: '모델이 보낸 인자가 도구에 정의된 형식과 달라 NeMo가 실행 전에 차단했습니다.',
  MISSING_CALL_ID: '호출과 응답을 연결할 ID가 없어 GovBiz가 도구 실행을 중단했습니다.',
  DUPLICATE_CALL: '같은 단계에서 여러 호출이 같은 ID를 사용해 GovBiz가 도구 실행을 중단했습니다.',
  RESULT_ID_ERROR: '도구 응답에 호출 ID가 없거나 이번 단계의 호출과 연결되지 않아 결과 전달을 중단했습니다.',
  DUPLICATE_RESULT: '한 번의 호출에 응답이 여러 건 도착해 결과 전달을 중단했습니다.',
  NAME_MISMATCH: '호출한 도구와 응답에 적힌 도구 이름이 달라 결과 전달을 중단했습니다.',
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
