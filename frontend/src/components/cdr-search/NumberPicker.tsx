import { useEffect, useId, useState, type InputHTMLAttributes } from 'react'
import { api } from '../../api/cdr-search/client'
import { fmtNumber } from '../../lib/cdr-search/format'
import type { ActiveNumber } from '../../types/cdr-search/types'

interface ActiveNumbersState {
  for: string | null | undefined
  items: ActiveNumber[]
}

/**
 * The most active numbers of the case with their record counts (the existing "most active numbers" call).
 * Suggestions only: a failure or an empty case simply gives no suggestions, typing always works.
 */
export function useActiveNumbersState(caseId: string | null | undefined, limit = 10): { items: ActiveNumber[]; loaded: boolean } {
  const [state, setState] = useState<ActiveNumbersState>({ for: null, items: [] })
  useEffect(() => {
    if (!caseId) { setState({ for: caseId, items: [] }); return undefined }
    let live = true
    Promise.resolve()
      .then(() => api.topContacts({ case_id: caseId, limit }))
      .then((d) => { if (live) setState({ for: caseId, items: (d?.contacts || []).map((c) => ({ number: c.contact_number, count: c.total_count })) }) })
      .catch(() => { if (live) setState({ for: caseId, items: [] }) })
    return () => { live = false }
  }, [caseId, limit])
  // `loaded` is true only for the case that is selected now (not for the previous case, nor before the first answer).
  const current = state.for === caseId
  return { items: current ? state.items : [], loaded: current }
}

export function useActiveNumbers(caseId: string | null | undefined, limit = 10): ActiveNumber[] {
  return useActiveNumbersState(caseId, limit).items
}

type NumberInputProps = InputHTMLAttributes<HTMLInputElement> & { suggestions?: ActiveNumber[] }

/** Text input that suggests the case's most active numbers; any number can still be typed. */
export function NumberInput({ value, onChange, suggestions, placeholder, ...rest }: NumberInputProps) {
  const listId = useId()
  return (
    <>
      <input value={value} onChange={onChange} list={suggestions?.length ? listId : undefined}
             placeholder={placeholder || (suggestions?.length ? 'Type or pick a number' : undefined)} {...rest} />
      {suggestions && suggestions.length > 0 && (
        <datalist id={listId}>
          {suggestions.map((s) => <option key={s.number} value={s.number} label={`${s.number} · ${fmtNumber(s.count)} records`} />)}
        </datalist>
      )}
    </>
  )
}

interface SuggestedNumbersProps {
  suggestions?: ActiveNumber[]
  taken?: string[]
  onPick: (number: string) => void
  label?: string
}

/** Row of suggested numbers to add to a list (used where an input cannot offer a drop-down). */
export function SuggestedNumbers({ suggestions, taken = [], onPick, label = 'Most active numbers in this case' }: SuggestedNumbersProps) {
  const free = (suggestions || []).filter((s) => !taken.includes(s.number)).slice(0, 8)
  if (!free.length) return null
  return (
    <div className="suggested" aria-label={label}>
      <span className="muted small">{label}:</span>
      {free.map((s) => (
        <button key={s.number} type="button" className="chip chip-button" onClick={() => onPick(s.number)}
                aria-label={`Add ${s.number} (${fmtNumber(s.count)} records)`}>
          + <span className="mono">{s.number}</span> <span className="muted">{fmtNumber(s.count)}</span>
        </button>
      ))}
    </div>
  )
}
