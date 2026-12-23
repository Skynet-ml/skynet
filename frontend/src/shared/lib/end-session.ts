import { signOut } from "next-auth/react";

import { clearAllDrafts } from "./composer-draft-storage";

/**
 * Sign the browser out, delete the composer drafts and open `callbackUrl`.
 * Rejects when the sign-out failed: the user is still signed in and keeps the drafts.
 */
export async function endSession(callbackUrl: string): Promise<void> {
  // With `redirect: true` a refused sign-out looks the same as one that worked.
  const result = (await signOut({ callbackUrl, redirect: false })) as { url?: string } | undefined;
  const url = result?.url ? new URL(result.url, window.location.href) : null;
  if (!url || url.searchParams.has("error")) throw new Error("The sign-out failed");
  clearAllDrafts();
  window.location.href = url.href;
}
