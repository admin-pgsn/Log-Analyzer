import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { api } from '../../api/cdr-search/client'
import { useApi } from '../../hooks/cdr-search/useApi'
import { shareCase, sharedCase } from '../../lib/cdr-search/sharedCase'
import type { CaseItem, CaseList } from '../../types/cdr-search/types'

export interface CaseContextValue {
  caseId: string
  setCaseId: (id: string) => void
  cases: CaseItem[]
  casesLoading: boolean
  casesError: string | null
  reloadCases: () => Promise<void>
}

const CaseContext = createContext<CaseContextValue | null>(null)
const KEY = 'cdr.caseId'

function stored(): string {
  // The host handoff is explicit; otherwise the existing shared CDR case wins.
  try {
    const requested = new URLSearchParams(window.location.search).get('case_id')
    return requested || sharedCase() || localStorage.getItem(KEY) || ''
  } catch { return '' }
}

export function CaseProvider({ children }: { children: ReactNode }) {
  const cases = useApi<CaseList>(() => api.cases(), [])
  const [caseId, setCaseIdState] = useState<string>(stored)

  const items: CaseItem[] = cases.data?.items || []
  useEffect(() => {
    if (!cases.data) return
    if (!items.some((c) => c.case_id === caseId)) {
      setCaseIdState(items[0]?.case_id || '')
    }
  }, [cases.data]) // eslint-disable-line react-hooks/exhaustive-deps

  const value = useMemo<CaseContextValue>(() => ({
    caseId,
    setCaseId: (id: string) => {
      setCaseIdState(id)
      shareCase(id)
      try { localStorage.setItem(KEY, id) } catch { /* ignore */ }
    },
    cases: items,
    casesLoading: cases.loading,
    casesError: cases.error,
    reloadCases: cases.reload,
  }), [caseId, items, cases.loading, cases.error, cases.reload])

  return <CaseContext.Provider value={value}>{children}</CaseContext.Provider>
}

export function useCase(): CaseContextValue {
  const ctx = useContext(CaseContext)
  if (!ctx) throw new Error('useCase must be used inside CaseProvider')
  return ctx
}
