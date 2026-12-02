import { useState, type ReactNode } from 'react'
import { Table2, BarChart3 } from 'lucide-react'
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { fmtNumber } from '../../lib/cdr-search/format'
import type { ChartRow } from '../../types/cdr-search/types'

// Series colours come from CSS tokens (validated categorical slots 1–3; see styles.css).
export const SERIES = ['var(--series-1)', 'var(--series-2)', 'var(--series-3)']

const legendText = (v: ReactNode) => <span style={{ color: 'var(--text-secondary)' }}>{v}</span>
const axis = { stroke: 'var(--axis)', tick: { fill: 'var(--text-muted)', fontSize: 12 }, tickLine: false }
const tooltipStyle = {
  contentStyle: { background: 'var(--surface-1)', border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)' },
  labelStyle: { color: 'var(--text-primary)', fontWeight: 600 },
  itemStyle: { color: 'var(--text-secondary)' },
  cursor: { stroke: 'var(--axis)', fill: 'var(--hover)' },
}

export interface ChartSeries {
  key: string
  label: string
}

interface ChartCardProps {
  title: ReactNode
  data?: ChartRow[] | null
  xKey: string
  xLabel?: string
  series: ChartSeries[]
  kind?: 'bar' | 'line'
  stacked?: boolean
  height?: number
  note?: ReactNode
  toolbar?: ReactNode
}

/**
 * Chart card with a table-view toggle (accessibility: data is never colour-only).
 * series: [{ key, label }]
 */
export function ChartCard({ title, data, xKey, xLabel, series, kind: wantedKind = 'bar', stacked = false, height = 260, note, toolbar }: ChartCardProps) {
  const [table, setTable] = useState(false)
  // A line needs at least a few points to read as a trend; otherwise use bars.
  const kind = wantedKind === 'line' && (data?.length || 0) < 3 ? 'bar' : wantedKind
  const rows: ChartRow[] = data || []
  const empty = !rows.length || rows.every((d) => series.every((s) => !d[s.key]))
  return (
    <section className="card chart-card">
      <header className="card-head">
        <h2>{title}</h2>
        {(toolbar || !empty) && (
          <div className="row">
            {toolbar}
            {!empty && (
              <button className="btn btn-sm" onClick={() => setTable((t) => !t)} aria-pressed={table}>
                {table ? <BarChart3 size={14} aria-hidden="true" /> : <Table2 size={14} aria-hidden="true" />}
                {table ? 'Chart' : 'Table'}
              </button>
            )}
          </div>
        )}
      </header>
      {empty ? <p className="muted">No data for this chart.</p> : table ? (
        <div className="table-wrap chart-table">
          <table className="table">
            <thead><tr><th scope="col">{xLabel || xKey}</th>{series.map((s) => <th key={s.key} scope="col" className="num">{s.label}</th>)}</tr></thead>
            <tbody>{rows.map((d) => (
              <tr key={String(d[xKey])}><td>{d[xKey]}</td>{series.map((s) => <td key={s.key} className="num">{fmtNumber(d[s.key])}</td>)}</tr>
            ))}</tbody>
          </table>
        </div>
      ) : (
        <div style={{ width: '100%', height }} role="img" aria-label={`${title} chart`}>
          <ResponsiveContainer>
            {kind === 'line' ? (
              <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
                <CartesianGrid stroke="var(--grid)" vertical={false} />
                <XAxis dataKey={xKey} {...axis} />
                <YAxis allowDecimals={false} {...axis} width={40} />
                <Tooltip {...tooltipStyle} />
                {series.length > 1 && <Legend wrapperStyle={{ fontSize: 12 }} formatter={legendText} />}
                {series.map((s, i) => (
                  <Line key={s.key} type="monotone" dataKey={s.key} name={s.label} stroke={SERIES[i % 3]}
                        strokeWidth={2} dot={rows.length < 40 ? { r: 4, strokeWidth: 2, stroke: 'var(--surface-1)', fill: SERIES[i % 3] } : false}
                        activeDot={{ r: 5 }} isAnimationActive={false} />
                ))}
              </LineChart>
            ) : (
              <BarChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }} barCategoryGap="20%">
                <CartesianGrid stroke="var(--grid)" vertical={false} />
                <XAxis dataKey={xKey} {...axis} />
                <YAxis allowDecimals={false} {...axis} width={40} />
                <Tooltip {...tooltipStyle} />
                {series.length > 1 && <Legend wrapperStyle={{ fontSize: 12 }} formatter={legendText} />}
                {series.map((s, i) => (
                  <Bar key={s.key} dataKey={s.key} name={s.label} fill={SERIES[i % 3]} stackId={stacked ? 'a' : undefined}
                       stroke="var(--surface-1)" strokeWidth={stacked ? 1 : 0}
                       radius={!stacked || i === series.length - 1 ? [4, 4, 0, 0] : 0} isAnimationActive={false} />
                ))}
              </BarChart>
            )}
          </ResponsiveContainer>
        </div>
      )}
      {note && <p className="muted small">{note}</p>}
    </section>
  )
}

export interface SplitPart {
  label: string
  value: number
}

/** Horizontal share bar for two-part splits (day/night, weekday/weekend). */
export function SplitBar({ parts }: { parts: SplitPart[] }) {
  const total = parts.reduce((a, p) => a + (p.value || 0), 0)
  return (
    <div>
      <div className="split" role="img" aria-label={parts.map((p) => `${p.label}: ${p.value}`).join(', ')}>
        {parts.map((p, i) => total > 0 && p.value > 0 && (
          <span key={p.label} style={{ width: `${(100 * p.value) / total}%`, background: SERIES[i % 3] }} />
        ))}
      </div>
      <ul className="legend">
        {parts.map((p, i) => (
          <li key={p.label}><span className="swatch" style={{ background: SERIES[i % 3] }} />
            {p.label}: <strong>{fmtNumber(p.value)}</strong>{total ? ` (${((100 * p.value) / total).toFixed(1)}%)` : ''}</li>
        ))}
      </ul>
    </div>
  )
}
