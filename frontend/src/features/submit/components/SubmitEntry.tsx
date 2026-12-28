"use client";

import { useSession } from "next-auth/react";

import { sessionIdentity } from "@/shared/lib/session-identity";
import { LoadingState } from "@/shared/ui/loading-state";

import { UnifiedWizard } from "./v2/UnifiedWizard";

/**
 * `/submit` root: the one submission wizard, once the session is known. Its
 * setup lives in memory only; a chat's Setup tab keeps the saved draft.
 * SKY-1155 deletes this route.
 */
export function SubmitEntry() {
  const { data: session, status } = useSession();
  if (status === "loading") return <LoadingState fullPage />;
  const accountId = sessionIdentity(session) || null;
  if (accountId === null) return null;
  // Keyed by account so a sign-in switch never carries one user's setup to another.
  return <UnifiedWizard key={accountId} accountId={accountId} />;
}
