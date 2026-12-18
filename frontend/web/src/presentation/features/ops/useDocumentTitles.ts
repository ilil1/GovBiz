import { useEffect, useState } from 'react'
import { createSupportProgramClient } from '@govbiz/shared/data/api/supportProgramClient'
import { getCoreApiBaseUrl } from '../../../data/api/coreApiConfig'
import { catalogSourceLabels } from '../../../domain/entities/SupportProgramCatalog'

// 공개 공고 조회 실패가 운영자 세션을 변경하지 않도록 기존 검증 계약과 별도의 fetch를 사용한다.
const publicProgramClient = createSupportProgramClient({ baseUrl: getCoreApiBaseUrl, credentials: 'include', fetch: (...args) => globalThis.fetch(...args) })

const documentIdentity = (value: string) => {
  const match = /^([A-Z][A-Z0-9_]{0,63}):(.{1,255})$/u.exec(value)
  if (!match || match[2].trim() !== match[2] || /\p{C}/u.test(match[2])) return null
  return { sourceCode: match[1], sourceProgramId: match[2] }
}
export const documentLabel = (value: string) => {
  if (!value) return ''
  const identity = documentIdentity(value)
  if (!identity) return `공고 식별자 ${value}`
  const source = (catalogSourceLabels as Record<string, string>)[identity.sourceCode] ?? `출처 ${identity.sourceCode}`
  return `${source} · 공고 번호 ${identity.sourceProgramId}`
}

export function useDocumentTitles(rows: readonly { source_document_id: string | null }[] | undefined) {
  const [documentTitles, setDocumentTitles] = useState<Record<string, string>>({})
  useEffect(() => {
    const controller = new AbortController()
    setDocumentTitles({})
    const ids = [...new Set((rows ?? []).map((sample) => sample.source_document_id ?? ''))].filter((id) => {
      const identity = documentIdentity(id)
      return identity && Object.prototype.hasOwnProperty.call(catalogSourceLabels, identity.sourceCode)
    })
    let cursor = 0
    const load = async () => {
      while (!controller.signal.aborted && cursor < ids.length) {
        const id = ids[cursor++]
        const identity = documentIdentity(id)!
        try {
          const detail = await publicProgramClient.getDetail(identity, controller.signal)
          const title = detail?.title.trim()
          if (!controller.signal.aborted && title) setDocumentTitles((current) => ({ ...current, [id]: title }))
        } catch {
          // 현재 공고를 조회할 수 없어도 저장된 표본과 식별자는 그대로 보여준다.
        }
      }
    }
    void Promise.all(Array.from({ length: Math.min(4, ids.length) }, () => load()))
    return () => controller.abort()
  }, [rows])
  return documentTitles
}
