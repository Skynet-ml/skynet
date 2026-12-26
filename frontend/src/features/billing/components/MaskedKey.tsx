import { MASKED_KEY_LENGTH } from "../lib/byok";

const MIN_DOTS = 4;

/** A key as quiet dots for its length, then its last characters. In a narrow row only the dots shrink. */
export function MaskedKey({ tail, length = MASKED_KEY_LENGTH }: { tail: string; length?: number }) {
  const dots = Math.max(MIN_DOTS, Math.min(length, MASKED_KEY_LENGTH) - tail.length);
  return (
    <span dir="ltr" className="flex min-w-0 items-center font-mono">
      <span
        aria-hidden
        className="min-w-0 overflow-hidden whitespace-nowrap text-muted-foreground/60"
      >
        {"•".repeat(dots)}
      </span>
      <span className="ms-1 shrink-0 font-medium text-foreground">{tail}</span>
    </span>
  );
}
