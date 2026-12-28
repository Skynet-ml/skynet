"use client";

import * as React from "react";
import { useWait } from "@/shared/hooks/use-wait";
import { askSession } from "@/shared/lib/ask-session";
import { isEndingSession } from "@/shared/lib/end-session";
import { msg } from "@/shared/lib/messages";
import { LoadingState } from "@/shared/ui/loading-state";
import { WaitProgress } from "@/shared/ui/wait-progress";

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
        window.location.replace(
          `/login?callbackUrl=${encodeURIComponent(pathname + search + hash)}`,
        );
        return true;
      }),
    [],
  );

  // The page goes when the server answers, so no time is learned: the line shows the time so far.
  const wait = useWait({ key: "session-check", active: true });

  return (
    <div className="relative">
      <LoadingState fullPage className="min-h-dvh" />
      <div className="absolute inset-x-0 top-1/2 mt-12 flex justify-center px-4">
        <WaitProgress wait={wait} label={msg("share.loading")} />
      </div>
    </div>
  );
}
