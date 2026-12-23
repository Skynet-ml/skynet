"use client";

import type { LinkState } from "@/shared/hooks/use-linked-account";
import { msg } from "@/shared/lib/messages";
import type { ShareDialogKind } from "@/shared/lib/share-dialog-plan";
import { hostedSignInUrl } from "@/shared/lib/share-link";
import { EmptyState } from "@/shared/ui/empty-state";
import { Desktop, SignIn } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";

/**
 * Share-dialog body in the Mac app. Its UI and single-user backend live on
 * this computer only, so no link from there can work for another person. The
 * share dialogs show this notice in local mode in place of the link and people
 * controls (see shareDialogPlan); hosted mode never renders it. A Mac that
 * is not linked gets a sign-in link to the hosted app. A linked Mac is already
 * signed in, so it only learns that a local item cannot share. Only a chat gets
 * the advice to use Web mode, because an artifact has no Web version. While the
 * link loads it shows nothing, so a linked Mac never sees "sign in" flash.
 * A failed load gets the linked copy: it is true either way and claims no
 * sign-in state.
 */
export function LocalShareNotice({ kind, link }: { kind: ShareDialogKind; link: LinkState }) {
  if (link === "loading") return null;
  const linked = link !== "unlinked";
  const linkedBody = kind === "chat" ? "share.local.linked_body" : "share.local.linked_body_no_web";
  const signInUrl = linked ? null : hostedSignInUrl();
  return (
    <EmptyState
      variant="compact"
      icon={linked ? Desktop : SignIn}
      iconWrap="tile"
      title={msg(linked ? "share.local.linked_title" : "share.local.title")}
      description={msg(linked ? linkedBody : "share.local.body")}
      className="px-6 py-10"
    >
      {signInUrl && (
        <Button variant="outline" size="sm" asChild>
          <a href={signInUrl} target="_blank" rel="noopener noreferrer">
            {msg("share.local.sign_in")}
          </a>
        </Button>
      )}
    </EmptyState>
  );
}

/**
 * Placeholder for the Mac app run dialog's public-visibility row while the
 * sharing state loads, or after the load fails. The row needs that state, so
 * without this the dialog shows only the notice and the row appears late or
 * never.
 */
export function LocalVisibilityStatus({
  failed,
  onRetry,
}: {
  failed: boolean;
  onRetry: () => void;
}) {
  if (failed) {
    return (
      <div className="flex items-center justify-between gap-3 text-sm text-muted-foreground">
        <span role="alert">{msg("share.visibility.load_failed")}</span>
        <Button variant="outline" size="sm" onClick={onRetry}>
          {msg("share.visibility.retry")}
        </Button>
      </div>
    );
  }
  return (
    <div role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <Spinner className="size-4" />
      {msg("share.loading")}
    </div>
  );
}
