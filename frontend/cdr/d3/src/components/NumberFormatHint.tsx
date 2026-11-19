/**
 * Shown under an empty result when a phone number was typed without its country code: numbers are stored in full form
 * (for example 919000000001), so a short number finds nothing. The typed value itself is never repeated.
 */
export function NumberFormatHint({ entities }: { entities: Array<{ kind: string; value: string }> }) {
  const short = entities.some((e) => e.kind === "msisdn" && e.value.replace(/\D/g, "").length > 0 && e.value.replace(/\D/g, "").length <= 10);
  if (!short) return null;
  return (
    <p className="hint" data-hint="number-format">
      Phone numbers are stored with the country code (for example 919000000001); a number typed without it finds nothing.
      Pick a number from the list, or add the country code.
    </p>
  );
}
