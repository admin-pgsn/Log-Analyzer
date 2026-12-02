import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { errorMessage } from "../../api/cdr-import/apiClient";
import { getMe } from "../../api/cdr-import/importsService";
import type { Me } from "../../types/cdr-import/api";
import { shareCase, sharedCase } from "../../lib/cdr-import/sharedCase";

/** Import settings collected by the wizard; all are sent to the backend
 * (operator/format with the upload, the rest with the processing request). */
export interface ImportSettings {
  operator: string; // stored on the import
  format: "auto" | "csv" | "xls" | "xlsx" | "xml" | "asn1" | "ipdr"; // override; content still validated
  asn1Profile: string; // ASN.1 decoding profile (required for asn1 files)
  timezone: string; // IANA zone for timestamps without offset (preselected, never applied unconfirmed)
  /** The analyst confirmed `timezone` (OPEN-06). The server applies no zone without it. */
  timezoneConfirmed: boolean;
  /** The analyst changed the zone themselves: the profile proposal is not applied again. */
  timezoneTouched: boolean;
  dateFrom: string; // inclusive, compared with the timestamp as written
  dateTo: string;
  dateRangeMode: "flag" | "exclude";
  /** D/M/Y vs M/D/Y timestamps; "" = only unambiguous dates accepted. */
  dateOrder: "" | "DMY" | "MDY";
  encoding: string; // "" = auto (UTF-8 / BOM)
  delimiter: string;
  sheetName: string;
  headerRow: number; // CSV/Excel: 1-based row with the column names
  processImmediately: boolean;
}

/** Stable key for a selected file (per-file operator and mapping). */
export const fileKey = (file: File) => `${file.name}:${file.size}:${file.lastModified}`;

export const DEFAULT_SETTINGS: ImportSettings = {
  operator: "",
  format: "auto",
  asn1Profile: "",
  timezone: "", // proposed by the deployment profile (import options); must be confirmed by the analyst
  timezoneConfirmed: false,
  timezoneTouched: false,
  dateFrom: "",
  dateTo: "",
  dateRangeMode: "flag",
  dateOrder: "",
  encoding: "",
  delimiter: ",",
  sheetName: "",
  headerRow: 1,
  processImmediately: true,
};

// Wizard settings and the selected case survive a page reload (files cannot be kept).
const STORAGE_KEY = "cdr-d1-import-draft";
function loadDraft(): { settings?: Partial<ImportSettings>; selectedCase?: string } {
  try {
    return JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? "{}");
  } catch {
    return {};
  }
}
function saveDraft(settings: ImportSettings, selectedCase: string) {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({ settings, selectedCase }));
  } catch {
    // storage unavailable (private mode): settings simply are not persisted
  }
}

interface AppState {
  me: Me | null;
  authError: string | null;
  /** Cases from the token; empty with `allCases` means any case may be typed in. */
  cases: string[];
  allCases: boolean;
  selectedCase: string;
  setSelectedCase: (caseId: string) => void;
  analyst: { name: string; role: string };
  draftFiles: File[];
  setDraftFiles: (files: File[]) => void;
  settings: ImportSettings;
  setSettings: (settings: ImportSettings) => void;
  /** Per-file mapping {target: source column | null}; null = deliberately unmapped. */
  fileMappings: Record<string, Record<string, string | null>>;
  setFileMapping: (key: string, mapping: Record<string, string | null>) => void;
  /** Per-file operator for multi-operator uploads (empty = the wizard's operator). */
  fileOperators: Record<string, string>;
  setFileOperator: (key: string, operator: string) => void;
  resetDraft: () => void;
}

const AppStateContext = createContext<AppState | null>(null);

export function AppStateProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);
  const [selectedCase, setSelectedCase] = useState(() => {
    const requested = new URLSearchParams(window.location.search).get("case_id");
    return requested || sharedCase() || (loadDraft().selectedCase ?? "");
  });
  const [draftFiles, setDraftFiles] = useState<File[]>([]);
  const [settings, setSettings] = useState<ImportSettings>(
    () => ({ ...DEFAULT_SETTINGS, ...loadDraft().settings }));
  useEffect(() => saveDraft(settings, selectedCase), [settings, selectedCase]);
  useEffect(() => shareCase(selectedCase), [selectedCase]);  // FE-INT: shared case cookie
  const [fileMappings, setFileMappings] = useState<Record<string, Record<string, string | null>>>({});
  const [fileOperators, setFileOperators] = useState<Record<string, string>>({});

  useEffect(() => {
    let active = true;
    getMe()
      .then((result) => {
        if (!active) return;
        setMe(result);
        setSelectedCase((current) => current || result.case_ids[0] || "");
      })
      .catch((error: unknown) => active && setAuthError(errorMessage(error)));
    return () => { active = false; };
  }, []);

  const value = useMemo<AppState>(() => {
    const caseCount = me?.case_ids.length ?? 0;
    return {
      me,
      authError,
      cases: me?.case_ids ?? [],
      allCases: me?.all_cases ?? false,
      selectedCase,
      setSelectedCase,
      analyst: {
        name: me?.subject ?? (authError ? "Not signed in" : "Loading…"),
        role: !me ? "" : me.all_cases ? "Access: all cases"
          : me.authenticated ? `Access: ${caseCount} case${caseCount === 1 ? "" : "s"}` : "Demo session",
      },
      draftFiles,
      setDraftFiles,
      settings,
      setSettings,
      fileMappings,
      setFileMapping: (key, m) => setFileMappings((all) => ({ ...all, [key]: m })),
      fileOperators,
      setFileOperator: (key, op) => setFileOperators((all) => ({ ...all, [key]: op })),
      resetDraft: () => {
        setDraftFiles([]);
        setSettings(DEFAULT_SETTINGS);
        setFileMappings({});
        setFileOperators({});
      },
    };
  }, [me, authError, selectedCase, draftFiles, settings, fileMappings, fileOperators]);

  return <AppStateContext.Provider value={value}>{children}</AppStateContext.Provider>;
}

export function useAppState(): AppState {
  const state = useContext(AppStateContext);
  if (!state) throw new Error("useAppState must be used inside AppStateProvider");
  return state;
}
