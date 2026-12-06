"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { X } from "@/shared/ui/icons";

import { useArtifactJobs } from "../hooks/use-artifact-jobs";
import {
  ARTIFACT_OPEN_EVENT,
  CHANGES_TAB,
  JOBS_TAB,
  LIBRARY_TAB,
  useArtifactPane,
  useUiLibrary,
  type ArtifactOpen,
  type PaneTab,
} from "../hooks/use-artifacts";
import { artifactTab } from "../tabs/artifact-tab";
import { changesTab } from "../tabs/changes-tab";
import { dataTab, useDatasetLink, useDatasetNames } from "../tabs/data-tab";
import { libraryTab } from "../tabs/library-tab";
import {
  closeTab,
  EMPTY_TABS,
  FIXED_KINDS,
  keepTab,
  markPaneTabShown,
  openTab,
  PANE_TAB_OPEN_EVENT,
  paneTabsSnapshot,
  SETUP_LAUNCH_EVENT,
  tabId,
  type OpenTab,
  type PaneTabs,
  type PaneTabsSnapshot,
  type TabContext,
  type TabKind,
  type TabRequest,
  type TabView,
} from "../tabs/registry";
import { setupTab } from "../tabs/setup-tab";
import { tasksTab } from "../tabs/tasks-tab";

// The record type makes every tab kind register a view.
const TAB_VIEWS: Record<TabKind, TabView> = {
  changes: changesTab,
  tasks: tasksTab,
  library: libraryTab,
  artifact: artifactTab,
  setup: setupTab,
  data: dataTab,
};

// The artifact pane state names the fixed tabs with its own keys.
const PANE_KEYS: Partial<Record<TabKind, string>> = {
  changes: CHANGES_TAB,
  tasks: JOBS_TAB,
  library: LIBRARY_TAB,
};

const FIXED_TABS: readonly OpenTab[] = FIXED_KINDS.map((kind) => ({
  id: kind,
  kind,
  ref: null,
  pinned: false,
  preview: false,
}));

const CHANGES: OpenTab = FIXED_TABS.find((t) => t.kind === "changes")!;

// An artifact tab's row id follows its slot, which a draft's takeover keeps.
const slotId = (tab: PaneTab) => `artifact:${tab.slot}`;

/** An artifact preview that an open asked for, and the row index of the preview it replaces. */
interface Preview {
  ref: string;
  at: number | null;
}

/**
 * Follow the artifact pane's tabs in the opened tabs: a new artifact tab joins at
 * the end, a closed one leaves, a saved draft gets its artifact id, and an edit
 * keeps a preview.
 *
 * Args:
 *   state: The opened tabs.
 *   artifacts: The artifact pane's tabs.
 *   preview: The artifact that opens as a preview, with the row index of the
 *     preview it replaces (null joins the end); or null.
 *
 * Returns:
 *   The new state; the same state when nothing changed.
 */
function syncArtifacts(
  state: PaneTabs,
  artifacts: readonly PaneTab[],
  preview: Preview | null,
): PaneTabs {
  const bySlot = new Map(artifacts.map((t) => [slotId(t), t]));
  let changed = false;
  const tabs: OpenTab[] = [];
  for (const t of state.tabs) {
    if (t.kind !== "artifact") {
      tabs.push(t);
      continue;
    }
    const artifact = bySlot.get(t.id);
    if (!artifact) {
      changed = true;
      continue;
    }
    const keep = t.preview && artifact.writing;
    if (t.ref !== artifact.id || keep) {
      changed = true;
      tabs.push({ ...t, ref: artifact.id, preview: keep ? false : t.preview });
    } else tabs.push(t);
  }
  for (const [id, artifact] of bySlot) {
    if (tabs.some((t) => t.id === id)) continue;
    changed = true;
    const isPreview = preview !== null && artifact.id === preview.ref;
    const row: OpenTab = { id, kind: "artifact", ref: artifact.id, pinned: false, preview: isPreview };
    // A preview that replaces another takes its place in the row.
    if (isPreview && preview.at !== null) tabs.splice(Math.min(preview.at, tabs.length), 0, row);
    else tabs.push(row);
  }
  return changed ? { ...state, tabs } : state;
}

/**
 * The chat pane (SKY-1150): a row of tabs over the selected tab's body. Changes,
 * Tasks and Library are fixed at the row's start. Setup, Data and Artifact tabs
 * follow in the order they opened, each with a close button. The same row
 * scrolls sideways on a phone. The Changes pane keeps one place in the tree, so
 * it does not mount again when another tab shows.
 */
export function PaneHost({
  changes,
  onOpen,
  onSendError,
  onShowChat,
  conversationId = null,
  chatKey = null,
  adoptedChatKey = null,
  onAdopted,
  saved = null,
  onTabsChange,
}: {
  /** The Changes pane. It stays mounted while another tab shows. */
  changes: React.ReactNode;
  /** A tab opened or the agent started an artifact, so the host shows the pane. */
  onOpen?: () => void;
  onSendError?: (prompt: string) => void;
  /** Bring the chat on screen for "Show in chat" and "Send to agent". */
  onShowChat?: () => void;
  /** The chat whose jobs and runs the Tasks tab lists; null lists none. */
  conversationId?: string | null;
  /** The chat that owns the tabs; a change closes the opened tabs. */
  chatKey?: string | null;
  /** The chat that a blank chat on screen became; its change from null keeps the opened tabs. */
  adoptedChatKey?: string | null;
  /** Called on the chat change that follows an adoption, so the adoption applies once. */
  onAdopted?: () => void;
  /** The chat's saved tabs; they join the tabs opened since the chat changed. */
  saved?: PaneTabs | null;
  /** Called with the tabs to save after each change that follows `saved`. */
  onTabsChange?: (tabs: PaneTabsSnapshot) => void;
}) {
  const root = React.useRef<HTMLDivElement>(null);
  const [state, dispatch] = useArtifactPane(onOpen, root);
  const [opened, setOpened] = React.useState<PaneTabs>(EMPTY_TABS);
  // The artifact that an open asked to show as a preview.
  const [previewId, setPreviewId] = React.useState<Preview | null>(null);
  const synced = syncArtifacts(opened, state.tabs, previewId);
  if (synced !== opened) setOpened(synced);
  // The preview applies to one open only, so a later card click opens a normal tab.
  if (previewId && synced.tabs.some((t) => t.kind === "artifact" && t.ref === previewId.ref))
    setPreviewId(null);

  // `opened.active` holds only a Setup or Data selection; the artifact pane holds the rest.
  const own = opened.tabs.find((t) => t.id === opened.active && t.kind !== "artifact");
  const selectedArtifact = state.tabs.find((t) => t.key === state.selected);
  const current: string = own
    ? own.id
    : selectedArtifact
      ? slotId(selectedArtifact)
      : state.selected === JOBS_TAB
        ? "tasks"
        : state.selected === LIBRARY_TAB
          ? "library"
          : "changes";
  // An artifact the pane selects (a draft's start, a card click) takes the selection back.
  // A close or a draft's end moves the selection off a tab that is gone; that move does
  // not clear a Setup or Data selection.
  const selectedBefore = React.useRef(state.selected);
  React.useEffect(() => {
    const before = selectedBefore.current;
    if (before === state.selected) return;
    selectedBefore.current = state.selected;
    const fixed = before === CHANGES_TAB || before === JOBS_TAB || before === LIBRARY_TAB;
    if (!fixed && !state.tabs.some((t) => t.key === before)) return;
    setOpened((s) => (s.active === null ? s : { ...s, active: null }));
  }, [state.selected, state.tabs]);
  const selectPane = (key: string) => {
    setOpened((s) => (s.active === null ? s : { ...s, active: null }));
    dispatch({ type: "select", key });
  };

  const [jobDetail, setJobDetail] = React.useState<string | null>(null);
  const background = useArtifactJobs(
    conversationId,
    true,
    current === "tasks",
    (jobId) => {
      setJobDetail(jobId);
      selectPane(JOBS_TAB);
      onOpen?.();
    },
    root,
  );
  const library = useUiLibrary(true);

  // The agent opened a tab since the chat changed, so the restore keeps the selection.
  const touched = React.useRef(false);
  // A new preview replaces the old one. An artifact preview's open closes any old
  // preview here. A Setup or Data preview's open closes an old artifact preview
  // here, and `openTab` puts it in the place of an old Setup or Data preview.
  const dropArtifactPreview = React.useCallback(() => {
    const old = opened.tabs.find((t) => t.preview && t.kind === "artifact");
    const tab = old && state.tabs.find((t) => slotId(t) === old.id);
    if (tab) dispatch({ type: "close", key: tab.key });
  }, [opened.tabs, state.tabs, dispatch]);
  const openRequest = React.useCallback(
    (request: TabRequest) => {
      touched.current = true;
      const fixed = PANE_KEYS[request.kind];
      if (fixed) {
        setOpened((s) => (s.active === null ? s : { ...s, active: null }));
        dispatch({ type: "select", key: fixed });
        return;
      }
      if (request.kind === "artifact" && request.ref) {
        const existing = state.tabs.find((t) => t.id === request.ref);
        const row = existing && opened.tabs.find((t) => t.id === slotId(existing));
        if (request.preview && !row) {
          const at = opened.tabs.findIndex((t) => t.preview);
          dropArtifactPreview();
          setOpened((s) => {
            const old = s.tabs.find((t) => t.preview);
            return old ? closeTab(s, old.id) : s;
          });
          setPreviewId({ ref: request.ref, at: at < 0 ? null : at });
        } else setPreviewId(null);
        if (row?.preview && !request.preview) setOpened((s) => keepTab(s, row.id));
        setOpened((s) => (s.active === null ? s : { ...s, active: null }));
        dispatch({ type: "open", id: request.ref });
        return;
      }
      if (request.preview) dropArtifactPreview();
      setOpened((s) => openTab(s, request));
    },
    [dispatch, dropArtifactPreview, opened.tabs, state.tabs],
  );
  // Two tool results in one stream chunk open two tabs in the same tick. The opens
  // wait here and apply one for each commit, so each open sees the tabs, the
  // artifacts and the preview that the open before it left.
  const [requests, setRequests] = React.useState<readonly TabRequest[]>([]);
  const enqueue = React.useCallback((request: TabRequest) => {
    touched.current = true;
    setRequests((q) => [...q, request]);
  }, []);
  React.useLayoutEffect(() => {
    const [next] = requests;
    if (!next) return;
    openRequest(next);
    setRequests((q) => q.slice(1));
  }, [requests, openRequest]);
  // The agent's queued launches wait here, as only the selected tab's body mounts (SKY-1152).
  const [setupLaunch, setSetupLaunch] = React.useState(0);
  const onOpenRef = React.useRef(onOpen);
  React.useEffect(() => {
    onOpenRef.current = onOpen;
  }, [onOpen]);
  React.useEffect(() => {
    // UnifiedWizard keeps a visited step mounted under `hidden`.
    const onScreen = () => !root.current?.closest("[hidden]");
    const open = (e: Event) => {
      if (!onScreen()) return;
      markPaneTabShown();
      enqueue((e as CustomEvent<TabRequest>).detail);
      onOpenRef.current?.();
    };
    const launch = () => {
      if (!onScreen()) return;
      setSetupLaunch((n) => n + 1);
      enqueue({ kind: "setup", ref: null, preview: false });
      onOpenRef.current?.();
    };
    // A card click on the artifact that already shows still leaves Setup or Data. A
    // card click also keeps a preview; an agent's save sends a call id and does not.
    const artifact = (e: Event) => {
      if (!onScreen()) return;
      const detail = (e as CustomEvent<ArtifactOpen | undefined>).detail;
      setOpened((s) => {
        const row = detail && !detail.callId
          ? s.tabs.find((t) => t.kind === "artifact" && t.ref === detail.id && t.preview)
          : undefined;
        const kept = row ? keepTab(s, row.id) : s;
        return kept.active === null ? kept : { ...kept, active: null };
      });
    };
    window.addEventListener(PANE_TAB_OPEN_EVENT, open);
    window.addEventListener(SETUP_LAUNCH_EVENT, launch);
    window.addEventListener(ARTIFACT_OPEN_EVENT, artifact);
    return () => {
      window.removeEventListener(PANE_TAB_OPEN_EVENT, open);
      window.removeEventListener(SETUP_LAUNCH_EVENT, launch);
      window.removeEventListener(ARTIFACT_OPEN_EVENT, artifact);
    };
  }, [enqueue]);

  // The saved tabs that the pane restored, and the chat they belong to. Two chats can
  // give the same object (two empty saves), so the chat makes the restore count.
  const [restored, setRestored] = React.useState<{ chat: string | null; tabs: PaneTabs } | null>(
    null,
  );
  // The last snapshot sent to `onTabsChange`; null takes the next snapshot as the base.
  const reported = React.useRef<string | null>(null);
  const paneNow = React.useRef(state);
  React.useLayoutEffect(() => {
    paneNow.current = state;
  });

  // A chat change closes the tabs of the chat before it, so they never save into the new chat.
  // A blank chat that becomes a chat on its first turn keeps its tabs: the restore
  // then merges the new chat's empty saved tabs and saves at once. An adoption
  // applies only to the chat change that follows it, so a later pick of that chat
  // from a blank chat resets.
  const chatNow = React.useRef(chatKey);
  // The empty-tab ask actions that already sent their paid agent turn in this chat. The pane
  // keeps them, so a tab switch or the chat's adoption does not enable a button again (SKY-1154).
  const [asked, setAsked] = React.useState<ReadonlySet<string>>(() => new Set());
  const [paneChat, setPaneChat] = React.useState(0);
  React.useLayoutEffect(() => {
    if (chatNow.current === chatKey) return;
    const adopt = chatNow.current === null && chatKey !== null && chatKey === adoptedChatKey;
    chatNow.current = chatKey;
    if (adoptedChatKey !== null) onAdopted?.();
    if (adopt) {
      touched.current = true;
      return;
    }
    touched.current = false;
    reported.current = null;
    setOpened(EMPTY_TABS);
    setPreviewId(null);
    setRestored(null);
    setSetupLaunch(0);
    setAsked(new Set());
    setPaneChat((n) => n + 1);
    dispatch({ type: "reset" });
    // The restore can run in this same commit, before the render that follows the reset.
    paneNow.current = { ...paneNow.current, tabs: [], selected: CHANGES_TAB };
    // The old chat's selection must not clear the Setup or Data selection that the restore sets.
    selectedBefore.current = CHANGES_TAB;
  }, [chatKey, adoptedChatKey, onAdopted, dispatch]);

  // A chat's saved tabs join the tabs that the agent opened before the load ended.
  React.useLayoutEffect(() => {
    if (!saved) return;
    const keepSelection = touched.current;
    const ownActive = saved.tabs.some((t) => t.kind !== "artifact" && t.id === saved.active)
      ? saved.active
      : null;
    setOpened((s) => {
      const tabs = [...s.tabs];
      for (const t of saved.tabs) {
        if (t.kind !== "artifact") {
          if (!tabs.some((o) => o.id === t.id)) tabs.push(t);
        } else if (t.ref && !tabs.some((o) => o.kind === "artifact" && o.ref === t.ref)) {
          tabs.push({ ...t, id: `artifact:${t.ref}` });
        }
      }
      return { tabs, active: keepSelection ? s.active : ownActive };
    });
    for (const t of saved.tabs)
      if (t.kind === "artifact" && t.ref) dispatch({ type: "open", id: t.ref });
    // Each open selects its artifact, so the last select puts the pane's selection where it belongs.
    const before = paneNow.current.selected;
    const fixed = saved.active ? PANE_KEYS[saved.active as TabKind] : undefined;
    const artifact = saved.tabs.find((t) => t.kind === "artifact" && t.id === saved.active)?.ref;
    const target = keepSelection || ownActive ? before : (fixed ?? artifact ?? CHANGES_TAB);
    dispatch({ type: "select", key: target });
    // A merge differs from the saved tabs, so it saves at once; a plain restore does not.
    reported.current = keepSelection ? "" : null;
    setRestored({ chat: chatKey, tabs: saved });
  }, [saved, chatKey, dispatch]);

  // A `/chat?dataset=<id>` link opens its Data tab at once; the saved tabs merge with it when they load.
  useDatasetLink(
    React.useCallback(
      (request: TabRequest) => {
        enqueue(request);
        onOpenRef.current?.();
      },
      [enqueue],
    ),
  );
  // The close buttons' labels read dataset names, which load after the tabs.
  useDatasetNames();

  // The saved shape names an artifact tab by its artifact; a draft not saved yet is left out.
  const snapshot = React.useMemo(
    () =>
      paneTabsSnapshot({
        tabs: opened.tabs.flatMap((t) =>
          t.kind !== "artifact" ? [t] : t.ref ? [{ ...t, id: tabId("artifact", t.ref) }] : [],
        ),
        active:
          current.startsWith("artifact:") && selectedArtifact
            ? selectedArtifact.id && tabId("artifact", selectedArtifact.id)
            : current,
        unknown: restored?.tabs.unknown,
      }),
    [opened.tabs, current, selectedArtifact, restored],
  );
  const snapshotText = JSON.stringify(snapshot);
  React.useEffect(() => {
    if (!saved || restored?.tabs !== saved || restored.chat !== chatKey) return;
    if (reported.current === null) {
      reported.current = snapshotText;
      return;
    }
    if (reported.current === snapshotText) return;
    reported.current = snapshotText;
    onTabsChange?.(snapshot);
  }, [saved, chatKey, restored, snapshot, snapshotText, onTabsChange]);

  // A close removes the focused button with its tab, so focus moves to the tab selected after it.
  const refocus = React.useRef(false);
  const currentButton = () =>
    root.current?.querySelector<HTMLElement>('[role="group"] [aria-current="true"]');
  React.useEffect(() => {
    currentButton()?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [current]);
  React.useEffect(() => {
    if (!refocus.current) return;
    refocus.current = false;
    currentButton()?.focus();
  });

  const ctx: TabContext = {
    changes,
    conversationId,
    chatKey,
    paneChat,
    asked,
    markAsked: (id) => setAsked((s) => new Set(s).add(id)),
    background,
    jobDetail,
    setJobDetail,
    library,
    onVersion: (key, version) => dispatch({ type: "version", key, version }),
    onTitle: (key, title) => dispatch({ type: "title", key, title }),
    onSendError,
    onShowChat,
    setupLaunch,
    takeSetupLaunch: () => setSetupLaunch(0),
  };
  const artifactOf = (tab: OpenTab) =>
    tab.kind === "artifact" ? state.tabs.find((t) => slotId(t) === tab.id) : undefined;
  const select = (tab: OpenTab) => {
    if (tab.kind === "tasks") setJobDetail(null);
    const fixed = PANE_KEYS[tab.kind];
    const artifact = artifactOf(tab);
    if (fixed) selectPane(fixed);
    else if (artifact) selectPane(artifact.key);
    else setOpened((s) => ({ ...s, active: tab.id }));
  };
  const close = (tab: OpenTab) => {
    refocus.current = true;
    // A closed Setup tab drops the launch it did not take.
    if (tab.kind === "setup") setSetupLaunch(0);
    const artifact = artifactOf(tab);
    if (artifact) {
      // The neighbor comes from the whole row, so it can be a Setup or Data tab.
      const next = closeTab({ ...opened, active: tab.id }, tab.id);
      const neighbor = next.tabs.find((t) => t.id === next.active);
      dispatch({ type: "close", key: artifact.key });
      if (current !== tab.id || !neighbor) return;
      const pane = artifactOf(neighbor);
      if (pane) dispatch({ type: "select", key: pane.key });
      else if (neighbor.kind !== "artifact") setOpened((s) => ({ ...s, active: neighbor.id }));
      return;
    }
    const next = closeTab(opened, tab.id);
    // The pane's own state selects an artifact, so a neighbor artifact goes there.
    const neighbor = next.tabs.find((t) => t.id === next.active && t.kind === "artifact");
    const pane = neighbor && artifactOf(neighbor);
    if (pane) {
      setOpened({ ...next, active: null });
      dispatch({ type: "select", key: pane.key });
    } else setOpened(next);
  };

  const tabClass = (active: boolean) =>
    cn(
      "flex h-7 max-w-48 shrink-0 cursor-pointer items-center gap-1.5 rounded-md text-xs font-medium transition-colors",
      active ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
    );
  const currentTab =
    FIXED_TABS.find((t) => t.id === current) ??
    opened.tabs.find((t) => t.id === current) ??
    CHANGES;
  const currentView = TAB_VIEWS[currentTab.kind];
  const currentProps = {
    ctx,
    tab: currentTab,
    artifact: artifactOf(currentTab),
    active: true,
  };
  return (
    <div ref={root} className="flex h-full min-h-0 flex-col">
      {/* A group of buttons, not a tablist: a tablist may hold only tabs, and each opened tab has a close button. */}
      <div
        role="group"
        aria-label={msg("artifacts.tabs")}
        className="flex h-10 shrink-0 items-center gap-1 overflow-x-auto border-b border-border/60 px-2"
      >
        {FIXED_TABS.map((tab) => {
          const active = current === tab.id;
          const { Label } = TAB_VIEWS[tab.kind];
          return (
            <button
              key={tab.id}
              type="button"
              aria-current={active || undefined}
              className={cn(tabClass(active), "px-2.5")}
              onClick={() => select(tab)}
            >
              <Label ctx={ctx} tab={tab} active={active} />
            </button>
          );
        })}
        {opened.tabs.map((tab) => {
          const artifact = artifactOf(tab);
          if (tab.kind === "artifact" && !artifact) return null;
          const active = current === tab.id;
          const view = TAB_VIEWS[tab.kind];
          const props = { ctx, tab, artifact, active };
          const name = view.name(props);
          return (
            <div
              key={tab.id}
              className={cn(tabClass(active), "ps-2.5 pe-1", tab.preview && "italic")}
            >
              <button
                type="button"
                aria-current={active || undefined}
                aria-label={
                  tab.preview ? formatMsg("artifacts.preview_tab", { title: name }) : undefined
                }
                className="flex min-w-0 items-center gap-1.5"
                onClick={() => select(tab)}
                onDoubleClick={() => setOpened((s) => keepTab(s, tab.id))}
                // The keyboard's way to keep a preview, as a double-click does.
                onKeyDown={(e) => {
                  if (e.key === "Enter" && tab.preview) setOpened((s) => keepTab(s, tab.id));
                }}
              >
                <view.Label {...props} />
              </button>
              <button
                type="button"
                aria-label={formatMsg("artifacts.close_tab", { title: name })}
                className="flex size-5 shrink-0 items-center justify-center rounded hover:bg-accent"
                onClick={() => close(tab)}
              >
                <X className="size-3" aria-hidden />
              </button>
            </div>
          );
        })}
      </div>
      <div className={cn("min-h-0 flex-1", current !== "changes" && "hidden")}>
        <changesTab.Body ctx={ctx} tab={CHANGES} active={current === "changes"} />
      </div>
      {current !== "changes" && <currentView.Body {...currentProps} />}
    </div>
  );
}
