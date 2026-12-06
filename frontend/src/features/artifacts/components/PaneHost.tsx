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
  type PaneTab,
} from "../hooks/use-artifacts";
import { artifactTab } from "../tabs/artifact-tab";
import { changesTab } from "../tabs/changes-tab";
import { dataTab, useDatasetLink } from "../tabs/data-tab";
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

/**
 * Follow the artifact pane's tabs in the opened tabs: a new artifact tab joins at
 * the end, a closed one leaves, a saved draft gets its artifact id, and an edit
 * keeps a preview.
 *
 * Args:
 *   state: The opened tabs.
 *   artifacts: The artifact pane's tabs.
 *   preview: The artifact id that opens as a preview, or null.
 *
 * Returns:
 *   The new state; the same state when nothing changed.
 */
function syncArtifacts(
  state: PaneTabs,
  artifacts: readonly PaneTab[],
  preview: string | null,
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
    tabs.push({
      id,
      kind: "artifact",
      ref: artifact.id,
      pinned: false,
      preview: preview !== null && artifact.id === preview,
    });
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
  /** The chat's saved tabs; a new value replaces the opened Setup and Data tabs. */
  saved?: PaneTabs | null;
  /** Called with the tabs to save after each change that follows `saved`. */
  onTabsChange?: (tabs: PaneTabs) => void;
}) {
  const root = React.useRef<HTMLDivElement>(null);
  const [state, dispatch] = useArtifactPane(onOpen, root);
  const [opened, setOpened] = React.useState<PaneTabs>(EMPTY_TABS);
  // The artifact id that an open asked to show as a preview.
  const [previewId, setPreviewId] = React.useState<string | null>(null);
  const synced = syncArtifacts(opened, state.tabs, previewId);
  if (synced !== opened) setOpened(synced);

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
  // An artifact the pane selects on its own (a draft's start, a close) takes the selection back.
  const keepOwn = React.useRef(false);
  React.useEffect(() => {
    if (keepOwn.current) {
      keepOwn.current = false;
      return;
    }
    setOpened((s) => (s.active === null ? s : { ...s, active: null }));
  }, [state.selected]);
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

  // The only preview tab closes before another preview opens.
  const dropPreview = React.useCallback(
    (except: string) => {
      const old = opened.tabs.find((t) => t.preview && t.id !== except);
      if (!old) return;
      if (old.kind === "artifact") {
        const tab = state.tabs.find((t) => slotId(t) === old.id);
        if (tab) dispatch({ type: "close", key: tab.key });
      } else setOpened((s) => closeTab(s, old.id));
    },
    [opened.tabs, state.tabs, dispatch],
  );
  const openRequest = React.useCallback(
    (request: TabRequest) => {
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
          dropPreview("");
          setPreviewId(request.ref);
        }
        if (row?.preview && !request.preview) setOpened((s) => keepTab(s, row.id));
        setOpened((s) => (s.active === null ? s : { ...s, active: null }));
        dispatch({ type: "open", id: request.ref });
        return;
      }
      if (request.preview) dropPreview(tabId(request.kind, request.ref));
      keepOwn.current = true;
      setOpened((s) => openTab(s, request));
    },
    [dispatch, dropPreview, opened.tabs, state.tabs],
  );
  const openRef = React.useRef(openRequest);
  React.useEffect(() => {
    openRef.current = openRequest;
  }, [openRequest]);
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
      openRef.current((e as CustomEvent<TabRequest>).detail);
      onOpenRef.current?.();
    };
    const launch = () => {
      if (!onScreen()) return;
      openRef.current({ kind: "setup", ref: null, preview: false });
      onOpenRef.current?.();
    };
    // A card click on the artifact that already shows still leaves Setup or Data.
    const artifact = () => {
      if (onScreen()) setOpened((s) => (s.active === null ? s : { ...s, active: null }));
    };
    window.addEventListener(PANE_TAB_OPEN_EVENT, open);
    window.addEventListener(SETUP_LAUNCH_EVENT, launch);
    window.addEventListener(ARTIFACT_OPEN_EVENT, artifact);
    return () => {
      window.removeEventListener(PANE_TAB_OPEN_EVENT, open);
      window.removeEventListener(SETUP_LAUNCH_EVENT, launch);
      window.removeEventListener(ARTIFACT_OPEN_EVENT, artifact);
    };
  }, []);

  // A chat's saved tabs replace the opened Setup and Data tabs and open its artifacts.
  const [restored, setRestored] = React.useState<PaneTabs | null>(null);
  React.useLayoutEffect(() => {
    if (!saved) return;
    const kept = saved.tabs.filter((t) => t.kind !== "artifact");
    const ownActive = kept.some((t) => t.id === saved.active) ? saved.active : null;
    setOpened((s) => ({
      tabs: [
        ...s.tabs.filter((t) => t.kind === "artifact"),
        ...saved.tabs
          .filter((t) => t.kind !== "artifact" || (t.ref && !s.tabs.some((o) => o.ref === t.ref)))
          .map((t) => (t.kind === "artifact" ? { ...t, id: `artifact:${t.ref}` } : t)),
      ],
      active: ownActive,
    }));
    for (const t of saved.tabs)
      if (t.kind === "artifact" && t.ref) dispatch({ type: "open", id: t.ref });
    const fixed = saved.active ? PANE_KEYS[saved.active as TabKind] : undefined;
    const artifact = saved.tabs.find((t) => t.kind === "artifact" && t.id === saved.active)?.ref;
    if (ownActive) keepOwn.current = true;
    dispatch({ type: "select", key: fixed ?? artifact ?? CHANGES_TAB });
    setRestored(saved);
  }, [saved, dispatch]);

  // A `/chat?dataset=<id>` link opens its Data tab after the chat's saved tabs are in, so the restore keeps it.
  useDatasetLink(
    React.useCallback((request: TabRequest) => {
      openRef.current(request);
      onOpenRef.current?.();
    }, []),
    saved ? restored === saved : conversationId === null,
  );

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
      }),
    [opened.tabs, current, selectedArtifact],
  );
  const snapshotText = JSON.stringify(snapshot);
  const reported = React.useRef(snapshotText);
  React.useEffect(() => {
    if (!saved || restored !== saved || reported.current === snapshotText) return;
    reported.current = snapshotText;
    onTabsChange?.(snapshot);
  }, [saved, restored, snapshot, snapshotText, onTabsChange]);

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
    background,
    jobDetail,
    setJobDetail,
    library,
    onVersion: (key, version) => dispatch({ type: "version", key, version }),
    onTitle: (key, title) => dispatch({ type: "title", key, title }),
    onSendError,
    onShowChat,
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
    const artifact = artifactOf(tab);
    if (artifact) dispatch({ type: "close", key: artifact.key });
    else setOpened((s) => closeTab(s, tab.id));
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
