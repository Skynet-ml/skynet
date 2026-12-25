"use client";

import * as React from "react";
import { __NEXTAUTH } from "next-auth/react";
import { isEndingSession } from "@/shared/lib/end-session";
import { LoadingState } from "@/shared/ui/loading-state";

const FIRST_RETRY_MS = 500;
const MAX_RETRY_MS = 5000;

/** Read the session cookie's real state. Throws when the check itself fails. */
async function hasSession(signal: AbortSignal): Promise<boolean> {
  const response = await fetch("/api/auth/session", { cache: "no-store", signal });
  if (!response.ok) throw new Error(`The session check failed: ${response.status}`);
  const session: unknown = await response.json();
  return typeof session === "object" && session !== null && "user" in session;
}

/**
 * Stands in for the app while this page holds no session.
 *
 * NextAuth reports a failed session check as signed out and never asks again,
 * so one server error would leave the app open with every request refused.
 * This asks until the server answers: it then restores the session, or sends a
 * visitor who really is signed out to the login page.
 */
export function SessionGate() {
  React.useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = FIRST_RETRY_MS;

    const check = async () => {
      try {
        const signedIn = await hasSession(abort.signal);
        // A sign-out opens its own page.
        if (abort.signal.aborted || isEndingSession()) return;
        if (!signedIn) {
          const here = window.location.pathname + window.location.search;
          window.location.replace(`/login?callbackUrl=${encodeURIComponent(here)}`);
          return;
        }
        // "storage" is the one event that makes NextAuth read again after a null
        // session. `update()` would not restart its token refresh.
        await __NEXTAUTH._getSession({ event: "storage" });
      } catch {
        // The server did not answer; the next try asks again.
      }
      if (abort.signal.aborted) return;
      timer = setTimeout(() => void check(), delay);
      delay = Math.min(delay * 2, MAX_RETRY_MS);
    };
    void check();
    return () => {
      abort.abort();
      clearTimeout(timer);
    };
  }, []);

  return <LoadingState fullPage className="min-h-dvh" />;
}
