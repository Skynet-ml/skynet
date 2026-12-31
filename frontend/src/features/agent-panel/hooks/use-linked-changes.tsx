import * as React from "react";
import { toast } from "react-toastify";

import { openPaneTab } from "@/features/artifacts";
import { engineCall } from "@/features/local-engine";
import { engineHasCommit } from "@/features/local-engine/files";
import { showLinkAgain } from "@/features/pull-requests";
import {
  openInBuiltIn,
  registerPullOpener,
  registerPullReader,
  type LinkedPull,
} from "@/shared/lib/in-app-links";
import { msg } from "@/shared/lib/messages";
import { linkedCommit, pullBase, pullTarget } from "@/shared/lib/pull-links";
import { Button } from "@/shared/ui/primitives/button";

/** Show a pull request beside the chat. The link can also name a tab, a comment, a file or a commit. */
export function openPull(link: string): boolean {
  // The pane does not change for a link that it shows now.
  showLinkAgain(link);
  return openPaneTab({ kind: "pull-request", ref: link, preview: false });
}

const openOutside = (link: string) => window.open(link, "_blank", "noopener,noreferrer");

/** Open a link after a wait. A web browser then blocks a new page, so there the user clicks again. */
function openLate(link: string) {
  if (openInBuiltIn(link)) return;
  if ((window as { skynetDesktop?: unknown }).skynetDesktop) return void openOutside(link);
  toast.info(({ closeToast }) => (
    <span className="flex w-full items-center gap-3">
      <span className="min-w-0 flex-1">{msg("agent.changes.link_elsewhere")}</span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="any-pointer-coarse:min-h-11"
        onClick={() => {
          openOutside(link);
          closeToast();
        }}
      >
        {msg("agent.changes.open_link")}
      </Button>
    </span>
  ));
}

/**
 * Show the commits and the pull requests of a local chat's links in the app.
 *
 * Args:
 *   chatId: The engine chat, or null when the chat is not one.
 *   openCommit: Shows a commit of the chat's folder in the changes dialog.
 */
export function useLinkedChanges(
  chatId: string | null,
  openCommit: React.RefObject<((sha: string) => void) | null>,
) {
  React.useEffect(() => {
    if (chatId === null) return;
    // Only the newest click counts, and only while this chat is on screen.
    let newest = 0;
    const showPull = (link: string, base: string): boolean => {
      if (base.startsWith("https://github.com/")) return openPull(link);
      const click = ++newest;
      void engineCall("pullReviews", "locate", base).then(
        () => click === newest && !openPull(link) && openLate(link),
        () => click === newest && openLate(link),
      );
      return true;
    };
    const unregister = registerPullOpener((link) => {
      const click = ++newest;
      const base = pullBase(link);
      const target = base && pullTarget(link);
      const sha = linkedCommit(link);
      if (base && ((target && target.kind !== "code") || !sha)) return showPull(link, base);
      if (!sha) return false;
      void engineHasCommit(chatId, sha)
        .catch(() => false)
        .then((found) => {
          if (click !== newest) return;
          if (found && openCommit.current) openCommit.current(sha);
          else if (!base || !showPull(link, base)) openLate(link);
        });
      return true;
    });
    const unread = registerPullReader((link) =>
      engineCall<LinkedPull>("pullReviews", "glance", link, chatId),
    );
    return () => {
      newest = -1;
      unregister();
      unread();
    };
  }, [chatId, openCommit]);
}
