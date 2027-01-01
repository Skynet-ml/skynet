"use client";

import type { LinkState } from "@/shared/hooks/use-linked-account";
import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import type { ShareDialogKind } from "@/shared/lib/share-dialog-plan";
import { hostedSignInUrl } from "@/shared/lib/share-link";
import { EmptyState } from "@/shared/ui/empty-state";
import { Desktop, Lock, SignIn } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone, Ghost, Skeleton } from "@/shared/ui/skeleton";
import { Button } from "@/shared/ui/primitives/button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { WaitProgress } from "@/shared/ui/wait-progress";

/**
 * Share-dialog body in the Mac app. Its UI and single-user backend live on
 * this computer only, so no link from there can work for another person. The
 * share dialogs show this notice in local mode in place of the link and people
 * controls (see shareDialogPlan); hosted mode never renders it. A Mac that
 * is not linked gets a sign-in link to the hosted app. A linked Mac is already
 * signed in, so it only learns that a local item cannot share. Only a chat gets
 * the advice to use Web mode, because an artifact has no Web version. While the
 * link loads it shows bones, so a linked Mac never sees "sign in" flash.
 * A failed load gets the linked copy: it is true either way and claims no
 * sign-in state.
 */
export function LocalShareNotice({ kind, link }: { kind: ShareDialogKind; link: LinkState }) {
  const wait = useWait({
    key: "linked-account",
    active: link === "loading",
    failed: link === "failed",
  });
  if (link === "loading") {
    return (
      // As tall as the linked notice, so the dialog keeps its height.
      <div className="relative">
        <LoadingState
          wait={null}
          className="min-h-[14.5rem]"
          skeleton={
            // The compact EmptyState below: a tile, one title line, three description lines.
            <div className="flex flex-col items-center gap-4 px-6 py-10">
              <Bone className="size-12" />
              <div className="flex w-full flex-col items-center gap-2">
                <Bone className="h-3.5 w-40" />
                <Bone className="h-3 w-[16rem] max-w-full" />
                <Bone className="h-3 w-[15rem] max-w-full" />
                <Bone className="h-3 w-32" />
              </div>
            </div>
          }
        />
        <WaitProgress floating wait={wait} label={msg("share.loading")} />
      </div>
    );
  }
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

/** The placeholder of a closed select in an access row. */
export function SelectBone({ width }: { width: number }) {
  return (
    <div className={TOUCH_FIELD_SM} style={{ width }}>
      <Skeleton height="100%" borderRadius={0} containerClassName="block h-full leading-none" />
    </div>
  );
}

/** The bones of a run's public-visibility row. */
export function VisibilityRowBone() {
  return (
    <SettingsRow
      icon={Lock}
      label={msg("share.visibility.label")}
      description={
        <Ghost>
          <span className="rounded-md box-decoration-clone">
            {msg("share.visibility.private_desc")}
          </span>
        </Ghost>
      }
    >
      <SelectBone width={120} />
    </SettingsRow>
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
    <SkeletonStatus>
      <VisibilityRowBone />
    </SkeletonStatus>
  );
}
