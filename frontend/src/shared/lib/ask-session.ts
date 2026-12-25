import { __NEXTAUTH } from "next-auth/react";

const FIRST_RETRY_MS = 500;
const MAX_RETRY_MS = 5000;
// A server that hangs must not hold the next try.
const CHECK_TIMEOUT_MS = 10_000;

/** Read the session cookie's real state. Throws when the check itself fails. */
async function hasSession(): Promise<boolean> {
  const response = await fetch("/api/auth/session", {
    cache: "no-store",
    signal: AbortSignal.timeout(CHECK_TIMEOUT_MS),
  });
  if (!response.ok) throw new Error(`The session check failed: ${response.status}`);
  const session: unknown = await response.json();
  return typeof session === "object" && session !== null && "user" in session;
}

/**
 * Ask the server for the session until it answers, and return the stop function.
 *
 * NextAuth reports a failed session check as signed out and never asks again.
 * A session that the server confirms goes back into NextAuth. `onSignedOut`
 * runs when the server says that there is none; it returns whether to stop.
 */
export function askSession(onSignedOut: () => boolean): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let delay = FIRST_RETRY_MS;

  const check = async () => {
    try {
      const signedIn = await hasSession();
      if (stopped) return;
      if (!signedIn && onSignedOut()) return;
      // "storage" is the one event that makes NextAuth read again after a null
      // session. `update()` would not restart its token refresh.
      if (signedIn) void __NEXTAUTH._getSession({ event: "storage" });
    } catch {
      // The server did not answer; the next try asks again.
    }
    if (stopped) return;
    timer = setTimeout(() => void check(), delay);
    delay = Math.min(delay * 2, MAX_RETRY_MS);
  };
  void check();
  return () => {
    stopped = true;
    clearTimeout(timer);
  };
}
