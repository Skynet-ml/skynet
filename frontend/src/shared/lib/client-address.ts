/**
 * The browser address that the backend uses to count wrong sign-in codes for
 * each client (SKY-1195).
 */

/**
 * Return the last `X-Forwarded-For` hop, or `"unknown"` when there is none.
 * The hosting proxy appends the last hop, so the browser cannot pick it.
 */
export function clientAddress(forwardedFor: string | null): string {
  const hops = (forwardedFor ?? "")
    .split(",")
    .map((hop) => hop.trim())
    .filter(Boolean);
  return hops.at(-1) ?? "unknown";
}
