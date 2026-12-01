"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Books, GitDiff, Pulse, X } from "@/shared/ui/icons";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";

import { useArtifactJobs } from "../hooks/use-artifact-jobs";
import { CHANGES_TAB, JOBS_TAB, LIBRARY_TAB, useArtifactPane, useUiLibrary, type PaneTab } from "../hooks/use-artifacts";
import { ArtifactPane } from "./ArtifactPane";
import { JobsTab } from "./JobsTab";
import { LibraryList } from "./LibraryList";
import { ShareNotice } from "./ShareNotice";

/**
 * One artifact full screen, as a modal dialog: focus moves into it and stays
 * there, and Escape or the back control closes it. The phone pane and a chat
 * card with no pane on screen use it.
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
  onSendError?: (prompt: string) => void;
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

/**
 * The right pane's host: the Changes tab, the Background tab when the chat
 * has a job or a run, the Artifacts tab when the user has a saved UI or a
 * received share (SKY-1057), then one tab for each open artifact. With none of
 * them it shows Changes alone, as before. At
 * phone width there is no tab row: an artifact opens full screen, with a
 * back control. The Changes pane keeps one place in the tree in every mode,
 * so it does not mount again when the switch or the width changes.
 */
export function PaneHost({
  changes,
  enabled = true,
  phone = false,
  onOpen,
  onSendError,
  onShowChat,
  conversationId = null,
}: {
  /** The Changes pane. It stays mounted while an artifact shows. */
  changes: React.ReactNode;
  /** False shows the Changes pane alone and ignores the chat's artifacts. */
  enabled?: boolean;
  phone?: boolean;
  /** An artifact opened or the agent started one, so the host shows the pane. */
  onOpen?: () => void;
  onSendError?: (prompt: string) => void;
  /** Bring the chat on screen for "Show in chat" and "Send to agent". */
  onShowChat?: () => void;
  /** The chat whose jobs and runs the Background tab lists; null shows no Background tab. */
  conversationId?: string | null;
}) {
  const root = React.useRef<HTMLDivElement>(null);
  const [state, dispatch] = useArtifactPane(onOpen, enabled, root);
  // A window that narrows to a phone opens no dialog by itself; only a later open shows one.
  const [wasPhone, setWasPhone] = React.useState(phone);
  if (wasPhone !== phone) {
    setWasPhone(phone);
    if (phone && state.selected !== CHANGES_TAB) dispatch({ type: "select", key: CHANGES_TAB });
  }
  const tabs = enabled ? state.tabs : [];
  const selected: PaneTab | undefined = tabs.find((t) => t.key === state.selected);
  const select = (key: string) => dispatch({ type: "select", key });
  const [jobDetail, setJobDetail] = React.useState<string | null>(null);
  const background = useArtifactJobs(
    conversationId,
    enabled && !phone,
    state.selected === JOBS_TAB,
    (jobId) => {
      setJobDetail(jobId);
      dispatch({ type: "select", key: JOBS_TAB });
      onOpen?.();
    },
    root,
  );
  const hasBackground = enabled && !phone && (background.jobs.length > 0 || background.runs.length > 0);
  const jobsShown = hasBackground && state.selected === JOBS_TAB;
  const library = useUiLibrary(enabled && !phone);
  const hasLibrary = enabled && !phone && (library.entries.length > 0 || library.shares.length > 0);
  const libraryShown = hasLibrary && state.selected === LIBRARY_TAB;
  // A fixed tab that goes away while selected would leave no tab current. Only a tab
  // that goes away counts: a Details click selects Background before its list loads.
  const [hadTabs, setHadTabs] = React.useState({ background: hasBackground, library: hasLibrary });
  if (hadTabs.background !== hasBackground || hadTabs.library !== hasLibrary) {
    setHadTabs({ background: hasBackground, library: hasLibrary });
    const gone =
      (hadTabs.background && !hasBackground && state.selected === JOBS_TAB) ||
      (hadTabs.library && !hasLibrary && state.selected === LIBRARY_TAB);
    if (gone) dispatch({ type: "select", key: CHANGES_TAB });
  }
  // A close removes the focused button with its tab, so focus moves to the selected tab after it.
  const refocus = React.useRef(false);
  const changesPane = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (!refocus.current) return;
    refocus.current = false;
    const current = root.current?.querySelector<HTMLElement>('[role="group"] [aria-current="true"]');
    (current ?? changesPane.current)?.focus();
  });
  // The dialog is a portal, so a step that goes hidden would leave it over the next step.
  // The agent can move the wizard while the dialog is open.
  const dialogOpen = phone && Boolean(selected);
  React.useEffect(() => {
    if (!dialogOpen) return;
    const watch = new MutationObserver(() => {
      if (root.current?.closest("[hidden]")) dispatch({ type: "select", key: CHANGES_TAB });
    });
    watch.observe(document.body, { attributes: true, attributeFilter: ["hidden"], subtree: true });
    return () => watch.disconnect();
  }, [dialogOpen, dispatch]);
  const onVersion = (version: number | null) =>
    selected && dispatch({ type: "version", key: selected.key, version });
  const onTitle = (title: string) => selected && dispatch({ type: "title", key: selected.key, title });

  const tabClass = (active: boolean) =>
    cn(
      "flex h-7 max-w-48 shrink-0 cursor-pointer items-center gap-1.5 rounded-md text-xs font-medium transition-colors",
      active ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
    );
  return (
    <div ref={root} className="flex h-full min-h-0 flex-col">
      {/* A group of buttons, not a tablist: a tablist may hold only tabs, and each tab has a close button. */}
      {!phone && (tabs.length > 0 || hasBackground || hasLibrary) && (
        <div
          role="group"
          aria-label={msg("artifacts.tabs")}
          className="flex h-10 shrink-0 items-center gap-1 overflow-x-auto border-b border-border/60 px-2"
        >
          <button
            type="button"
            aria-current={state.selected === CHANGES_TAB || undefined}
            className={cn(tabClass(state.selected === CHANGES_TAB), "px-2.5")}
            onClick={() => select(CHANGES_TAB)}
          >
            <GitDiff className="size-3.5" aria-hidden />
            {msg("submit.agentic_ide.changes_tab")}
          </button>
          {hasBackground && (
            <button
              type="button"
              aria-current={jobsShown || undefined}
              className={cn(tabClass(jobsShown), "px-2.5")}
              onClick={() => {
                setJobDetail(null);
                select(JOBS_TAB);
              }}
            >
              <Pulse className="size-3.5" aria-hidden />
              {background.running > 0
                ? formatMsg("artifacts.jobs_tab.label_running", { count: background.running })
                : msg("artifacts.jobs_tab.label")}
              {background.dot && !jobsShown && (
                <span data-ended-dot className="size-1.5 rounded-full bg-primary">
                  <span className="sr-only">{msg("artifacts.jobs_tab.ended")}</span>
                </span>
              )}
            </button>
          )}
          {hasLibrary && (
            <button
              type="button"
              aria-current={libraryShown || undefined}
              className={cn(tabClass(libraryShown), "px-2.5")}
              onClick={() => select(LIBRARY_TAB)}
            >
              <Books className="size-3.5" aria-hidden />
              {msg("artifacts.library.tab")}
              {library.shares.length > 0 && !libraryShown && (
                <span data-share-dot className="size-1.5 rounded-full bg-primary">
                  <span className="sr-only">{msg("artifacts.library.new_share")}</span>
                </span>
              )}
            </button>
          )}
          {tabs.map((tab) => {
            const name = tab.title || msg("artifacts.untitled");
            const active = state.selected === tab.key;
            return (
              <div key={tab.slot} className={cn(tabClass(active), "ps-2.5 pe-1")}>
                <button
                  type="button"
                  aria-current={active || undefined}
                  className="min-w-0 truncate"
                  onClick={() => select(tab.key)}
                >
                  {name}
                </button>
                <button
                  type="button"
                  aria-label={formatMsg("artifacts.close_tab", { title: name })}
                  className="flex size-5 shrink-0 items-center justify-center rounded hover:bg-accent"
                  onClick={() => {
                    refocus.current = true;
                    dispatch({ type: "close", key: tab.key });
                  }}
                >
                  <X className="size-3" aria-hidden />
                </button>
              </div>
            );
          })}
        </div>
      )}
      {/* With the last artifact closed there is no tab row, so the Changes pane takes the focus. */}
      <div
        ref={changesPane}
        tabIndex={-1}
        className={cn("min-h-0 flex-1 outline-none", ((selected && !phone) || jobsShown || libraryShown) && "hidden")}
      >
        {changes}
      </div>
      {jobsShown && (
        <div className="flex min-h-0 flex-1 flex-col">
          <JobsTab
            jobs={background.jobs}
            runs={background.runs}
            detailId={jobDetail}
            onDetail={setJobDetail}
            onChanged={background.refresh}
          />
        </div>
      )}
      {libraryShown && (
        <div className="flex min-h-0 flex-1 flex-col">
          <LibraryList
            entries={library.entries}
            conversationId={conversationId}
            notices={library.shares.map((share) => (
              <ShareNotice key={share.id} share={share} />
            ))}
          />
        </div>
      )}
      {selected && !phone && (
        <div className="min-h-0 flex-1">
          <ArtifactPane
            key={selected.slot}
            tab={selected}
            onVersion={onVersion}
            onTitle={onTitle}
            onSendError={onSendError}
            onShowChat={(show) => {
              onShowChat?.();
              if (show) requestAnimationFrame(show);
            }}
          />
        </div>
      )}
      {/* The dialog stays open from one tab to the next, so it keeps the element to give focus back to. */}
      {selected && phone && (
        <ArtifactDialog
          tab={selected}
          onClose={() => select(CHANGES_TAB)}
          onVersion={onVersion}
          onTitle={onTitle}
          onSendError={onSendError}
          onShowChat={onShowChat}
        />
      )}
    </div>
  );
}
