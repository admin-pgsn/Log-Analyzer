/**
 * Shared page parts for the eight sections: summary stat cards and in-page section tabs.
 * Stat values are always computed from API responses by the caller (never invented); the tabs
 * only scroll to sections of the same page (no URL state, nothing hidden from assistive tech).
 */
import type { ReactNode } from "react";

import { Icon, type IconName } from "./Icon";

export type Stat = { label: string; value: ReactNode; hint?: string; tone?: "neutral" | "success" | "warning" | "danger"; icon?: IconName };

export function StatCards({ items, label }: { items: Stat[]; label: string }) {
  return (
    <section className="stat-cards" aria-label={label} data-section="stats">
      {items.map((s) => (
        <div key={s.label} className={`stat-card stat-${s.tone ?? "neutral"}`} data-stat={s.label}>
          {s.icon && <Icon name={s.icon} size={20} className="stat-icon" />}
          <div>
            <p className="stat-value">{s.value}</p>
            <p className="stat-label">{s.label}</p>
            {s.hint && <p className="stat-hint">{s.hint}</p>}
          </div>
        </div>
      ))}
    </section>
  );
}

/** Tab-style jump navigation between sections of one page (all sections stay rendered). */
export function JumpTabs({ label, tabs }: { label: string; tabs: Array<{ id: string; title: string }> }) {
  const go = (id: string) => {
    const target = document.getElementById(id);
    if (target && typeof target.scrollIntoView === "function") target.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  return (
    <nav className="jump-tabs" aria-label={label}>
      {tabs.map((t) => (
        <button key={t.id} type="button" className="jump-tab" onClick={() => go(t.id)}>
          {t.title}
        </button>
      ))}
    </nav>
  );
}
