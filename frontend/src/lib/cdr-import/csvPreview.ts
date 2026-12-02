/**
 * Local preview of a CSV file chosen for upload (first rows only), used by the
 * mapping screen. The backend has no preview endpoint; the server re-parses and
 * re-validates every row during processing.
 */

export interface SourcePreview {
  fileName: string;
  columns: string[];
  rows: string[][];
}

/** RFC 4180-style parsing of the first `maxRows` data rows. */
export function parseCsv(text: string, delimiter = ",", maxRows = 10): { header: string[]; rows: string[][] } {
  const records: string[][] = [];
  let field = "";
  let record: string[] = [];
  let quoted = false;
  for (let i = 0; i < text.length && records.length <= maxRows; i += 1) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { field += '"'; i += 1; }
      else if (ch === '"') quoted = false;
      else field += ch;
    } else if (ch === '"' && field === "") quoted = true;
    else if (ch === delimiter) { record.push(field); field = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i += 1;
      record.push(field); field = "";
      if (record.some((v) => v !== "") || record.length > 1) records.push(record);
      record = [];
    } else field += ch;
  }
  if ((field !== "" || record.length) && records.length <= maxRows) {
    record.push(field);
    records.push(record);
  }
  const [header = [], ...rows] = records;
  return { header, rows: rows.slice(0, maxRows) };
}

const DECODER_LABELS: Record<string, string> = {
  "": "utf-8", "utf-8": "utf-8", "utf-16": "utf-16le", cp1252: "windows-1252", "latin-1": "iso-8859-1",
};

function readBytes(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === "function") return blob.arrayBuffer();
  return new Promise((resolve, reject) => {  // older engines / jsdom
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
}

export async function previewCsvFile(file: File, delimiter: string, encoding: string): Promise<SourcePreview> {
  const buffer = await readBytes(file.slice(0, 256 * 1024));
  const bytes = new Uint8Array(buffer);
  let label = DECODER_LABELS[encoding] ?? "utf-8";
  if (!encoding && bytes[0] === 0xff && bytes[1] === 0xfe) label = "utf-16le";
  const text = new TextDecoder(label).decode(bytes).replace(/^﻿/, "");
  const { header, rows } = parseCsv(text, delimiter || ",");
  return { fileName: file.name, columns: header, rows };
}
