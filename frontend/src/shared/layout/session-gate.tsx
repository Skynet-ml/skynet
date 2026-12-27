"use client";

import * as React from "react";
import { askSession } from "@/shared/lib/ask-session";
import { isEndingSession } from "@/shared/lib/end-session";
import { LoadingState } from "@/shared/ui/loading-state";

/**
 * Stands in for the app while this page holds no session.
 *
 * One server error at the page load looks like a signed-out visit, so this asks
 * until the server answers: it then restores the session, or sends a visitor
 * who really is signed out to the login page.
 */
export function SessionGate() {
  React.useEffect(
    () =>
      askSession(() => {
        // A sign-out opens its own page; if it fails, the next check decides.
        if (isEndingSession()) return false;
        const { pathname, search, hash } = window.location;
        window.location.replace(`/login?callbackUrl=${encodeURIComponent(pathname + search + hash)}`);
        return true;
      }),
    [],
  );

  return <LoadingState fullPage className="min-h-dvh" />;
}
