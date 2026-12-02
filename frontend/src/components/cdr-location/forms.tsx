/**
 * Shared form fields for the case analysis screens.
 *
 * Identifier inputs have NO `name` attribute and autocomplete is off: values live only in React
 * memory, are never written to storage, the URL or the console, and are sent only in POST JSON
 * bodies. Every form prevents native submission (which would otherwise build a query string).
 */
import { useId, type FormEvent, type ReactNode } from "react";

import type { ActiveNumber } from "./activeNumbers";

export type EntityKind = "msisdn" | "imei" | "imsi";
export type EntityDraft = { kind: EntityKind; value: string };

export const ENTITY_KINDS: EntityKind[] = ["msisdn", "imei", "imsi"];
const KIND_LABEL: Record<EntityKind, string> = { msisdn: "Phone number", imei: "IMEI", imsi: "IMSI" };

export function newEntity(): EntityDraft {
  return { kind: "msisdn", value: "" };
}

export function entityLabel(index: number, entities: Array<{ kind: string }>): string {
  const kind = entities[index]?.kind;
  return `Identifier ${index + 1}${kind ? ` (${KIND_LABEL[kind as EntityKind] ?? kind})` : ""}`;
}

/** Fixed-text validation (never repeats the value). */
export function entityProblem(entities: EntityDraft[], min: number, max: number): string | null {
  if (entities.length < min || entities.length > max) {
    return min === max
      ? `Enter exactly ${min} identifiers.`
      : `Enter between ${min} and ${max} identifiers.`;
  }
  for (const entity of entities) {
    const value = entity.value.trim();
    if (!value) return "Every identifier field must be filled in (or removed).";
    if (value.length > 32) return "An identifier is longer than 32 characters.";
  }
  return null;
}

export function entityBody(entities: EntityDraft[]): Array<{ kind: EntityKind; value: string }> {
  return entities.map((e) => ({ kind: e.kind, value: e.value.trim() }));
}

export function EntityFields({
  entities,
  onChange,
  min,
  max,
  legend = "Identifiers",
  suggestions,
  note,
}: {
  entities: EntityDraft[];
  onChange: (next: EntityDraft[]) => void;
  min: number;
  max: number;
  legend?: string;
  /** The case's most active numbers, offered while a phone number is typed (typing any other value still works). */
  suggestions?: ActiveNumber[];
  /** One short line under the legend. */
  note?: string;
}) {
  const base = useId();
  const update = (index: number, patch: Partial<EntityDraft>) =>
    onChange(entities.map((e, i) => (i === index ? { ...e, ...patch } : e)));
  return (
    <fieldset className="entity-fields">
      <legend>
        {legend}{min === 0 ? " (optional)" : min === max ? ` (exactly ${min})` : ` (${min}–${max})`}
      </legend>
      {note && <p className="hint">{note}</p>}
      {entities.length === 0 && <p className="hint">No identifiers (all case records).</p>}
      {entities.map((entity, index) => (
        <div className="entity-row" key={index}>
          <label htmlFor={`${base}-k${index}`}>Type {index + 1}</label>
          <select
            id={`${base}-k${index}`}
            value={entity.kind}
            onChange={(e) => update(index, { kind: e.target.value as EntityKind })}
          >
            {ENTITY_KINDS.map((k) => (
              <option key={k} value={k}>
                {KIND_LABEL[k]}
              </option>
            ))}
          </select>
          <label htmlFor={`${base}-v${index}`}>Identifier {index + 1}</label>
          <input
            id={`${base}-v${index}`}
            type="text"
            list={suggestions?.length && entity.kind === "msisdn" ? `${base}-s` : undefined}
            inputMode="numeric"
            autoComplete="off"
            spellCheck={false}
            maxLength={32}
            value={entity.value}
            onChange={(e) => update(index, { value: e.target.value })}
          />
          {entities.length > min && (
            <button type="button" onClick={() => onChange(entities.filter((_, i) => i !== index))}>
              Remove {index + 1}
            </button>
          )}
        </div>
      ))}
      {entities.length < max && (
        <button type="button" onClick={() => onChange([...entities, newEntity()])}>
          Add identifier
        </button>
      )}
      {suggestions && suggestions.length > 0 && (
        <datalist id={`${base}-s`}>
          {suggestions.map((s) => (
            <option key={s.number} value={s.number} label={`${s.number} · ${s.count} records`} />
          ))}
        </datalist>
      )}
    </fieldset>
  );
}

const LOCAL = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/;

/** `datetime-local` value -> ISO 8601 with the browser's UTC offset for that instant. */
export function toIsoWithOffset(local: string): string | null {
  const m = LOCAL.exec(local);
  if (!m) return null;
  const [, y, mo, d, h, mi, s = "00"] = m;
  const date = new Date(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(s));
  if (Number.isNaN(date.getTime())) return null;
  const offset = -date.getTimezoneOffset();
  const sign = offset >= 0 ? "+" : "-";
  const abs = Math.abs(offset);
  const hh = String(Math.floor(abs / 60)).padStart(2, "0");
  const mm = String(abs % 60).padStart(2, "0");
  return `${y}-${mo}-${d}T${h}:${mi}:${s}${sign}${hh}:${mm}`;
}

export type PeriodDraft = { from: string; to: string };

/** `datetime-local` value (local time, whole minutes) for a Date. */
function toLocalValue(date: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}T${p(date.getHours())}:${p(date.getMinutes())}:00`;
}

/** Default period of a screen that loads on open: the last `days` days up to now (the API allows at most 366 days). */
export function recentPeriod(days: number, now: Date = new Date()): PeriodDraft {
  const from = new Date(now.getTime());
  from.setDate(from.getDate() - days);
  return { from: toLocalValue(from), to: toLocalValue(now) };
}

export function periodBody(
  period: PeriodDraft,
): { ok: true; time_from: string; time_to: string } | { ok: false; problem: string } {
  const from = toIsoWithOffset(period.from);
  const to = toIsoWithOffset(period.to);
  if (!from || !to) return { ok: false, problem: "Enter a valid period (from and to)." };
  if (new Date(from).getTime() >= new Date(to).getTime()) {
    return { ok: false, problem: "The period end must be after its start." };
  }
  return { ok: true, time_from: from, time_to: to };
}

export function PeriodFields({
  period,
  onChange,
  required = true,
}: {
  period: PeriodDraft;
  onChange: (next: PeriodDraft) => void;
  required?: boolean;
}) {
  const base = useId();
  return (
    <fieldset className="period-fields">
      <legend>Period</legend>
      <label htmlFor={`${base}-from`}>From</label>
      <input
        id={`${base}-from`}
        type="datetime-local"
        required={required}
        value={period.from}
        onChange={(e) => onChange({ ...period, from: e.target.value })}
      />
      <label htmlFor={`${base}-to`}>To</label>
      <input
        id={`${base}-to`}
        type="datetime-local"
        required={required}
        value={period.to}
        onChange={(e) => onChange({ ...period, to: e.target.value })}
      />
    </fieldset>
  );
}

/** A form that never submits natively (no URL / query string is ever built from inputs). */
export function SafeForm({
  onSubmit,
  children,
  label,
}: {
  onSubmit: () => void;
  children: ReactNode;
  label: string;
}) {
  const handle = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onSubmit();
  };
  return (
    <form className="query-form" aria-label={label} noValidate onSubmit={handle}>
      {children}
    </form>
  );
}
