"use client";

import * as React from "react";

import type { Message } from "@/shared/ui/agent/model-parts";
import { msg } from "@/shared/lib/messages";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";

import type { PaneTab } from "../hooks/use-artifacts";
import { titleDir } from "../components/ArtifactHeader";
import { ArtifactPane } from "../components/ArtifactPane";
import type { TabProps, TabView } from "./registry";

/**
 * One artifact full screen, as a modal dialog: focus moves into it and stays
 * there, and Escape or the back control closes it. A chat card with no pane
 * on screen uses it.
 */
export function ArtifactDialog({
  tab,
  onClose,
  onVersion,
  onTitle,
  onSendError,
  onShowChat,
}: {
  tab: PaneTab;
  onClose: () => void;
  onVersion: (version: number | null) => void;
  onTitle?: (title: string) => void;
  onSendError?: (prompt: Message) => void;
  /** Bring the chat on screen for "Show in chat" and "Send to agent". */
  onShowChat?: () => void;
}) {
  // "Show in chat" and "Send to agent" close the dialog first; the scroll waits for its focus to go back.
  const showAfterClose = React.useRef<{ show?: () => void } | null>(null);
  // The dialog has no trigger, so Radix would put the focus on the body when it closes.
  const [opener] = React.useState(() =>
    typeof document === "undefined" ? null : (document.activeElement as HTMLElement | null),
  );
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        showCloseButton={false}
        aria-describedby={undefined}
        className="inset-0 flex h-dvh max-h-none w-full max-w-none flex-col gap-0 overflow-hidden rounded-none border-0 p-0 shadow-none sm:max-w-none"
        style={{ zIndex: 50 }}
        onCloseAutoFocus={(event) => {
          const after = showAfterClose.current;
          showAfterClose.current = null;
          if (after) onShowChat?.();
          if (after?.show) {
            event.preventDefault();
            requestAnimationFrame(after.show);
            return;
          }
          // A send has no card to focus, so the focus goes back as on a plain close.
          if (!opener?.isConnected) return;
          event.preventDefault();
          opener.focus();
        }}
      >
        <DialogTitle className="sr-only">{tab.title || msg("artifacts.untitled")}</DialogTitle>
        <ArtifactPane
          key={tab.slot}
          tab={tab}
          onVersion={onVersion}
          onTitle={onTitle}
          onSendError={onSendError}
          onBack={onClose}
          onShowChat={(show) => {
            showAfterClose.current = { show };
            onClose();
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

/** An Artifact tab, one per artifact (id `artifact:<id>`); the artifact pane state holds its drafts. */
export const artifactTab: TabView = {
  name: ({ artifact }: TabProps) => artifact?.title || msg("artifacts.untitled"),
  Label: ({ artifact }: TabProps) => {
    const title = artifact?.title || msg("artifacts.untitled");
    return (
      <span dir={titleDir(title)} className="min-w-0 truncate">
        {title}
      </span>
    );
  },
  Body: ({ ctx, artifact }: TabProps) =>
    artifact ? (
      <div className="min-h-0 flex-1">
        <ArtifactPane
          key={artifact.slot}
          tab={artifact}
          onVersion={(version) => ctx.onVersion(artifact.key, version)}
          onTitle={(title) => ctx.onTitle(artifact.key, title)}
          onSendError={ctx.onSendError}
          onShowChat={(show) => {
            ctx.onShowChat?.();
            if (show) requestAnimationFrame(show);
          }}
        />
      </div>
    ) : null,
};
