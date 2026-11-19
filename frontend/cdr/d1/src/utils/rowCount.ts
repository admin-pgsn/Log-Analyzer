/** Data rows of a delimited text file (line count minus the header line), read locally; null when not countable. */
const MAX_COUNT_BYTES = 200 * 1024 * 1024;

export function isCountable(name: string): boolean {
  return /\.(csv|tsv|txt)$/i.test(name);
}

async function countByStream(file: File): Promise<{ lines: number; lastByte: number }> {
  let lines = 0;
  let lastByte = 10;
  const reader = file.stream().getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    for (let i = 0; i < value.length; i += 1) if (value[i] === 10) lines += 1;
    lastByte = value[value.length - 1] ?? lastByte;
  }
  return { lines, lastByte };
}

function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

export async function countCsvRows(file: File): Promise<number | null> {
  if (!isCountable(file.name) || file.size > MAX_COUNT_BYTES) return null;
  try {
    let counted: { lines: number; lastByte: number };
    try {
      counted = await countByStream(file);
    } catch {
      const text = await readText(file);  // browsers without Blob.stream
      counted = { lines: text.split(String.fromCharCode(10)).length - 1, lastByte: text.length ? text.charCodeAt(text.length - 1) : 10 };
    }
    const lines = counted.lastByte !== 10 && file.size > 0 ? counted.lines + 1 : counted.lines;  // last line without newline
    return Math.max(0, lines - 1);
  } catch {
    return null;
  }
}
