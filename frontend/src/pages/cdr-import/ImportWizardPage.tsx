import { ArrowLeft, ArrowRight, Clock } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { useNavigate } from "react-router";

import { Card, Checklist, type CheckLevel, ImportStepper, InfoNotice, PageHeader } from "../../components/cdr-import/ui";
import { DEMO_OPERATORS } from "../../demo/cdr-import/demoData";
import { useAsync } from "../../hooks/cdr-import/useAsync";
import { IS_DEMO_DATA, getImportOptions } from "../../api/cdr-import/importsService";
import { type ImportSettings, useAppState } from "../../state/cdr-import/AppState";
import { fileExtension } from "../../lib/cdr-import/format";
import { describeZone, zoneChangeNotice } from "../../lib/cdr-import/timezone";
import { relevantFileSettings } from "../../lib/cdr-import/previewValidation";

// The two supported profiles first (the deployment profile proposes one; confirmation is always
// required), then UTC. No other zone is promoted.
const COMMON_TIMEZONES = ["Asia/Kolkata", "Asia/Kathmandu", "UTC"];
// Full IANA list where the browser provides it; the backend validates the name.
const TIMEZONES: string[] = (() => {
  const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
  const all = intl.supportedValuesOf?.("timeZone") ?? [];
  return [...new Set([...COMMON_TIMEZONES, ...all])];
})();
const ENCODINGS: Array<[string, string]> = [["", "Auto (UTF-8 / BOM)"], ["utf-8", "UTF-8"],
  ["utf-16", "UTF-16"], ["cp1252", "Windows-1252"], ["latin-1", "ISO-8859-1"]];
const DELIMITERS: Array<[string, string]> = [[",", "Comma ( , )"], [";", "Semicolon ( ; )"],
  ["\t", "Tab"], ["|", "Pipe ( | )"]];

function Field({ id, label, help, children }: { id: string; label: ReactNode; help?: string; children: ReactNode }) {
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children}
      {help && <span className="help">{help}</span>}
    </div>
  );
}

export function ImportWizardPage() {
  const navigate = useNavigate();
  const { settings, setSettings, draftFiles, selectedCase } = useAppState();
  const { data: options } = useAsync(getImportOptions, []);
  const [headerText, setHeaderText] = useState(String(settings.headerRow));
  const [tzNotice, setTzNotice] = useState<string | null>(null);
  // "Advanced file settings" start collapsed; they open by themselves when one of them is already set or invalid.
  const [advOpen, setAdvOpen] = useState(() =>
    Boolean(
      settings.dateFrom || settings.dateTo || settings.dateOrder || settings.encoding
      || settings.delimiter !== "," || settings.headerRow !== 1 || settings.sheetName,
    ),
  );
  // The deployment profile PROPOSES a source zone; it is preselected only until the analyst picks
  // one, and it is never confirmed for them.
  const proposedZone = options?.default_source_timezone ?? "";
  useEffect(() => {
    if (proposedZone && !settings.timezone && !settings.timezoneConfirmed && !settings.timezoneTouched) {
      setSettings({ ...settings, timezone: proposedZone, timezoneConfirmed: false });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [proposedZone, settings.timezone, settings.timezoneTouched]);
  const zone = describeZone(settings.timezone);
  const isConfirmed = Boolean(settings.timezone) && settings.timezoneConfirmed;
  const operators = options?.operators?.length ? options.operators : IS_DEMO_DATA ? DEMO_OPERATORS : [];
  const formats = (options?.format_overrides ?? ["auto", "csv", "xls", "xlsx", "xml"]) as ImportSettings["format"][];
  const set = <K extends keyof ImportSettings>(key: K, value: ImportSettings[K]) =>
    setSettings({ ...settings, [key]: value });

  const fileFormats = new Set(draftFiles.map((f) => fileExtension(f.name)));
  const hasCsv = settings.format === "csv" || (settings.format === "auto" && fileFormats.has("csv"));
  const hasExcel = ["xls", "xlsx"].includes(settings.format)
    || (settings.format === "auto" && (fileFormats.has("xls") || fileFormats.has("xlsx")));
  const hasRange = Boolean(settings.dateFrom || settings.dateTo);
  const allowedExtensions = options?.allowed_file_extensions ?? [];
  const hasAsn1 = settings.format === "asn1" || (settings.format === "auto" && fileFormats.has("asn1"));
  const asn1Profiles = (options?.asn1_profiles ?? []).filter((p) => !p.error);
  const needsProfile = hasAsn1 && !settings.asn1Profile;
  const needsOverride = settings.format === "auto" && allowedExtensions.length > 0
    && draftFiles.some((f) => !allowedExtensions.includes(fileExtension(f.name)));
  const dateRangeInvalid = Boolean(settings.dateFrom && settings.dateTo && settings.dateFrom > settings.dateTo);
  // Only the settings that apply to the selected files/format are shown.
  const show = relevantFileSettings(settings.format, [...fileFormats]);

  const tzOk = Boolean(settings.timezone) && settings.timezoneConfirmed;
  const checks: Array<{ level: CheckLevel; text: string }> = [
    draftFiles.length ? { level: "ok", text: `${draftFiles.length} file(s) ready for case ${selectedCase || "—"}.` }
      : { level: "warn", text: "No files chosen yet. Go back to add files." },
    selectedCase ? { level: "ok", text: "A case is selected." } : { level: "bad", text: "Select a case." },
    needsOverride ? { level: "bad", text: "Some files are not recognised by their name: choose their format." }
      : { level: "ok", text: "File formats are recognised." },
    needsProfile ? { level: "bad", text: "An ASN.1 profile is required for these files." } : { level: "ok", text: "File settings are complete." },
    dateRangeInvalid ? { level: "bad", text: "The start date must be before the end date." } : { level: "ok", text: "Date range is valid." },
    tzOk ? { level: "ok", text: `Timezone confirmed: ${settings.timezone}.` }
      : { level: "warn", text: "Timezone not confirmed: call times without an offset will not be converted and such files cannot be processed." },
  ];

  return (
    <>
      <PageHeader
        title="Import settings"
        description="Step 2 of 4 · Describe the source and how the files should be read."
        crumbs={[{ label: "Data Import" }, { label: "Upload", to: "/upload" }, { label: "Settings" }]}
      />
      <ImportStepper current={1} />

      <div className="grid grid-sidebar">
        <div className="stack">
          <Card title="Source">
            <div className="form-grid">
              <div className="field">
                <label>Case</label>
                <div className="static-value" data-testid="wizard-case">{selectedCase || "—"}</div>
                <span className="help">Change the case with the Case selector in the header.</span>
              </div>
              <Field id="operator" label="Operator" help="Default for every file; set per-file operators on the Upload step.">
                <input id="operator" className="input" list="operator-options" maxLength={100}
                       value={settings.operator} placeholder="Select or type the source operator"
                       onChange={(e) => set("operator", e.target.value)} />
                <datalist id="operator-options">
                  {operators.map((o) => <option key={o} value={o} />)}
                </datalist>
              </Field>
              <Field id="format" label="File format"
                     help={settings.format === "auto" ? "Each file is read by its extension."
                       : "Override for every file; content must still match this format."}>
                <select id="format" className="select" value={settings.format}
                        onChange={(e) => set("format", e.target.value as ImportSettings["format"])}>
                  {formats.map((f) => <option key={f} value={f}>{f === "auto" ? "Auto (by extension)" : f.toUpperCase()}</option>)}
                </select>
              </Field>
              {hasAsn1 && (
                <Field id="asn1-profile" label="ASN.1 profile"
                       help={asn1Profiles.find((p) => p.name === settings.asn1Profile)?.specification
                         || "Schema, encoding and framing supplied by the team."}>
                  <select id="asn1-profile" className="select" value={settings.asn1Profile}
                          onChange={(e) => set("asn1Profile", e.target.value)}>
                    <option value="">Select profile…</option>
                    {asn1Profiles.map((p) => (
                      <option key={p.name} value={p.name}>{p.name}{p.codec ? ` (${p.codec.toUpperCase()}, ${p.framing})` : ""}</option>
                    ))}
                  </select>
                </Field>
              )}
            </div>
          </Card>

          <div className={`callout timestamps${isConfirmed ? " confirmed" : ""}`} role="group" aria-label="Timezone confirmation">
            <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
              <Clock size={18} aria-hidden />
              <div style={{ flex: 1, minWidth: 220 }}>
                <strong>{settings.timezone ? zone.title : "No source timezone selected"}</strong>
                <div>
                  {!settings.timezone
                    ? `Choose the zone of the call times below${proposedZone ? ` (this deployment proposes ${proposedZone})` : ""}. Nothing is converted until you confirm it.`
                    : isConfirmed
                      ? `Confirmed: timestamps without an offset are read as ${zone.name} and stored in UTC.`
                      : `Confirm that call times in these files are ${zone.name}. Nothing is converted until you confirm.`}
                </div>
                {settings.timezone && proposedZone && settings.timezone !== proposedZone && (
                  <div className="help">This differs from the zone proposed for this deployment ({proposedZone}).</div>
                )}
                {tzNotice && !isConfirmed && <div role="status" className="help" data-testid="timezone-change-notice">{tzNotice}</div>}
              </div>
              {!isConfirmed && (
                <button className="btn btn-primary btn-sm" type="button"
                        onClick={() => {
                          const target = settings.timezone || proposedZone;
                          if (!target) return;
                          setSettings({ ...settings, timezone: target, timezoneConfirmed: true });
                          setTzNotice(null);
                        }}
                        disabled={!settings.timezone && !proposedZone}>
                  {settings.timezone || proposedZone ? `Confirm ${settings.timezone || proposedZone}` : "Choose a timezone"}
                </button>
              )}
            </div>
            <div className="field" style={{ marginTop: 10, maxWidth: 360 }}>
              <label htmlFor="timezone">Source timezone</label>
                <select id="timezone" className="select" value={settings.timezone}
                        onChange={(e) => {
                          const next = e.target.value;
                          setTzNotice(zoneChangeNotice(settings.timezone, next, settings.timezoneConfirmed));
                          // Any change clears the confirmation: the analyst confirms the new zone again.
                          setSettings({ ...settings, timezone: next, timezoneConfirmed: false, timezoneTouched: true });
                        }}>
                  <option value="">Not specified</option>
                  {TIMEZONES.map((tz) => <option key={tz} value={tz}>{tz}</option>)}
                </select>
              <span className="help">For timestamps without an offset. Applied only after you confirm it; files with such timestamps and no confirmed zone cannot be processed.</span>
            </div>
          </div>

          <details className="advanced" open={advOpen || dateRangeInvalid} onToggle={(e) => setAdvOpen((e.currentTarget as HTMLDetailsElement).open)}>
            <summary>Advanced file settings</summary>
            <div className="form-grid">
              <Field id="date-order" label="Date order"
                     help={settings.dateOrder ? "Used for dates like 05/10/2026; ISO 8601 dates are unaffected."
                       : "Only unambiguous dates (e.g. 13/10/2026) are accepted; 05/10/2026 is rejected as ambiguous."}>
                <select id="date-order" className="select" value={settings.dateOrder}
                        onChange={(e) => set("dateOrder", e.target.value as ImportSettings["dateOrder"])}>
                  <option value="">Not specified (unambiguous only)</option>
                  <option value="DMY">Day first (DD/MM/YYYY)</option>
                  <option value="MDY">Month first (MM/DD/YYYY)</option>
                </select>
              </Field>
              <div className="field">
                <label>Date range</label>
                <div style={{ display: "flex", gap: 8 }}>
                  <input aria-label="Date from" className="input" type="date" value={settings.dateFrom}
                         onChange={(e) => set("dateFrom", e.target.value)} style={{ flex: 1 }} />
                  <input aria-label="Date to" className="input" type="date" value={settings.dateTo}
                         onChange={(e) => set("dateTo", e.target.value)} style={{ flex: 1 }} />
                </div>
                <span className="help" style={dateRangeInvalid ? { color: "var(--danger)" } : undefined}>
                  {dateRangeInvalid ? "Start date must be before end date."
                    : "Inclusive; compared with each timestamp's date as written in the source."}
                </span>
              </div>
              <Field id="range-mode" label="Outside the date range"
                     help={!hasRange ? "Used once a date range is set."
                       : settings.dateRangeMode === "flag"
                       ? "Records are kept and flagged with a warning."
                       : "Rows are rejected and listed as TIMESTAMP_OUT_OF_RANGE; the original file is unchanged."}>
                <select id="range-mode" className="select" value={settings.dateRangeMode}
                        onChange={(e) => set("dateRangeMode", e.target.value as ImportSettings["dateRangeMode"])}>
                  <option value="flag">Keep and flag</option>
                  <option value="exclude">Exclude (reject row)</option>
                </select>
              </Field>
              {show.encoding && (
                <Field id="encoding" label="Text encoding" help="CSV and XML only.">
                  <select id="encoding" className="select" value={settings.encoding}
                          onChange={(e) => set("encoding", e.target.value)}>
                    {ENCODINGS.map(([v, l]) => <option key={l} value={v}>{l}</option>)}
                  </select>
                </Field>
              )}
              {show.delimiter && (
                <Field id="delimiter" label="CSV delimiter" help={hasCsv ? "Used for the CSV files." : "Applies to CSV files only."}>
                  <select id="delimiter" className="select" value={settings.delimiter}
                          onChange={(e) => set("delimiter", e.target.value)}>
                    {DELIMITERS.map(([v, l]) => <option key={l} value={v}>{l}</option>)}
                  </select>
                </Field>
              )}
              {show.sheet && (
                <Field id="sheet" label="Excel worksheet"
                       help={hasExcel ? "Leave empty for the first sheet." : "Applies to Excel files only; empty = first sheet."}>
                  <input id="sheet" className="input" value={settings.sheetName}
                         placeholder="First worksheet" onChange={(e) => set("sheetName", e.target.value)} />
                </Field>
              )}
              {show.headerRow && (<Field id="header" label="Header row"
                     help="CSV/Excel: row with the column names; rows above it are skipped (kept in the evidence file).">
                <input id="header" className="input" type="number" min={1} max={1000} step={1}
                       value={headerText}
                       onChange={(e) => {
                         setHeaderText(e.target.value);  // allow clearing while typing
                         const n = Number(e.target.value);
                         if (Number.isInteger(n) && n >= 1 && n <= 1000) set("headerRow", n);
                       }}
                       onBlur={() => setHeaderText(String(settings.headerRow))} />
              </Field>)}
            </div>
          </details>
        </div>

        <div className="stack">
          <Card title="Ready to continue?">
            <Checklist items={checks} />
          </Card>
          {draftFiles.length === 0 && (
            <InfoNotice>No files selected. Go back to choose files, or continue to preview the mapping step.</InfoNotice>
          )}
          <label className="checkbox">
            <input type="checkbox" checked={settings.processImmediately}
                   onChange={(e) => set("processImmediately", e.target.checked)} />
            Process files immediately after upload
          </label>
          <div className="actions end">
            <button className="btn" onClick={() => navigate("/upload")}><ArrowLeft size={16} />Back</button>
            {needsOverride && (
              <div className="notice notice-danger" role="alert" style={{ width: "100%" }}>
                Some files have an unsupported extension. Choose a file format above; the content is
                checked against it on upload.
              </div>
            )}
            {needsProfile && (
              <div className="notice notice-danger" role="alert" style={{ width: "100%" }}>
                {asn1Profiles.length ? "Select the ASN.1 profile that matches these files."
                  : "No ASN.1 profile is configured (ASN1_PROFILE_DIR). The team must supply the operator's ASN.1 modules."}
              </div>
            )}
            <button className="btn btn-primary" disabled={dateRangeInvalid || needsOverride || needsProfile} onClick={() => navigate("/import/mapping")}>
              Continue to mapping <ArrowRight size={16} />
            </button>
          </div>
        </div>
      </div>
    </>
  );
}
