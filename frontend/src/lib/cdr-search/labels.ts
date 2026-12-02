import type { LabelDef } from '../../types/cdr-search/types'

/** Analyst labels: the analyst's own designation of a number (never proven by the records). */
export const LABELS: LabelDef[] = [
  { id: 'suspect', text: 'Suspect', cls: 'lbl-suspect' },
  { id: 'associate', text: 'Associate', cls: 'lbl-associate' },
  { id: 'person_of_interest', text: 'Person of interest', cls: 'lbl-poi' },
]
export const labelOf = (id: string | null | undefined): LabelDef | undefined => LABELS.find((l) => l.id === id)
