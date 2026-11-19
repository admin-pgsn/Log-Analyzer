// Shared types of the D2 screens. Added step by step while the app moves from JavaScript to TypeScript.

/** Query parameters of an API call. Empty values are dropped by `clean` before they are sent. */
export type Params = Record<string, unknown>

/**
 * Body of an API answer. Typed loosely on purpose in step 2: the answers are tightened (one interface per endpoint) when the
 * pages that read them are converted, so every step stays small and checkable.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type ApiData = any

/** Deployment profile from GET /api/profile (display time zone and its label). */
export interface DisplayProfile {
  display_timezone?: string | null
  display_timezone_label?: string | null
  [key: string]: unknown
}

/** Analyst label of a number (never proven by the records). */
export interface LabelDef {
  id: string
  text: string
  cls: string
}

/** A node of a communication graph, as far as the layout needs it. */
export interface LayoutNode {
  id: string
}

export interface LayoutEdge {
  source: string
  target: string
}

export interface Point {
  x: number
  y: number
}

// ---- step 3: cases, evidence requests, suggestions ----

/** A case that has CDR data (GET /api/cdr/cases). */
export interface CaseItem {
  case_id: string
  record_count: number
  [key: string]: unknown
}

export interface CaseList {
  items: CaseItem[]
  [key: string]: unknown
}

/** What a finding passes to the records drawer: the ids it rests on, or the filters that find them. */
export interface EvidenceRequest {
  title?: string
  recordIds?: string[]
  filters?: Params
  truncatedNote?: string
  subtitle?: string
}

/** A number of the case with its number of records (suggestion for number inputs). */
export interface ActiveNumber {
  number: string
  count: number
}

// ---- step 4: API answers (they mirror the response models of the D2 backend, app/schemas) ----

/** One CDR record (GET /api/cdr/search items). */
export interface CdrRecord {
  record_id: string
  case_id: string
  import_id: string
  a_party: string
  b_party: string
  a_party_canonical: string | null
  b_party_canonical: string | null
  msisdn_rule_version: string | null
  start_timestamp: string
  end_timestamp: string | null
  duration_seconds: number | null
  call_type: string | null
  /** OUT / IN relative to a_party, or UNKNOWN */
  direction: string
  /** CALL / SMS / DATA / UNKNOWN */
  comm_category: string
  originator: string | null
  recipient: string | null
  imei: string | null
  imsi: string | null
  cell_id: string | null
  lac: string | null
  network_type: string | null
  source_operator: string | null
  source_file: string | null
  source_file_id: string | null
  source_row_number: number | null
  source_record_ref: string | null
}

/** One record in full (GET /api/cdr/records/{id}): an audited record-access event. */
export interface CdrRecordDetail extends CdrRecord {
  source_row: Record<string, unknown> | null
  ingested_at: string | null
}

export interface SearchResponse {
  case_id: string
  items: CdrRecord[]
  total: number
  page: number
  page_size: number
  total_pages: number
  sort_by: string
  sort_order: string
  applied_filters: Record<string, unknown>
}

export interface TopContact {
  contact_number: string
  raw_values: string[]
  incoming_count: number
  outgoing_count: number
  unknown_direction_count: number
  total_count: number
  call_count: number
  sms_count: number
  total_duration_seconds: number
  first_observed: string
  last_observed: string
  supporting_record_ids: string[]
}

export interface TopContactsResponse {
  case_id: string
  searched_number: string | null
  mode: 'contacts_of_number' | 'most_active_numbers'
  contacts: TopContact[]
}

export type AnalystLabelId = 'suspect' | 'associate' | 'person_of_interest'

export interface LinkEntity {
  id: string
  entity_type: 'number' | 'imei' | 'imsi'
  value: string
  depth: number
  is_start: boolean
  analyst_label?: AnalystLabelId | null
  analyst_label_note?: string | null
}

export interface Relationship {
  source: string
  target: string
  relationship_type: string
  observation: 'direct' | 'inferred'
  strength: number
  strength_score: number
  supporting_record_ids: string[]
  supporting_record_count: number
  first_observed: string | null
  last_observed: string | null
  traversal_depth: number
  path?: string[] | null
  path_relationship_types?: string[] | null
  caveat?: string | null
}

export interface PersonOfInterestLink {
  entity_id: string
  value: string
  analyst_label: AnalystLabelId
  analyst_label_note?: string | null
  depth: number
  observation: 'direct' | 'inferred'
  relationship_type: string
  path: string[]
  strength: number
  supporting_record_ids: string[]
  supporting_record_count: number
  caveat?: string | null
}

export interface LinksResponse {
  case_id: string
  start_entity: LinkEntity
  max_depth: number
  entities: LinkEntity[]
  direct_relationships: Relationship[]
  inferred_relationships: Relationship[]
  persons_of_interest?: PersonOfInterestLink[]
  truncated: boolean
  notes: string[]
}

/** A row of a chart: the x value plus numbers per series key. */
export type ChartRow = Record<string, string | number | null | undefined>

export type PeriodComparisonRow = {
  period_start: string
  total: number
  outgoing: number
  incoming: number
  unique_contacts: number
  change_from_previous: number | null
  change_pct: number | null
}

export interface BehaviourResponse {
  case_id: string
  number: string
  day_night_definition: { description: string; [key: string]: unknown }
  totals: {
    total_records: number
    active_days: number
    unique_contacts: number
    first_record_at: string | null
    last_record_at: string | null
    [key: string]: unknown
  }
  day_vs_night: { day: number; night: number; night_record_ids: string[]; [key: string]: unknown }
  weekday_vs_weekend: { weekday: number; weekend: number; weekend_record_ids: string[]; [key: string]: unknown }
  hourly: ChartRow[]
  weekday_distribution: ChartRow[]
  call_type_distribution: Array<{ call_type: string; total: number }>
  direction_distribution: { outgoing: number; incoming: number; unknown: number }
  daily: ChartRow[]
  period: 'week' | 'month'
  period_comparison: PeriodComparisonRow[]
  findings: Array<{ finding: string; [key: string]: unknown }>
  data_sufficiency: { message: string; [key: string]: unknown }
}

// ---- step 5, batch A: dashboard, frequency, contacts, anomalies ----

export interface Summary {
  total_records: number
  first_record_at: string | null
  last_record_at: string | null
  unique_numbers: number
  unique_cells: number
  unique_imeis?: number | null
  unique_imsis?: number | null
  outgoing_records: number
  incoming_records: number
  unknown_direction_records: number
  total_duration_seconds: number
  [key: string]: unknown
}

export interface SummaryResponse {
  case_id: string
  number: string | null
  summary: Summary
}

/** One point of a frequency series (a day, a week or a month). */
export type SeriesPoint = {
  period: string
  total: number
  incoming: number
  outgoing: number
  unknown_direction: number
  calls: number
  sms: number
  duration_seconds: number
}

/** Counts of the frequency analysis; the API sends the ones that apply. */
export interface FrequencyTotals {
  total_records?: number | null
  call_records?: number | null
  outgoing_calls?: number | null
  incoming_calls?: number | null
  calls_unknown_direction?: number | null
  outgoing_sms?: number | null
  incoming_sms?: number | null
  sms_unknown_direction?: number | null
  data_records?: number | null
  unclassified_records?: number | null
  [key: string]: unknown
}

export interface PeakInfo {
  values: string[]
  count: number
}

export interface FrequencyResponse {
  case_id: string
  number: string | null
  totals: FrequencyTotals
  duration: {
    total_call_duration_seconds: number | null
    average_call_duration_seconds: number | null
    median_call_duration_seconds: number | null
    max_call_duration_seconds: number | null
    calls_missing_duration: number
    basis: string
    [key: string]: unknown
  }
  daily: SeriesPoint[]
  weekly: SeriesPoint[]
  monthly: SeriesPoint[]
  hourly: ChartRow[]
  peaks: {
    peak_hours?: PeakInfo | null
    peak_days?: PeakInfo | null
    peak_weekdays?: PeakInfo | null
    weekday_distribution: ChartRow[]
    [key: string]: unknown
  }
  notes: string[]
}

export interface SubscriberContactStats {
  count: number
  incoming: number
  outgoing: number
  unknown_direction: number
  total_duration_seconds: number | null
  first_observed: string
  last_observed: string
  record_ids: string[]
}

export interface CommonContact {
  contact_number: string
  shared_by: number
  total_count: number
  per_subscriber: Record<string, SubscriberContactStats | null>
}

export interface CommonContactsResponse {
  case_id: string
  numbers: string[]
  min_shared: number
  common_contacts: CommonContact[]
  direct_links_between_selected: Array<{
    numbers: string[]
    count: number
    first_observed: string
    last_observed: string
    record_ids: string[]
  }>
  subscriber_totals: Record<string, number>
  notes: string[]
}

export type Severity = 'low' | 'medium' | 'high'

export interface AnomalyFinding {
  finding_id: string
  anomaly_type: string
  severity: Severity
  title: string
  description: string
  detection_reason: string
  entity: { type: string; value: string }
  observation_start: string | null
  observation_end: string | null
  supporting_record_ids: string[]
  supporting_record_count: number
  detection_method: string
  thresholds: Record<string, unknown>
  confidence: Severity
  evidence_quality: string
}

export interface AnomaliesResponse {
  case_id: string
  number: string | null
  records_evaluated: number
  findings: AnomalyFinding[]
  insufficient_data: Array<{ rule: string; reason: string }>
  rules_evaluated: Array<{ rule: string; status: string; findings: number }>
  thresholds: Record<string, unknown>
  disclaimer: string
}

// ---- step 5, batch B: search, devices, merge, call graph ----

export interface FilterOptions {
  case_id: string
  call_type: string[]
  network_type: string[]
  operator: string[]
  lac: string[]
}

export interface GeoStatus {
  available: boolean
  [key: string]: unknown
}

export type GraphNode = {
  id: string
  label: string
  raw_values: string[]
  is_focus: boolean
  observed_role: 'served_subscriber' | 'counterparty_only'
  identity_status: 'verified' | 'unverified'
  record_count: number
  in_degree: number
  out_degree: number
  analyst_label?: AnalystLabelId | null
  analyst_label_note?: string | null
  analyst_label_set_by?: string | null
  analyst_label_set_at?: string | null
}

export type GraphEdge = {
  id: string
  source: string
  target: string
  direction_known: boolean
  record_count: number
  call_count: number
  sms_count: number
  other_count: number
  total_duration_seconds: number
  first_observed: string
  last_observed: string
  record_ids: string[]
  record_ids_truncated: boolean
}

export interface GraphResponse {
  case_id: string
  focus_number: string | null
  nodes: GraphNode[]
  edges: GraphEdge[]
  truncated: boolean
  direction_note: string
  identity_note: string
}

/** An analyst label just saved on the server (what the label editor hands back to the graph). */
export interface LabelOverride {
  label: string
  note?: string | null
  set_by?: string | null
  set_at?: string | null
}

export interface LabelEvent {
  event_id: number | string
  set_at: string
  set_by: string
  label: string | null
  note?: string | null
}

export interface AssociationItem {
  value: string
  record_count: number
  first_observed: string | null
  last_observed: string | null
  supporting_record_ids: string[]
}

export interface NumberDevices {
  number: string
  imei_count: number
  imsi_count: number
  multiple_imeis: boolean
  imeis: AssociationItem[]
  imsis: AssociationItem[]
  records_without_imei: number
  timeline: Array<{ imei: string; from: string; to: string; record_count: number; first_record_id: string }>
  changes: number
}

export interface ImeiNumbers {
  imei: string
  number_count: number
  multiple_numbers: boolean
  numbers: AssociationItem[]
}

export type DeviceGraphNode = { id: string; label: string; type: 'number' | 'imei' | string }
export type DeviceGraphEdge = { id: string; source: string; target: string; record_count: number }

export interface DeviceAssociationsResponse {
  case_id: string
  number_to_imeis: NumberDevices[]
  imei_to_numbers: ImeiNumbers[]
  shared_imeis: ImeiNumbers[]
  numbers_with_multiple_imeis: string[]
  graph: { nodes: DeviceGraphNode[]; edges: DeviceGraphEdge[] }
  notes: string[]
}

interface Observed {
  first_observed: string | null
  last_observed: string | null
  supporting_record_ids: string[]
}

export interface MergeIdentity {
  number: string | null
  imei: string | null
  imsi: string | null
}

export interface MergeResponse {
  case_id: string
  totals: {
    records: number
    calls: number
    sms: number
    data: number
    total_duration_seconds: number
    numbers: number
    imeis: number
    imsis: number
    active_days: number
    first_record_at: string | null
    last_record_at: string | null
  }
  notes: string[]
  daily: Array<{ date: string; total: number }>
  identifiers: Array<Observed & { type: string; value: string; in_group: boolean; record_count: number }>
  cross_use: Array<Observed & MergeIdentity & { record_count: number }>
  switches: Array<{ at: string; changed: string[]; from: MergeIdentity; to: MergeIdentity; record_ids: string[] }>
  switches_truncated: boolean
  suggested_additions: Array<{ type: string; value: string; recorded_together_with: string[]; record_count: number; supporting_record_ids: string[] }>
  contacts: Array<Observed & { contact_number: string; total_count: number; shared_by_numbers: number; per_number: Record<string, number> }>
  internal_contacts: Array<Observed & { numbers: string[]; record_count: number }>
  towers: Array<Observed & { tower_id: string; lac: string | null; record_count: number; numbers: string[] }>
}
