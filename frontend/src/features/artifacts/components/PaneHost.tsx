"use client";

import * as React from "react";

import { CloseTerminalDialog, useTerminalClose } from "@/features/desktop-behaviour";
import { useEngineOn } from "@/features/devices";
import { engineInLinux } from "@/features/computer-links/wsl-bridge";
import { isEngineChat } from "@/features/local-engine";
import { useHasWorkflow } from "@/features/workflows";
import type { Message } from "@/shared/ui/agent/model-parts";
import { askFileSearch, DetachedFiles, FileTabsContext, type FileTabs } from "@/shared/lib/file-tabs";
import { webPicked } from "@/shared/lib/api";
import { registerLinkOpener } from "@/shared/lib/in-app-links";
import { WORKSPACE_AREAS } from "@/shared/lib/area-focus";
import { FOCUS_RING, FOCUS_RING_INSET } from "@/shared/lib/focus-ring";
import { CommandKey } from "@/shared/hooks/use-command-key";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { pressesCommand } from "@/shared/lib/key-rules";
import { isModLetter } from "@/shared/ui/agent/composer-keys";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode, isPairedBrowser } from "@/shared/lib/runtime-env";
import { useStableHandlers } from "@/shared/lib/use-stable-handlers";
import { cn } from "@/shared/lib/utils";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";
import { pullBase } from "@/shared/lib/pull-links";
import type { SidebarRowStatus } from "@/shared/ui/sidebar-row-status";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import {
  ArrowLineRight,
  Books,
  ClockCounterClockwise,
  FlowArrow,
  FolderOpen,
  GitPullRequest,
  ChatsCircle,
  DeviceMobile,
  Globe,
  Info,
  Plus,
  Pulse,
  ChartLineUp,
  SlidersHorizontal,
  Stack,
  Table,
  Terminal,
  X,
  XSquare,
} from "@/shared/ui/icons";

import { isActiveJob, isActiveRun, useArtifactJobs } from "../hooks/use-artifact-jobs";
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
import { fileTab } from "../tabs/file-tab";
import { issueTab } from "../tabs/issue-tab";
import { pullRequestTab } from "../tabs/pull-request-tab";
import { pullRequestsTab, useHasPulls } from "../tabs/pull-requests-tab";
import { libraryTab, useLibraryLink } from "../tabs/library-tab";
import { overviewTab } from "../tabs/overview-tab";
import {
  addInstance,
  closeTab,
  EMPTY_TABS,
  isInstance,
  keepTab,
  markPaneTabShown,
  openPageTab,
  openTab,
  PANE_TAB_OPEN_EVENT,
  paneTabsSnapshot,
  withHiddenTabs,
  replaceTab,
  SETUP_LAUNCH_EVENT,
  setTabRef,
  showOverview,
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
import { subagentsTab, useBackgroundRunning } from "../tabs/subagents-tab";
import { optimizationsTab } from "../tabs/optimizations-tab";
import { tasksTab } from "../tabs/tasks-tab";
import { adoptTerminals, terminalTab, useMovedShells } from "../tabs/terminal-tab";
import { useTerminalKeys } from "../tabs/terminal-keys";
import { formatSplits, parseSplits } from "../tabs/terminal-splits";
import { needsOwnShell, newPaneChat, terminalId, terminalsFull } from "../tabs/terminal-tabs";
import { browserBridge, browsersFull, parseBrowserState } from "../tabs/browser-state";
import { pagesBridge } from "../tabs/pages-bridge";
import { openServerLink } from "../tabs/server-browser";
import { browserTab, closing, markFreshBrowserTab } from "../tabs/browser-tab";
import { devicesTab } from "../tabs/devices-tab";
import { sideChatsTab, useTakesSideChats } from "../tabs/side-chats-tab";
import { detailsTab, useTakesDetails } from "@/features/thread-details";
import { pairedMay } from "@/shared/lib/paired-may";
import { workflowTab } from "../tabs/workflow-tab";

// The record type makes every tab kind register a view.
const TAB_VIEWS: Record<TabKind, TabView> = {
  overview: overviewTab,
  changes: changesTab,
  tasks: tasksTab,
  library: libraryTab,
  artifact: artifactTab,
  setup: setupTab,
  data: dataTab,
  file: fileTab,
  issue: issueTab,
  "pull-request": pullRequestTab,
  "pull-requests": pullRequestsTab,
  subagents: subagentsTab,
  "side-chats": sideChatsTab,
  details: detailsTab,
  optimizations: optimizationsTab,
  terminal: terminalTab,
  browser: browserTab,
  devices: devicesTab,
  workflow: workflowTab,
};

// The artifact pane state names the fixed tabs with its own keys.
const PANE_KEYS: Partial<Record<TabKind, string>> = {
  changes: CHANGES_TAB,
  tasks: JOBS_TAB,
  library: LIBRARY_TAB,
};

// Overview, Setup, Data, File, Subagents, Optimizations, Terminal, Browser, Devices and Workflow tabs keep their selection in the opened tabs; the artifact pane holds the rest.
const ownKind = (kind: TabKind) =>
  kind === "overview" ||
  kind === "setup" ||
  kind === "data" ||
  kind === "file" ||
  kind === "issue" ||
  kind === "pull-request" ||
  kind === "pull-requests" ||
  kind === "subagents" ||
  kind === "side-chats" ||
  kind === "details" ||
  kind === "optimizations" ||
  kind === "terminal" ||
  kind === "browser" ||
  kind === "devices" ||
  kind === "workflow";
// An extra Files, Tasks or Library tab also keeps its selection in the opened tabs.
const ownTab = (tab: OpenTab) => ownKind(tab.kind) || isInstance(tab.id);
// The Changes pane draws the Changes tab and every File tab, so one mounted pane serves them all.
// An extra Files tab mounts a Changes pane of its own.
const reviewTab = (tab: OpenTab) =>
  (tab.kind === "changes" && !isInstance(tab.id)) || tab.kind === "file";

const showsPull = (tab: OpenTab | null | undefined, address: string) =>
  tab?.kind === "pull-request" && !!tab.ref && (pullBase(tab.ref) ?? tab.ref) === address;

/** What the host's file picker gets from the pane. */
export interface FilePickerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Open the picked file's tab. */
  onPick: (path: string) => void;
}

// A closed tab of these kinds does not come back: a terminal opens only when the user opens
// one, the desktop app reopens its own browser pages, and an Overview tab holds nothing.
const reopens = (tab: OpenTab) =>
  tab.kind !== "terminal" &&
  tab.kind !== "browser" &&
  tab.kind !== "overview" &&
  (tab.kind !== "artifact" || tab.ref !== null);

// These tabs run on this Mac, so a hosted chat does not offer or restore them.
const LOCAL_ONLY_KINDS: readonly TabKind[] = ["terminal", "browser", "devices", "side-chats", "details", "issue", "pull-request", "pull-requests", "workflow"];

// These tabs read the owner's Skynet account, which a browser that used a pairing link does not get.
const ACCOUNT_KINDS: readonly TabKind[] = ["setup", "data", "optimizations", "library"];

// A call that each of these tabs makes. Without the permission for it, the tab can do nothing.
const KIND_CALLS: Partial<Record<TabKind, string>> = {
  terminal: "POST /local/engine/v1/terminal/open",
  browser: "POST /local/engine/v1/browser/openPage",
  devices: "POST /local/engine/v1/devices/openScreen",
};

/** Whether this chat in this browser has a kind of tab. */
const offers = (kind: TabKind, localTabs: boolean, paired = isPairedBrowser()) =>
  (localTabs || !LOCAL_ONLY_KINDS.includes(kind)) &&
  !(paired && (ACCOUNT_KINDS.includes(kind) || (KIND_CALLS[kind] && !pairedMay(KIND_CALLS[kind]))));

// With no tab selected, as in an empty pane, the row shows this Overview tab. It is not in the
// opened tabs, so it is not saved, and it leaves when another tab opens.
const BLANK_OVERVIEW: OpenTab = {
  id: tabId("overview", null),
  kind: "overview",
  ref: null,
  pinned: false,
  preview: false,
};

// The chats whose agent Terminal tab the user closed. A chat switch mounts a new pane,
// so this lives outside it.
const closedShells = new Set<string | number>();

// The Overview tab's choices, in the row's order. Each pick opens one more tab, as in Chrome.
const LAUNCH_TILES: ReadonlyArray<{ kind: TabKind; Icon: typeof X; label: () => string }> = [
  { kind: "tasks", Icon: Pulse, label: () => msg("artifacts.jobs_tab.label") },
  { kind: "optimizations", Icon: ChartLineUp, label: () => msg("artifacts.optimizations_tab.label") },
  { kind: "changes", Icon: FolderOpen, label: () => msg("artifacts.files_tab") },
  { kind: "library", Icon: Books, label: () => msg("artifacts.library.tab") },
  { kind: "data", Icon: Table, label: () => msg("artifacts.data_tab") },
  { kind: "setup", Icon: SlidersHorizontal, label: () => msg("artifacts.setup_tab") },
  { kind: "subagents", Icon: Stack, label: () => msg("agent.background.tab") },
  { kind: "side-chats", Icon: ChatsCircle, label: () => msg("side_chats.title") },
  { kind: "details", Icon: Info, label: () => msg("artifacts.info.label") },
  { kind: "pull-requests", Icon: GitPullRequest, label: () => msg("pull_requests.title") },
  { kind: "terminal", Icon: Terminal, label: () => msg("agent.terminal.tab") },
  { kind: "browser", Icon: Globe, label: () => msg("agent.browser.tab") },
  { kind: "devices", Icon: DeviceMobile, label: () => msg("devices.title") },
  { kind: "workflow", Icon: FlowArrow, label: () => msg("workflows.tab") },
];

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
    const row: OpenTab = {
      id,
      kind: "artifact",
      ref: artifact.id,
      pinned: false,
      preview: isPreview,
    };
    // A preview that replaces another takes its place in the row.
    if (isPreview && preview.at !== null) tabs.splice(Math.min(preview.at, tabs.length), 0, row);
    else tabs.push(row);
  }
  return changed ? { ...state, tabs } : state;
}

/**
 * The chat pane (SKY-1150): a row of tabs over the selected tab's body, as in
 * Codex's side panel. Every tab opens from an Overview tab or on request, in
 * the order it opened, each with a close button. With no tab selected, an
 * Overview tab shows. The same row scrolls sideways on a phone. Each open tab's body
 * stays mounted inside a React Activity, as Codex does: a hidden tab keeps its
 * state but stops its effects.
 */
export function PaneHost({
  changes,
  openChanges = 0,
  onOpen,
  onSendError,
  onShowChat,
  onEmpty,
  overviewAsk = 0,
  conversationId = null,
  chatKey = null,
  folder = null,
  firstPaneChat,
  adoptedChatKey = null,
  onAdopted,
  saved = null,
  onTabsChange,
  renderPicker,
  hasFiles = true,
  shown = true,
}: {
  /** The Changes pane. It stays mounted while its tab is open. */
  changes: React.ReactNode;
  /** Each new value opens or focuses the Changes tab. */
  openChanges?: number;
  /** A tab opened or the agent started an artifact, so the host shows the pane. */
  onOpen?: () => void;
  onSendError?: (prompt: Message) => void;
  /** Bring the chat on screen for "Show in chat" and "Send to agent". */
  onShowChat?: () => void;
  /** The last tab closed, so the host hides the pane. */
  onEmpty?: () => void;
  /** Each new value shows an Overview tab: the user opened the pane. */
  overviewAsk?: number;
  /** The chat whose jobs the Tasks tab and runs the Optimizations tab list; null lists none. */
  conversationId?: string | null;
  /** The chat that owns the tabs; a change closes the opened tabs. */
  chatKey?: string | null;
  /** The chat's project folder on this Mac; null for a web chat. */
  folder?: string | null;
  /** The number of the pane's first chat, from `newPaneChat`; a blank chat keeps it over a remount. */
  firstPaneChat?: number;
  /** The chat that a blank chat on screen became; its change from null keeps the opened tabs. */
  adoptedChatKey?: string | null;
  /** Called on the chat change that follows an adoption, so the adoption applies once. */
  onAdopted?: () => void;
  /** The chat's saved tabs; they join the tabs opened since the chat changed. */
  saved?: PaneTabs | null;
  /** Called with the tabs to save after each change that follows `saved`. */
  onTabsChange?: (tabs: PaneTabsSnapshot) => void;
  /** The host's file picker; absent where the pane has no files to open. */
  renderPicker?: (props: FilePickerProps) => React.ReactNode;
  /** A repository or local folder is connected; without one the Overview tab offers no Files tile. */
  hasFiles?: boolean;
  /** False while the host hides the pane. */
  shown?: boolean;
}) {
  const root = React.useRef<HTMLDivElement>(null);
  const [state, dispatch] = useArtifactPane(onOpen, root);
  const [opened, setOpened] = React.useState<PaneTabs>(EMPTY_TABS);
  // The Terminal and Browser run on this Mac, so a hosted chat (or a new one that will be) has neither.
  const paired = usePairedBrowser();
  const localTabs = isLocalMode() && (chatKey === null ? !webPicked() : conversationId !== null);
  const engineOn = useEngineOn();
  const takesSideChats = useTakesSideChats(chatKey);
  const takesDetails = useTakesDetails(chatKey);
  const hasPulls = useHasPulls(chatKey);
  const localTabsRef = React.useRef(localTabs);
  React.useLayoutEffect(() => {
    localTabsRef.current = localTabs;
  }, [localTabs]);
  // The artifact that an open asked to show as a preview.
  const [previewId, setPreviewId] = React.useState<Preview | null>(null);
  // The pane opens on an Overview tab; the open tabs stay in the row.
  const [shownAsk, setShownAsk] = React.useState(overviewAsk);
  if (shownAsk !== overviewAsk) setShownAsk(overviewAsk);
  const asked = shownAsk === overviewAsk ? opened : showOverview(opened);
  const synced = syncArtifacts(asked, state.tabs, previewId);
  if (synced !== opened) setOpened(synced);
  // The preview applies to one open only, so a later card click opens a normal tab.
  if (previewId && synced.tabs.some((t) => t.kind === "artifact" && t.ref === previewId.ref))
    setPreviewId(null);

  // `opened.active` holds only the selection of an `ownTab`; the artifact pane holds the rest.
  const own = opened.tabs.find((t) => t.id === opened.active && ownTab(t));
  const selectedArtifact = state.tabs.find((t) => t.key === state.selected);
  const paneKind =
    state.selected === JOBS_TAB
      ? "tasks"
      : state.selected === LIBRARY_TAB
        ? "library"
        : state.selected === CHANGES_TAB
          ? "changes"
          : null;
  // A closed Changes, Tasks or Library tab leaves the artifact pane's key behind; it selects nothing.
  const current: string = own
    ? own.id
    : selectedArtifact
      ? slotId(selectedArtifact)
      : paneKind && opened.tabs.some((t) => t.id === paneKind)
        ? paneKind
        : BLANK_OVERVIEW.id;
  const row = opened.tabs.some((t) => t.id === current)
    ? opened.tabs
    : [...opened.tabs, BLANK_OVERVIEW];
  // An artifact the pane selects (a draft's start, a card click) takes the selection back.
  // A close or a draft's end moves the selection off a tab that is gone; that move does
  // not clear an `ownTab` selection.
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

  // The agent opened a tab since the chat changed, so the restore keeps the selection.
  const touched = React.useRef(false);
  const chatChanges = React.useRef(0);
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
        setOpened((s) => ({ ...openTab(s, { ...request, preview: false }), active: null }));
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
    if (!offers(request.kind, localTabsRef.current)) return;
    touched.current = true;
    setRequests((q) => [...q, request]);
  }, []);
  React.useLayoutEffect(() => {
    const [next] = requests;
    if (!next) return;
    openRequest(next);
    setRequests((q) => q.slice(1));
  }, [requests, openRequest]);

  const changesAsked = React.useRef(openChanges);
  React.useEffect(() => {
    if (openChanges === changesAsked.current) return;
    changesAsked.current = openChanges;
    enqueue({ kind: "changes", ref: null, preview: false });
  }, [openChanges, enqueue]);

  const [jobDetail, setJobDetail] = React.useState<string | null>(null);
  const currentKind = row.find((t) => t.id === current)?.kind;
  // Most chats have no workflow run, and those do not offer the tab.
  const hasWorkflow = useHasWorkflow(
    engineOn && localTabs ? (chatKey ?? null) : null,
    currentKind === "overview",
  );
  const background = useArtifactJobs(
    conversationId,
    true,
    currentKind === "tasks" ? "jobs" : currentKind === "optimizations" ? "runs" : null,
    (jobId) => {
      setJobDetail(jobId);
      enqueue({ kind: "tasks", ref: null, preview: false });
      onOpen?.();
    },
    root,
    shown,
  );
  const library = useUiLibrary(true);
  const backgroundRunning = useBackgroundRunning({ chatKey, background });
  // The agent's queued launches wait here, as only the selected tab's body mounts (SKY-1152).
  const [setupLaunch, setSetupLaunch] = React.useState(0);
  const onOpenRef = React.useRef(onOpen);
  React.useEffect(() => {
    onOpenRef.current = onOpen;
  }, [onOpen]);
  // The agent used the browser. The desktop app knows the active page, so its tab opens; a
  // Browser tab that is in front already follows the active page itself.
  const showBrowser = React.useRef(async (_request: TabRequest) => {});
  const showOwnShell = React.useRef((_take: (id: string) => void) => {});
  React.useLayoutEffect(() => {
    showOwnShell.current = (take) => {
      if (!offers("terminal", localTabsRef.current)) return;
      const id = addInstance(opened, "terminal").active;
      if (!id) return;
      touched.current = true;
      take(id);
      setOpened((s) => addInstance(s, "terminal", id));
    };
  });
  const browserInFront = React.useRef(false);
  React.useLayoutEffect(() => {
    browserInFront.current = currentKind === "browser";
    showBrowser.current = async (request) => {
      if (!offers("browser", localTabsRef.current)) return;
      touched.current = true;
      const asked = chatChanges.current;
      const bridge = pagesBridge(chatKey);
      const raw = await bridge?.state().catch(() => null);
      // After a chat change in between, the new chat gets no tab.
      if (asked !== chatChanges.current || browserInFront.current) return;
      const pages = parseBrowserState(raw).tabs.filter((p) => !closing.has(p.tabId));
      const active = pages.find((p) => p.active)?.tabId;
      if (!active) {
        // Without the bridge, the engine's own browser holds the page, and its tab finds it.
        if (!request.usedPage || (!bridge && isEngineChat(chatKey)))
          enqueue({ kind: "browser", ref: null, preview: false });
        return;
      }
      const live = new Set(pages.map((p) => p.tabId));
      setOpened((s) => openPageTab(s, "browser", active, live));
    };
  });
  // The tabs that the user closed in this chat, the last one at the end.
  const [closed, setClosed] = React.useState<readonly OpenTab[]>([]);
  const reopenable = closed.filter((tab) => !opened.tabs.some((t) => t.id === tab.id));
  const reopen = () => {
    const tab = reopenable.at(-1);
    if (!tab) return;
    setClosed(reopenable.slice(0, -1));
    if (isInstance(tab.id)) {
      touched.current = true;
      setOpened((s) => setTabRef(addInstance(s, tab.kind, tab.id), tab.id, tab.ref));
    } else enqueue({ kind: tab.kind, ref: tab.ref, preview: false });
    onOpenRef.current?.();
  };
  // Chrome's key for it, only in the desktop app: a browser reopens its own tab. A Browser tab
  // in front keeps the key for its pages.
  React.useEffect(() => {
    if (!window.skynetDesktop) return;
    const onKey = (e: KeyboardEvent) => {
      const primary = /Mac/.test(navigator.platform)
        ? e.metaKey && !e.ctrlKey
        : e.ctrlKey && !e.metaKey;
      const fixed = primary && e.shiftKey && !e.altKey && e.key.toLowerCase() === "t";
      if (!pressesCommand(e, "view.reopenClosed", fixed)) return;
      if (e.defaultPrevented || e.repeat || e.isComposing || currentKind === "browser") return;
      if (root.current?.closest("[hidden]")) return;
      if (document.querySelector('[role$="dialog"][data-state="open"]')) return;
      e.preventDefault();
      reopen();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
  const [picking, setPicking] = React.useState(false);
  const frontNow = React.useRef(own);
  React.useLayoutEffect(() => {
    frontNow.current = own;
  });
  React.useEffect(() => {
    // UnifiedWizard keeps a visited step mounted under `hidden`.
    const onScreen = () => !root.current?.closest("[hidden]");
    const open = (e: Event) => {
      if (!onScreen()) return;
      const request = (e as CustomEvent<TabRequest>).detail;
      if (request.follows && !showsPull(frontNow.current, request.follows)) return;
      markPaneTabShown();
      if (request.kind === "browser") void showBrowser.current(request);
      else if (request.ownShell) showOwnShell.current(request.ownShell);
      else enqueue(request);
      onOpenRef.current?.();
    };
    const launch = () => {
      if (!onScreen() || !offers("setup", localTabsRef.current)) return;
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
        const row =
          detail && !detail.callId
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
  const [paneChat, setPaneChat] = React.useState(() => firstPaneChat ?? newPaneChat());
  React.useLayoutEffect(() => {
    if (chatNow.current === chatKey) return;
    const adopt = chatNow.current === null && chatKey !== null && chatKey === adoptedChatKey;
    chatNow.current = chatKey;
    if (adoptedChatKey !== null) onAdopted?.();
    if (adopt) {
      touched.current = true;
      if (conversationId && closedShells.has(paneChat)) closedShells.add(conversationId);
      if (conversationId) void adoptTerminals(paneChat, conversationId);
      return;
    }
    touched.current = false;
    chatChanges.current += 1;
    reported.current = null;
    setOpened(EMPTY_TABS);
    setClosed([]);
    setPreviewId(null);
    setRestored(null);
    setSetupLaunch(0);
    setPaneChat(newPaneChat());
    dispatch({ type: "reset" });
    // The restore can run in this same commit, before the render that follows the reset.
    paneNow.current = { ...paneNow.current, tabs: [], selected: CHANGES_TAB };
    // The old chat's selection must not clear the `ownTab` selection that the restore sets.
    selectedBefore.current = CHANGES_TAB;
  }, [chatKey, adoptedChatKey, onAdopted, dispatch, conversationId, paneChat]);

  React.useEffect(() => {
    if (!browserBridge()) return;
    // The first link must not wait for this answer.
    void engineInLinux();
    return registerLinkOpener((url) => {
      if (!localTabsRef.current || root.current?.closest("[hidden]")) return false;
      const outside = () => void window.open(url, "_blank", "noopener,noreferrer");
      const chat = chatNow.current;
      const bridge = pagesBridge(chat);
      if (!bridge) {
        if (!chat) return false;
        void openServerLink(chat, url).then((page) => {
          if (!page) return outside();
          // After a chat change in between, the page waits in its own chat.
          if (chatNow.current !== chat) return;
          touched.current = true;
          markPaneTabShown();
          setOpened((s) => openPageTab(s, "browser", page.id, page.live));
          onOpenRef.current?.();
        }, outside);
        return true;
      }
      void bridge.command({ type: "new", url }).then((result) => {
        // The built-in browser is full or refuses the address: the user's own browser opens it.
        if (result.error) return outside();
        markPaneTabShown();
        void showBrowser.current({ kind: "browser", ref: null, preview: false });
        onOpenRef.current?.();
      }, outside);
      return true;
    });
  }, []);

  // A chat's saved tabs join the tabs that the agent opened before the load ended.
  React.useLayoutEffect(() => {
    if (!saved) return;
    const keepSelection = touched.current;
    const ownActive = saved.tabs.some(
      (t) => ownTab(t) && t.id === saved.active && offers(t.kind, localTabsRef.current),
    )
      ? saved.active
      : null;
    setOpened((s) => {
      const tabs = [...s.tabs];
      for (const t of saved.tabs) {
        if (!offers(t.kind, localTabsRef.current)) continue;
        if (t.kind !== "artifact") {
          if (!tabs.some((o) => o.id === t.id)) tabs.push(t);
        } else if (t.ref && !tabs.some((o) => o.kind === "artifact" && o.ref === t.ref)) {
          tabs.push({ ...t, id: `artifact:${t.ref}` });
        }
      }
      if (keepSelection) return { tabs, active: s.active };
      // A save with no selection opens on an Overview tab.
      return saved.active ? { tabs, active: ownActive } : showOverview({ tabs, active: null });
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

  // A `/chat?dataset=<id>` or `/chat?library` link opens its tab at once; the saved tabs merge with it when they load.
  const openLinked = React.useCallback(
    (request: TabRequest) => {
      enqueue(request);
      onOpenRef.current?.();
    },
    [enqueue],
  );
  useDatasetLink(openLinked);
  useLibraryLink(openLinked);
  // The close buttons' labels read dataset names, which load after the tabs.
  useDatasetNames();

  // The saved shape names an artifact tab by its artifact; a draft not saved yet is left out.
  const snapshot = React.useMemo(
    () =>
      paneTabsSnapshot({
        tabs: withHiddenTabs(
          opened.tabs.flatMap((t) =>
            t.kind !== "artifact" ? [t] : t.ref ? [{ ...t, id: tabId("artifact", t.ref) }] : [],
          ),
          restored?.tabs.tabs ?? [],
          (kind) => offers(kind, localTabs),
        ),
        active:
          current.startsWith("artifact:") && selectedArtifact
            ? selectedArtifact.id && tabId("artifact", selectedArtifact.id)
            : current,
        unknown: restored?.tabs.unknown,
      }),
    [opened.tabs, current, selectedArtifact, restored, localTabs],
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
  // The agent has the shell of the old tab, so the user's shell shows in one more tab. It
  // waits for the restore, and comes after the effect above, so the new tab saves.
  useMovedShells(restored?.chat === chatKey ? conversationId : null, (moved) => {
    for (const [from, to] of moved)
      setOpened((s) => {
        const split = s.tabs.find(
          (t) => t.kind === "terminal" && parseSplits(t.ref).shells.includes(from),
        );
        if (split) {
          const splits = parseSplits(split.ref);
          const shells = splits.shells.map((n) => (n === from ? to : n));
          return setTabRef(s, split.id, formatSplits({ ...splits, shells }));
        }
        const next = addInstance(s, "terminal", terminalId(to));
        return s.active === terminalId(from) ? next : { ...next, active: s.active };
      });
  });

  // A close removes the focused button with its tab, so focus moves to the tab selected after it.
  const refocus = React.useRef(false);
  const currentButton = () =>
    root.current?.querySelector<HTMLElement>('[role="group"] [aria-current="true"]');
  // The whole chip shows, because its close button is outside the tab's own button. A new chip
  // grows into the row, so the scroll follows it until its animations end.
  React.useEffect(() => {
    let frame = 0;
    const show = () => {
      const chip = currentButton()?.closest("[data-chip]");
      chip?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
      if (chip?.getAnimations?.().some((a) => a.playState === "running"))
        frame = requestAnimationFrame(show);
    };
    show();
    return () => {
      if (frame) cancelAnimationFrame(frame);
    };
  }, [current]);
  // On a phone the row can be hidden behind the Chat tab while its selection changes, and a hidden
  // row does not scroll. So the selected chip also comes into view when the row shows.
  React.useEffect(() => {
    const bar = root.current?.querySelector('[role="group"]');
    if (!bar || typeof ResizeObserver === "undefined") return;
    let hidden = bar.clientWidth === 0;
    const observer = new ResizeObserver(() => {
      const wasHidden = hidden;
      hidden = bar.clientWidth === 0;
      if (wasHidden && !hidden)
        currentButton()
          ?.closest("[data-chip]")
          ?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    });
    observer.observe(bar);
    return () => observer.disconnect();
  }, []);
  React.useEffect(() => {
    if (!refocus.current) return;
    refocus.current = false;
    currentButton()?.focus();
  });

  const [asks, setAsks] = React.useState(0);
  const [closeAsk, setCloseAsk] = React.useState<string | null>(null);
  const ask = React.useCallback(() => setAsks((n) => n + 1), []);

  const openPage = React.useCallback((kind: TabKind, ref: string, behind = false) => {
    setOpened((s) => {
      const next = openPageTab(s, kind, ref);
      return behind ? { ...next, active: s.active } : next;
    });
  }, []);
  const ctx: TabContext = {
    changes,
    conversationId,
    chatKey,
    folder,
    paneChat,
    shown,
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
    setTabRef: (id, ref) => setOpened((s) => setTabRef(s, id, ref)),
    closeTab: setCloseAsk,
    tabRefs: (kind) => opened.tabs.filter((t) => t.kind === kind).map((t) => t.ref),
    terminalTabs: () => opened.tabs.filter((t) => t.kind === "terminal"),
    openTab: openPage,
  };
  const artifactOf = (tab: OpenTab) =>
    tab.kind === "artifact" ? state.tabs.find((t) => slotId(t) === tab.id) : undefined;
  const select = (tab: OpenTab) => {
    if (tab.kind === "tasks") setJobDetail(null);
    if (tab.kind === "file") ask();
    const fixed = isInstance(tab.id) ? undefined : PANE_KEYS[tab.kind];
    const artifact = artifactOf(tab);
    if (fixed) selectPane(fixed);
    else if (artifact) selectPane(artifact.key);
    // An empty pane's own Overview is not an open tab until a + click keeps it.
    else if (opened.tabs.includes(tab)) setOpened((s) => ({ ...s, active: tab.id }));
  };
  // The + button always does something: it brings the open Overview tab to the front, or opens
  // one more when an Overview tab is in front already.
  const addTab = () => {
    touched.current = true;
    if (currentKind === "overview")
      setOpened((s) =>
        addInstance(current === BLANK_OVERVIEW.id ? { ...s, tabs: row } : s, "overview"),
      );
    else setOpened(showOverview);
  };
  // A hosted chat's jobs and runs live on the host, so its Tasks and Optimizations rows say so in place of a count.
  const hosted = chatKey !== null && conversationId === null;
  const overviewStatus = (kind: TabKind): { text: string; mark?: SidebarRowStatus } | null => {
    if (kind === "tasks") {
      if (hosted) return { text: msg("artifacts.overview.local_only") };
      const running = background.jobs.filter(isActiveJob).length;
      if (running > 0)
        return { text: formatMsg("artifacts.overview.active", { count: running }), mark: "working" };
      if (background.jobsDot) return { text: msg("artifacts.jobs_tab.ended"), mark: "unread" };
    }
    if (kind === "optimizations") {
      if (hosted) return { text: msg("artifacts.overview.local_only") };
      const running = background.runs.filter(isActiveRun).length;
      if (running > 0)
        return { text: formatMsg("artifacts.overview.active", { count: running }), mark: "working" };
      if (background.runsDot) return { text: msg("artifacts.optimizations_tab.ended"), mark: "unread" };
    }
    // Shown only while a background task runs; ended tasks need no note on the row.
    if (kind === "subagents" && backgroundRunning > 0)
      return {
        text: formatMsg("agent.background.running_count", { count: backgroundRunning }),
        mark: "working",
      };
    if (kind === "library" && library.shares.length > 0)
      return { text: formatMsg("artifacts.overview.shared", { count: library.shares.length }) };
    return null;
  };
  const launch = (kind: TabKind, inPlace = true) => {
    launched.current = kind;
    // Each pick opens a new tab with its own state, also after a close.
    const first = tabId(kind, null);
    const extra =
      kind === "terminal"
        ? needsOwnShell(
            opened.tabs,
            closedShells.has(paneChat) || (!!conversationId && closedShells.has(conversationId)),
          )
        : kind !== "side-chats" && kind !== "details" && opened.tabs.some((t) => t.id === first);
    const id = extra ? (addInstance(opened, kind).active ?? first) : first;
    if (kind === "browser") markFreshBrowserTab(id);
    if (extra) {
      touched.current = true;
      setOpened((s) => addInstance(s, kind, id));
    } else {
      // The first Tasks tab's open task lives in this pane, so a new tab starts at the list.
      if (kind === "tasks") setJobDetail(null);
      openRequest({ kind, ref: null, preview: false });
    }
    // The picked tab takes the place of the Overview tab, as in a browser's new tab page.
    if (inPlace) setOpened((s) => replaceTab(s, current, id));
  };
  const close = (tab: OpenTab) => {
    refocus.current = true;
    setClosed([...reopenable, tab].filter(reopens));
    // A closed Setup tab drops the launch it did not take.
    if (tab.kind === "setup") setSetupLaunch(0);
    if (tab.id === terminalId(0)) closedShells.add(conversationId ?? paneChat);
    TAB_VIEWS[tab.kind]?.onClose?.(tab, ctx);
    // The neighbor comes from the whole row, whichever state holds its selection.
    const next = closeTab({ tabs: row, active: tab.id }, tab.id);
    const neighbor = next.tabs.find((t) => t.id === next.active);
    const artifact = artifactOf(tab);
    // The artifact pane's close removes an artifact's row.
    if (artifact) dispatch({ type: "close", key: artifact.key });
    else
      setOpened((s) => closeTab({ ...s, active: s.active === tab.id ? null : s.active }, tab.id));
    // The last tab's close closes the pane. It opens again on an Overview tab.
    if (!neighbor) {
      onEmpty?.();
      return;
    }
    if (current === tab.id) select(neighbor);
  };

  // Chrome's "Close other tabs" and "Close tabs to the right": the tab that was right-clicked stays and shows.
  const tabsAround = (keep: OpenTab, which: "others" | "right") => {
    const at = row.findIndex((t) => t.id === keep.id);
    return row.filter((_, i) => (which === "others" ? i !== at : i > at));
  };
  const closeAround = (keep: OpenTab, which: "others" | "right") => {
    const gone = tabsAround(keep, which);
    if (gone.length === 0) return;
    refocus.current = true;
    setClosed([...reopenable, ...gone].filter(reopens));
    for (const tab of gone) {
      if (tab.kind === "setup") setSetupLaunch(0);
      if (tab.id === terminalId(0)) closedShells.add(conversationId ?? paneChat);
      TAB_VIEWS[tab.kind]?.onClose?.(tab, ctx);
      const artifact = artifactOf(tab);
      if (artifact) dispatch({ type: "close", key: artifact.key });
    }
    const ids = new Set(gone.filter((t) => !artifactOf(t)).map((t) => t.id));
    setOpened((s) =>
      [...ids].reduce(
        (acc, id) => closeTab({ ...acc, active: acc.active === id ? null : acc.active }, id),
        s,
      ),
    );
    if (gone.some((t) => t.id === current)) select(keep);
  };

  const terminalClose = useTerminalClose();
  // The question can wait for a while, so the close then works on the newest row.
  const latest = useStableHandlers({ close, closeAround });
  const askClose = (tabs: readonly OpenTab[], go: () => void) =>
    terminalClose.closing(
      () => tabs.flatMap((tab) => TAB_VIEWS[tab.kind]?.running?.(tab, ctx) ?? []),
      go,
    );
  const askCloseAround = (keep: OpenTab, which: "others" | "right") =>
    askClose(tabsAround(keep, which), () => latest.closeAround(keep, which));

  const terminals = opened.tabs.filter((t) => t.kind === "terminal");
  useTerminalKeys(offers("terminal", localTabs, paired), root, {
    others: terminals.some((t) => t.id !== current),
    toggle: () => {
      if (currentKind === "terminal" && !root.current?.closest("[inert]")) return onEmpty?.();
      const last = terminals.at(-1);
      // The Terminal tab in front keeps its place while the pane is hidden.
      if (currentKind !== "terminal" && last) select(last);
      else if (!last) launch("terminal", currentKind === "overview");
      onOpen?.();
    },
    open: () => {
      if (!terminalsFull(opened.tabs)) launch("terminal", currentKind === "overview");
      onOpen?.();
    },
    close: () => {
      const tab = terminals.find((t) => t.id === current);
      if (tab) askClose([tab], () => latest.close(tab));
    },
    step: (by) => {
      const at = terminals.findIndex((t) => t.id === current);
      const tab = terminals[(at + by + terminals.length) % terminals.length];
      if (tab) select(tab);
    },
  });

  // The panel's own keys. A new tab has no key without the user's rules: a browser opens its own.
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const at = e.target instanceof Element ? e.target : null;
      const closeKey =
        Boolean(window.skynetDesktop) &&
        isModLetter(e, "w", false) &&
        !at?.closest(".xterm");
      const closes = pressesCommand(e, "rightPanel.close", closeKey);
      if (!closes && !pressesCommand(e, "rightPanel.new", false)) return;
      if (e.defaultPrevented || e.isComposing) return;
      if (root.current?.closest("[hidden], [inert]")) return;
      if (document.querySelector('[role$="dialog"][data-state="open"], [role="menu"]')) return;
      e.preventDefault();
      if (e.repeat) return;
      if (!closes) return addTab();
      const tab = row.find((t) => t.id === current);
      if (tab) askClose([tab], () => latest.close(tab));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const toggleTab = (kind: "changes" | "browser" | "details") => {
    if (root.current?.closest("[hidden]")) return false;
    if (currentKind === kind && !root.current?.closest("[inert]")) return onEmpty?.();
    const last = opened.tabs.filter((t) => t.kind === kind).at(-1);
    if (currentKind !== kind && last) select(last);
    else if (!last) launch(kind, currentKind === "overview");
    onOpen?.();
  };

  const searchFiles = () => {
    if (root.current?.closest("[hidden]")) return false;
    enqueue({ kind: "changes", ref: null, preview: false });
    askFileSearch();
    onOpen?.();
  };

  // A tab asks for its own close; the close runs after render, where it may touch refs.
  React.useEffect(() => {
    if (closeAsk === null) return;
    const tab = opened.tabs.find((t) => t.id === closeAsk);
    setCloseAsk(null);
    if (tab) close(tab);
  });

  // Closes the tabs of files that left the draft; a selected one gives the selection to its neighbor.
  const closeFiles = (paths: readonly string[]) => {
    const ids = new Set(paths.map((p) => tabId("file", p)));
    let next: PaneTabs = { ...opened, active: current };
    for (const id of ids) next = closeTab(next, id);
    setOpened((s) => {
      let rest = s;
      for (const id of ids)
        rest = closeTab({ ...rest, active: rest.active === id ? null : rest.active }, id);
      return rest;
    });
    if (!ids.has(current)) return;
    const neighbor = next.tabs.find((t) => t.id === next.active);
    if (neighbor) select(neighbor);
  };
  const fileOps = React.useRef({ closeFiles });
  React.useLayoutEffect(() => {
    fileOps.current = { closeFiles };
  });
  const view = current.startsWith("file:")
    ? (opened.tabs.find((t) => t.id === current)?.ref ?? null)
    : null;
  const openFiles = opened.tabs.flatMap((t) => (t.kind === "file" && t.ref ? [t.ref] : []));
  const openFilesKey = JSON.stringify(openFiles);
  const withPicker = !!renderPicker;
  // Without the user's rules, only the desktop app has this key: a browser prints with it.
  React.useEffect(() => {
    if (!withPicker) return;
    const onKey = (e: KeyboardEvent) => {
      const fixed =
        Boolean(window.skynetDesktop) &&
        isModLetter(e, "p", false) &&
        !(e.target instanceof Element && e.target.closest(".xterm"));
      if (!pressesCommand(e, "filePicker.toggle", fixed)) return;
      if (e.defaultPrevented || e.repeat || e.isComposing) return;
      if (root.current?.closest("[hidden]")) return;
      if (picking || document.querySelector('[role$="dialog"][data-state="open"]')) return;
      e.preventDefault();
      setPicking(true);
      onOpenRef.current?.();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
  // A new value only when the view or the open files change, so the heavy Changes pane
  // does not render again on each pane render.
  const fileTabs = React.useMemo<FileTabs>(
    () => ({
      view,
      asks,
      open: JSON.parse(openFilesKey) as string[],
      show: (path, preview = true) => {
        if (path === null) return enqueue({ kind: "changes", ref: null, preview: false });
        ask();
        enqueue({ kind: "file", ref: path, preview });
      },
      keep: (path) => setOpened((s) => keepTab(s, tabId("file", path))),
      close: (paths) => fileOps.current.closeFiles(paths),
      pick: withPicker ? () => setPicking(true) : undefined,
    }),
    [view, asks, openFilesKey, withPicker, enqueue, ask],
  );
  const pickFile = (path: string) => {
    setPicking(false);
    ask();
    enqueue({ kind: "file", ref: path, preview: true });
  };

  // A pick from Overview plays the tab's entrance once its body shows. The Web Animations API
  // replays it on a body that stays mounted, which a CSS class on a kept Activity cannot.
  // The tab can show some renders after the pick, so this waits for that tab's kind.
  const launched = React.useRef<TabKind | null>(null);
  React.useLayoutEffect(() => {
    const kind = current === "changes" ? "changes" : opened.tabs.find((t) => t.id === current)?.kind;
    if (!launched.current || kind !== launched.current) return;
    launched.current = null;
    const body = Array.from(root.current?.children ?? [])
      .slice(1)
      .find((el): el is HTMLElement => el instanceof HTMLElement && el.getClientRects().length > 0);
    if (!body?.animate) return;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    body.animate(
      reduced
        ? [{ opacity: 0 }, { opacity: 1 }]
        : [
            { opacity: 0, transform: "translateY(10px) scale(0.985)" },
            { opacity: 1, transform: "none" },
          ],
      { duration: reduced ? 160 : 340, easing: "cubic-bezier(0.16, 1, 0.3, 1)" },
    );
  }, [current, opened.tabs]);

  // A new chip grows from zero width, so the chips after it and the + button slide aside
  // instead of jumping. The first render shows the row as it is.
  const chipIds = React.useRef<Set<string> | null>(null);
  React.useLayoutEffect(() => {
    const chips = Array.from(root.current?.querySelectorAll<HTMLElement>("[data-chip]") ?? []);
    const seen = chipIds.current;
    chipIds.current = new Set(chips.map((c) => c.dataset.chip ?? ""));
    // A tab that takes another's place moves no neighbor, so it does not grow.
    if (!seen || chips.length <= seen.size || reducedMotion()) return;
    for (const chip of chips) {
      if (seen.has(chip.dataset.chip ?? "") || !chip.animate) continue;
      const width = chip.offsetWidth;
      chip.animate(
        [
          { width: "0px", paddingInline: "0px", marginInlineEnd: "-4px", overflow: "hidden" },
          { width: `${width}px`, marginInlineEnd: "0px", overflow: "hidden" },
        ],
        { duration: 220, easing: "cubic-bezier(0.16, 1, 0.3, 1)" },
      );
    }
  });

  const tabClass = (active: boolean) =>
    cn(
      "flex h-7 max-w-48 shrink-0 cursor-pointer items-center gap-1.5 rounded-md text-xs font-medium transition-colors",
      // A chip mounts once, when its tab opens, so this plays only on open.
      "duration-150 ease-(--ease-snappy) animate-in fade-in-0 motion-safe:zoom-in-95",
      active ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
    );
  const reviewOpen = opened.tabs.some(reviewTab);
  const reviewShown = current === "changes" || current.startsWith("file:");
  return (
    <FileTabsContext.Provider value={fileTabs}>
      <CommandKey command="diff.toggle" run={() => toggleTab("changes")} />
      {localTabs && (
        <>
          {offers("browser", localTabs, paired) && (
            <CommandKey command="preview.toggle" run={() => toggleTab("browser")} />
          )}
          {takesDetails && (
            <CommandKey command="threadPanel.toggle" run={() => toggleTab("details")} />
          )}
          <CommandKey command="projectSearch.toggle" run={searchFiles} />
        </>
      )}
      <div
        ref={root}
        {...WORKSPACE_AREAS.pane}
        className={cn("flex h-full min-h-0 flex-col", BODY_ENTER)}
      >
        {/* A group of buttons, not a tablist: a tablist may hold only tabs, and each opened tab has a close button. */}
        <div className="flex h-10 shrink-0 items-center border-b border-border/60 any-pointer-coarse:h-[45px]">
          <div
            role="group"
            aria-label={msg("artifacts.tabs")}
            className="flex h-full min-w-0 flex-initial items-center gap-1 overflow-x-auto no-scrollbar edge-fade-x ps-2"
          >
            {row.map((tab) => {
              const artifact = artifactOf(tab);
              if (tab.kind === "artifact" && !artifact) return null;
              const active = current === tab.id;
              const view = TAB_VIEWS[tab.kind];
              const props = { ctx, tab, artifact, active };
              const name = view.name(props);
              return (
                <ContextMenu key={tab.id}>
                  <ContextMenuTrigger asChild>
                    <div
                      data-chip={tab.id}
                      className={cn(tabClass(active), "gap-0 pe-1", tab.preview && "italic")}
                    >
                      <button
                        type="button"
                        aria-current={active || undefined}
                        aria-label={
                          tab.preview
                            ? formatMsg("artifacts.preview_tab", { title: name })
                            : undefined
                        }
                        className={cn(
                          FOCUS_RING_INSET,
                          "flex h-full min-w-0 items-center gap-1.5 rounded-md ps-2.5 pe-1.5",
                        )}
                        onClick={() => select(tab)}
                        onDoubleClick={() => setOpened((s) => keepTab(s, tab.id))}
                        // The keyboard's way to keep a preview, as a double-click does.
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && tab.preview)
                            setOpened((s) => keepTab(s, tab.id));
                        }}
                      >
                        <view.Label {...props} />
                      </button>
                      <TooltipButton tooltip={formatMsg("artifacts.close_tab", { title: name })}>
                        <button
                          type="button"
                          aria-label={formatMsg("artifacts.close_tab", { title: name })}
                          className={cn(
                            FOCUS_RING,
                            "flex size-5 shrink-0 items-center justify-center rounded-soft press duration-150 ease-out hover:bg-accent motion-reduce:transition-none",
                          )}
                          onClick={(e) => {
                            // The last tab closes the pane, and the row then shows an Overview
                            // tab: a chip that already left would stay invisible there.
                            const chip = row.length === 1 ? null : e.currentTarget.parentElement;
                            askClose([tab], () => leave(chip, () => latest.close(tab)));
                          }}
                        >
                          <X className="size-3" aria-hidden />
                        </button>
                      </TooltipButton>
                    </div>
                  </ContextMenuTrigger>
                  <ContextMenuContent className="min-w-48">
                    <ContextMenuItem onSelect={() => askClose([tab], () => latest.close(tab))}>
                      <X className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      {msg("artifacts.tab_menu.close")}
                    </ContextMenuItem>
                    <ContextMenuSeparator />
                    <ContextMenuItem
                      disabled={row.length < 2}
                      onSelect={() => askCloseAround(tab, "others")}
                    >
                      <XSquare className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      {msg("artifacts.tab_menu.close_others")}
                    </ContextMenuItem>
                    <ContextMenuItem
                      disabled={row.at(-1)?.id === tab.id}
                      onSelect={() => askCloseAround(tab, "right")}
                    >
                      <ArrowLineRight
                        className="size-4 shrink-0 text-muted-foreground rtl:-scale-x-100"
                        aria-hidden
                      />
                      {msg("artifacts.tab_menu.close_right")}
                    </ContextMenuItem>
                    <ContextMenuSeparator />
                    <ContextMenuItem disabled={reopenable.length === 0} onSelect={reopen}>
                      <ClockCounterClockwise
                        className="size-4 shrink-0 text-muted-foreground"
                        aria-hidden
                      />
                      {msg("artifacts.tab_menu.reopen")}
                    </ContextMenuItem>
                  </ContextMenuContent>
                </ContextMenu>
              );
            })}
          </div>
          {/* Right after the last tab, as in Chrome. The row shrinks before it, so it stays in
              view when the tabs overflow. */}
          <TooltipButton tooltip={msg("artifacts.new_tab")}>
            <button
              type="button"
              aria-label={msg("artifacts.new_tab")}
              className={cn(
                FOCUS_RING,
                "ms-1 me-1.5 flex size-7 shrink-0 items-center justify-center rounded-soft text-muted-foreground press duration-150 ease-out hover:bg-muted hover:text-foreground motion-reduce:transition-none",
              )}
              onClick={addTab}
            >
              <Plus className="size-3.5" aria-hidden />
            </button>
          </TooltipButton>
        </div>
        {/* Codex keeps every open tab mounted: a hidden Activity keeps the state and stops the effects. */}
        {reviewOpen && (
          <React.Activity key="review" mode={reviewShown ? "visible" : "hidden"}>
            <div className="min-h-0 flex-1">{changes}</div>
          </React.Activity>
        )}
        {opened.tabs.map((tab) => {
          const artifact = artifactOf(tab);
          if (tab.kind === "overview" || reviewTab(tab) || (tab.kind === "artifact" && !artifact))
            return null;
          const active = current === tab.id;
          const { Body } = TAB_VIEWS[tab.kind];
          if (tab.kind === "changes")
            return (
              <React.Activity key={tab.id} mode={active ? "visible" : "hidden"}>
                <div className="min-h-0 flex-1">
                  <DetachedFiles.Provider value>{changes}</DetachedFiles.Provider>
                </div>
              </React.Activity>
            );
          return (
            <React.Activity key={tab.id} mode={active ? "visible" : "hidden"}>
              <Body ctx={ctx} tab={tab} artifact={artifact} active={active} />
            </React.Activity>
          );
        })}
        {currentKind === "overview" && (
          // Laid out as Claude's activity panel: one row per pane with its status. The key plays
          // the entrance again when one more Overview tab opens.
          <div
            key={current}
            data-new-tab
            className="flex min-h-0 flex-1 flex-col overflow-y-auto p-2"
          >
            {LAUNCH_TILES.filter(
              (t) =>
                (hasFiles || t.kind !== "changes") &&
                offers(t.kind, localTabs, paired) &&
                (t.kind !== "devices" || engineOn) &&
                (t.kind !== "side-chats" || (engineOn && takesSideChats)) &&
                (t.kind !== "details" || (engineOn && takesDetails)) &&
                (t.kind !== "pull-requests" || (engineOn && hasPulls)) &&
                (t.kind !== "workflow" || hasWorkflow) &&
                (t.kind !== "terminal" || !terminalsFull(opened.tabs)) &&
                (t.kind !== "browser" || !browsersFull(opened.tabs)),
            ).map(({ kind, Icon, label }) => {
              const status = overviewStatus(kind);
              return (
                <button key={kind} type="button" className={ROW} onClick={() => launch(kind)}>
                  <Icon className="size-5 shrink-0 text-foreground" aria-hidden />
                  <span className="min-w-0 truncate">{label()}</span>
                  {status && (
                    <span
                      data-status={kind}
                      className="ms-auto flex min-w-0 items-center gap-1.5 text-muted-foreground"
                    >
                      {status.mark && (
                        <span aria-hidden className="inline-flex shrink-0">
                          <SidebarRowStatusMark status={status.mark} label={status.text} />
                        </span>
                      )}
                      <span className="truncate">{status.text}</span>
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}
        {renderPicker && (
          <PickerSlot
            render={renderPicker}
            open={picking}
            onOpenChange={setPicking}
            onPick={pickFile}
          />
        )}
      </div>
      <CloseTerminalDialog
        open={terminalClose.question.open}
        command={terminalClose.question.command}
        onOpenChange={(open) => !open && terminalClose.drop()}
        onConfirm={() => {
          // A second click while the dialog fades out must not close again.
          if (terminalClose.question.open) terminalClose.question.close();
          terminalClose.drop();
        }}
      />
    </FileTabsContext.Provider>
  );
}

// A JSX slot, not a direct call: the React Compiler forbids a render-time call that gets
// handlers which read refs.
function PickerSlot({
  render,
  ...props
}: FilePickerProps & { render: (props: FilePickerProps) => React.ReactNode }) {
  return render(props);
}

function reducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

// A closing chip fades and shrinks to zero width before its tab leaves, so its neighbors slide
// into its place. Its close runs at the end; a second click while it leaves does nothing.
// Reduced motion keeps only a short fade. Without the Web Animations API the close runs at once.
function leave(chip: HTMLElement | null, done: () => void) {
  if (chip?.dataset.leaving !== undefined) return;
  if (!chip?.animate) return done();
  chip.dataset.leaving = "";
  chip.style.pointerEvents = "none";
  const reduced = reducedMotion();
  const anim = chip.animate(
    reduced
      ? [{ opacity: 1 }, { opacity: 0 }]
      : [
          { opacity: 1, transform: "none", width: `${chip.offsetWidth}px`, overflow: "hidden" },
          {
            opacity: 0,
            transform: "scale(0.94)",
            width: "0px",
            paddingInline: "0px",
            marginInlineEnd: "-4px",
            overflow: "hidden",
          },
        ],
    // Held at the end, so the chip does not flash back before React removes it.
    { duration: reduced ? 100 : 160, easing: "cubic-bezier(0.16, 1, 0.3, 1)", fill: "forwards" },
  );
  anim.onfinish = done;
}

// Every tab body below the tab row fades and rises in when it shows. A hidden Activity sets
// display: none, and the browser restarts a CSS animation when display comes back, so this
// replays each time a tab opens or is selected, with no state. Reduced motion keeps the fade.
const BODY_ENTER =
  "[&>*:not(:first-child)]:animate-in [&>*:not(:first-child)]:fade-in-0 [&>*:not(:first-child)]:duration-200 [&>*:not(:first-child)]:ease-(--ease-snappy) motion-safe:[&>*:not(:first-child)]:slide-in-from-bottom-1";

const ROW =
  "group flex h-10 w-full shrink-0 cursor-pointer items-center gap-2 rounded-lg px-2.5 text-start text-[15px] leading-[1.375rem] text-foreground transition-colors hover:bg-muted focus-visible:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";
