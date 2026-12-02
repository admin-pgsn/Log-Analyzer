import { createContext, useCallback, useContext, useState, type ReactNode } from 'react'
import RecordsDrawer from '../../components/cdr-search/RecordsDrawer'
import type { EvidenceRequest } from '../../types/cdr-search/types'

export type OpenRecords = (request: EvidenceRequest) => void

const EvidenceContext = createContext<OpenRecords | null>(null)

/**
 * Lets any analytical view open the CDR records that support a finding.
 * openRecords({ title, recordIds }) or openRecords({ title, filters }).
 */
export function EvidenceProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState<EvidenceRequest | null>(null)
  const openRecords = useCallback<OpenRecords>((req) => setRequest(req), [])
  return (
    <EvidenceContext.Provider value={openRecords}>
      {children}
      {request && <RecordsDrawer request={request} onClose={() => setRequest(null)} />}
    </EvidenceContext.Provider>
  )
}

export function useEvidence(): OpenRecords {
  return useContext(EvidenceContext) || (() => {})
}
