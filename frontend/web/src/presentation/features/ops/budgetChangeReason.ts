export const automaticBudgetReason = '자동 생성: AI 평가 사용량 한도 설정'

export function displayBudgetChangeReason(reason: string, source?: string) {
  return `변경 이유: ${source !== 'CLI' && reason === automaticBudgetReason ? '별도 입력 없음' : reason}`
}
