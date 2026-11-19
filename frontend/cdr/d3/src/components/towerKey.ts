/**
 * Cell / LAC labels from a tower logical key (backend app/domain/tower_key.py):
 *   2G  "2G:<mcc>-<mnc>:LAC=<lac>:CI=<ci>"
 *   3G  "3G:<mcc>-<mnc>:LAC=<lac>:CID16=<cid>"  or  "...:UCID=<ucid>"
 *   4G/5G "4G:<mcc>-<mnc>:ECI=<eci>"  (no LAC in the key)
 * Nothing is invented: a key that does not match gives no label, and a missing LAC stays missing.
 */
export type TowerKeyInfo = { generation: string; lac: string | null; cellType: string; cell: string };

const KEY = /^([2-5]G):(\d{3})-(\d{2,3}):(?:LAC=(\d{1,5}):(CI|CID16|UCID)|(ECI|NCI))=(\d{1,11})$/;

export function parseTowerKey(key: unknown): TowerKeyInfo | null {
  if (typeof key !== "string") return null;
  const m = KEY.exec(key);
  if (!m) return null;
  return { generation: m[1], lac: m[4] ?? null, cellType: m[5] ?? m[6], cell: m[7] };
}

/** Short label, for example "LAC 2001 · CI 5" or "ECI 10001". */
export function towerLabel(key: unknown): string | null {
  const info = parseTowerKey(key);
  if (!info) return null;
  return info.lac ? `LAC ${info.lac} · ${info.cellType} ${info.cell}` : `${info.cellType} ${info.cell}`;
}
