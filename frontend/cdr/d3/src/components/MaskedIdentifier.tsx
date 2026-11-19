/**
 * Displays an identifier exactly as MASKED BY THE BACKEND (e.g. "98XXXXX123").
 *
 * The client never unmasks. A value that does not look masked (no "X", or ANY run of 7+
 * digits - stricter than the backend log-redaction rule, which ignores runs next to letters)
 * is not displayed at all - fail closed.
 */
const IDENTIFIER_LIKE = /\d{7,}/;

export function looksMasked(value: string): boolean {
  return value.length > 0 && value.includes("X") && !IDENTIFIER_LIKE.test(value);
}

export function MaskedIdentifier({ value, kind }: { value: string; kind: string }) {
  if (!looksMasked(value)) {
    return (
      <span className="identifier identifier-hidden" data-kind={kind}>
        [hidden]
      </span>
    );
  }
  return (
    <span className="identifier" data-kind={kind}>
      {value}
    </span>
  );
}
