"use client";

import * as React from "react";
import { useWait } from "@/shared/hooks/use-wait";
import { askSession } from "@/shared/lib/ask-session";
import { isEndingSession } from "@/shared/lib/end-session";
import { keepHash } from "@/shared/lib/kept-hash";
import { AppSkeleton } from "@/shared/layout/app-skeleton";
import { PageLoading } from "@/shared/ui/page-loading";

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
        const promptLink = pathname === "/new";
        if (promptLink) keepHash(hash);
        window.location.replace(
          `/login?callbackUrl=${encodeURIComponent(pathname + search + (promptLink ? "" : hash))}`,
        );
        return true;
      }),
    [],
  );

  // The page goes when the server answers, so no time is learned: the line shows the time so far.
  const wait = useWait({ key: "session-check", active: true });

  return <PageLoading wait={wait} skeleton={<AppSkeleton />} />;
}
