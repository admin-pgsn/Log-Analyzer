import type { ReactNode } from "react";

import { CASE_VIEW_TITLES, type CaseView } from "../../app/cdr-location/routes";
import { asArray, generatedAt } from "../../components/cdr-location/format";
import { plainNotice } from "../../components/cdr-location/Notices";

/** `title`: replaces the default "<view title> – case <id>" heading (the case is already shown in the page header). */
export function ScreenFrame({ view, caseId, children, title }: { view: CaseView | "map"; caseId: string; children: ReactNode; title?: string }) {
  const headingId = `screen-${view}-h`;
  return (
    <section className="screen" aria-labelledby={headingId} data-screen={view}>
      <h2 id={headingId}>
        {title ?? `${CASE_VIEW_TITLES[view]} – case ${caseId}`}
      </h2>
      {children}
    </section>
  );
}

/** Record ids as returned (references into the case records, never identifiers). */
export function RecordIds({ ids }: { ids: unknown }) {
  const list = asArray<unknown>(ids).filter((v): v is string => typeof v === "string");
  if (!list.length) return <span>–</span>;
  return (
    <span className="record-ids">
      {list.map((r) => (
        <code key={r}>{r}</code>
      ))}
    </span>
  );
}

export function Limitations({ items, title = "Limitations" }: { items: unknown; title?: string }) {
  const list = asArray<unknown>(items).filter((v): v is string => typeof v === "string");
  if (!list.length) return null;
  return (
    <section className="limitations" data-section="limitations">
      <h4>{title}</h4>
      <ul>
        {list.map((l, i) => (
          <li key={i}>{plainNotice(l)}</li>
        ))}
      </ul>
    </section>
  );
}

export function CountTable({ caption, data }: { caption: string; data: Array<[string, number]> }) {
  return (
    <table className="data-table compact">
      <caption>{caption}</caption>
      <tbody>
        {data.map(([k, v]) => (
          <tr key={k}>
            <th scope="row">{k}</th>
            <td>{v}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Generated({ meta }: { meta?: { generated_at?: unknown } }) {
  return <p className="generated">Generated at {generatedAt(meta?.generated_at)}.</p>;
}
