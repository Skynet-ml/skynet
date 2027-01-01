/**
 * The chat pane's tab model (SKY-1150). Every tab opens on request and closes, as
 * in Codex's side panel. Each tab has a fixed id, so a second open of the same
 * thing focuses its tab. At most one
 * opened tab is a preview: the next preview replaces it, and a pin, an edit or a
 * double-click keeps it. The model is pure, so the pane, the chat and the saved
 * `pane_tabs` of a chat all read it the same way.
 */

import type * as React from "react";

import type { Message } from "@/shared/ui/agent/model-parts";
import type { ConnectorProvider } from "@/shared/lib/api";

import type { ArtifactJobsState } from "../hooks/use-artifact-jobs";
import type { PaneTab, UiLibrary } from "../hooks/use-artifacts";

export type TabKind =
  | "overview"
  | "changes"
  | "tasks"
  | "library"
  | "artifact"
  | "setup"
  | "data"
  | "file"
  | "issue"
  | "pull-request"
  | "pull-requests"
  | "subagents"
  | "side-chats"
  | "details"
  | "optimizations"
  | "terminal"
  | "browser"
  | "devices"
  | "workflow";

export const TAB_KINDS: readonly TabKind[] = [
  "overview",
  "changes",
  "tasks",
  "library",
  "artifact",
  "setup",
  "data",
  "file",
  "issue",
  "pull-request",
  "pull-requests",
  "subagents",
  "side-chats",
  "details",
  "optimizations",
  "terminal",
  "browser",
  "devices",
  "workflow",
];

/** The kinds whose selection the artifact pane holds; saves before closable tabs left them out of the row. */
const FIXED_KINDS: readonly TabKind[] = ["changes", "tasks", "library"];

/** The kinds with one tab that shows the last opened ref. */
const ONE_TAB_KINDS: readonly TabKind[] = ["subagents", "issue", "pull-request"];

/** One opened tab, as `pane_tabs` stores it. */
export interface OpenTab {
  id: string;
  kind: TabKind;
  /**
   * The artifact, dataset or file path the tab shows; null for a tab with one instance (Setup).
   * The Subagents tab keeps its selected subagent's call id here; null shows the list.
   */
  ref: string | null;
  pinned: boolean;
  preview: boolean;
}

/** The opened tabs in the order they opened, and the selected tab's id. */
export interface PaneTabs {
  tabs: readonly OpenTab[];
  /** An opened tab's id; null selects none. */
  active: string | null;
  /** Saved entries of tab kinds that this client does not know; a save keeps them. */
  unknown?: readonly unknown[];
}

/** The tabs in the shape that `pane_tabs` stores. */
export interface PaneTabsSnapshot {
  tabs: unknown[];
  active: string | null;
}

/** A request to open or focus a tab. */
export interface TabRequest {
  kind: TabKind;
  ref: string | null;
  preview: boolean;
  /** The agent used a page of the browser: with no page left, the user closed it, and no tab opens. */
  usedPage?: boolean;
  /** The app offers the tab in an open pane: an open tab of this kind stays where it is, and a side chat stays in front. */
  offered?: boolean;
  /** Only change the pull request tab in front that shows this address; open nothing else. */
  follows?: string;
  /** Open one more Terminal tab. It gets the new tab's id before that tab starts its shell. */
  ownShell?: (id: string) => void;
}

/** What a tool result asks of the pane. */
export type PaneTabAction = { type: "open"; tab: TabRequest } | { type: "launch" };

export const EMPTY_TABS: PaneTabs = { tabs: [], active: null };

// The backend keeps at most this many saved tabs (`pane_tabs` max_length, SKY-1148).
const MAX_SAVED_TABS = 50;
// The backend's `PaneTab` limits; one tab over them would fail the whole save.
const MAX_ID = 200;
const MAX_REF = 512;

/** Sent by `openPaneTab`; the pane on screen opens or focuses the tab. */
export const PANE_TAB_OPEN_EVENT = "skynet:pane-tab-open";

/** Sent by `requestSetupLaunch`; the Setup tab starts the run that the agent queued. */
export const SETUP_LAUNCH_EVENT = "skynet:setup-launch";

// The tools whose results carry a tab or the launch action (SKY-1149). The terminal tools
// are not here: only the user opens the Terminal tab.
const TAB_TOOLS: ReadonlySet<string> = new Set([
  "open_tab",
  "start_optimization",
  "launch_optimization",
]);

// The built-in browser's tools that change what the page shows open the Browser tab, so the
// user watches the agent's page. Their results are plain text, with no tab in them.
const BROWSER_TAB_TOOLS: ReadonlySet<string> = new Set([
  "navigate",
  "tabs_create",
  "tabs_select",
  "browser_batch",
]);

// Each connector the backend gives a `<provider>_import` chat tool (SKY-1151). The
// Record type makes typecheck fail when `ConnectorProvider` gains a provider that this lacks.
// GitHub and GitLab serve data through their MCP presets now, so they have no import tool (SKY-1321).
const CONNECTOR_IMPORT_PROVIDERS: Record<Exclude<ConnectorProvider, "github" | "gitlab">, true> = {
  huggingface: true,
  langfuse: true,
  notion: true,
};
// `save_as_dataset` saves rows from any MCP tool result and opens the Data tab too (SKY-1321).
const CONNECTOR_IMPORT_TOOLS: ReadonlySet<string> = new Set([
  ...Object.keys(CONNECTOR_IMPORT_PROVIDERS).map((provider) => `${provider}_import`),
  "save_as_dataset",
]);

/**
 * Check that a value names a tab kind.
 *
 * Args:
 *   value: Any value.
 *
 * Returns:
 *   True for one of `TAB_KINDS`.
 */
function isTabKind(value: unknown): value is TabKind {
  return typeof value === "string" && (TAB_KINDS as readonly string[]).includes(value);
}

/**
 * Give the fixed id of a tab, so one thing has one tab.
 *
 * Args:
 *   kind: The tab's kind.
 *   ref: The artifact or dataset id, or the file path; ignored for the fixed tabs and Setup.
 *
 * Returns:
 *   The kind for a fixed tab and Setup, `<kind>:<ref>` for the others.
 */
export function tabId(kind: TabKind, ref: string | null): string {
  if (kind === "data" || kind === "artifact" || kind === "file") return ref ? `${kind}:${ref}` : kind;
  return kind;
}

// An extra tab's id is its kind's first id with a number: `tasks#2`.
const INSTANCE =
  /^(overview|changes|tasks|library|data|setup|subagents|optimizations|terminal|browser|devices|workflow)#[1-9]\d*$/;

/**
 * Check that an id names an extra tab of a kind, opened beside its first tab.
 *
 * Args:
 *   id: An opened tab's id.
 *
 * Returns:
 *   True for an id such as `tasks#2`.
 */
export function isInstance(id: string): boolean {
  return INSTANCE.test(id);
}

/**
 * Open one more tab of a kind, after the tabs that are open, and select it.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   kind: Any kind but an artifact or a file.
 *   id: The extra tab's id, from a save; absent gives the lowest free number.
 *
 * Returns:
 *   The new state; the same state for an id that is open already.
 */
export function addInstance(state: PaneTabs, kind: TabKind, id?: string): PaneTabs {
  if (id && state.tabs.some((t) => t.id === id)) return state;
  let next = id;
  for (let n = 2; !next; n++) {
    const candidate = `${tabId(kind, null)}#${n}`;
    if (!state.tabs.some((t) => t.id === candidate)) next = candidate;
  }
  const tab: OpenTab = { id: next, kind, ref: null, pinned: false, preview: false };
  return { ...state, tabs: [...state.tabs, tab], active: next };
}

/**
 * Bring an Overview tab to the front: the one that is open, else a new one.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *
 * Returns:
 *   The new state, with an Overview tab selected; the same state with no tab open,
 *   as an empty pane shows the Overview by itself.
 */
export function showOverview(state: PaneTabs): PaneTabs {
  if (state.tabs.length === 0) return state;
  const open = state.tabs.find((t) => t.kind === "overview");
  return open
    ? { ...state, active: open.id }
    : openTab(state, { kind: "overview", ref: null, preview: false });
}

/**
 * Put a tab in the place of another, which leaves the row.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   id: The tab that leaves.
 *   by: The open tab that takes its place.
 *
 * Returns:
 *   The new state; the same state when one of the two is not open.
 */
export function replaceTab(state: PaneTabs, id: string, by: string): PaneTabs {
  const tab = state.tabs.find((t) => t.id === by);
  if (!tab || !state.tabs.some((t) => t.id === id)) return state;
  return {
    ...state,
    tabs: state.tabs.filter((t) => t.id !== by).map((t) => (t.id === id ? tab : t)),
  };
}

/**
 * Open a tab, or focus it when its id is open already.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   request: The tab to open.
 *
 * Returns:
 *   The new state, with the tab selected. A new preview takes the old preview's place.
 */
export function openTab(state: PaneTabs, request: TabRequest): PaneTabs {
  const id = tabId(request.kind, request.ref);
  const existing = state.tabs.find((t) => t.id === id);
  if (existing) {
    if (request.offered) return state;
    // An open that is not a preview keeps a preview tab, as a double-click does.
    const tabs =
      existing.preview && !request.preview
        ? state.tabs.map((t) => (t.id === id ? { ...t, preview: false } : t))
        : state.tabs;
    // An automatic open uses the first Subagents tab, so another subagent shows in that tab.
    // Another issue or pull request of the chat also takes the place of the first.
    if (ONE_TAB_KINDS.includes(request.kind) && existing.ref !== request.ref)
      return setTabRef({ tabs, active: id }, id, request.ref);
    return { tabs, active: id };
  }
  const tab: OpenTab = {
    id,
    kind: request.kind,
    ref: request.ref,
    pinned: false,
    preview: request.preview,
  };
  const at = request.preview ? state.tabs.findIndex((t) => t.preview) : -1;
  const behind = request.offered && state.tabs.find((t) => t.id === state.active)?.kind === "side-chats";
  if (at < 0) return { tabs: [...state.tabs, tab], active: behind ? state.active : id };
  const tabs = [...state.tabs];
  tabs[at] = tab;
  return { tabs, active: id };
}

/**
 * Show a page in its own tab: focus the tab that holds it, else use a tab with no
 * page, else open one more tab.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   kind: The tab's kind; not an artifact or a file.
 *   ref: The page's id.
 *   live: The ids of the open pages; a tab whose page is not among them has no page.
 *
 * Returns:
 *   The new state, with the page's tab selected.
 */
export function openPageTab(
  state: PaneTabs,
  kind: TabKind,
  ref: string,
  live?: ReadonlySet<string>,
): PaneTabs {
  const own = state.tabs.filter((t) => t.kind === kind);
  const holder = own.find((t) => t.ref === ref);
  if (holder) return { ...state, active: holder.id };
  const empty = own.find((t) => t.ref === null || (live && !live.has(t.ref)));
  if (empty) return setTabRef({ ...state, active: empty.id }, empty.id, ref);
  const first = tabId(kind, null);
  const next = addInstance(state, kind, state.tabs.some((t) => t.id === first) ? undefined : first);
  return next.active ? setTabRef(next, next.active, ref) : next;
}

/**
 * Change what an opened tab shows, such as the Subagents tab's selected subagent.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   id: The tab.
 *   ref: The new ref; null for the tab's list.
 *
 * Returns:
 *   The new state; the same state when the tab is not open or already shows the ref.
 */
export function setTabRef(state: PaneTabs, id: string, ref: string | null): PaneTabs {
  if (!state.tabs.some((t) => t.id === id && t.ref !== ref)) return state;
  return { ...state, tabs: state.tabs.map((t) => (t.id === id ? { ...t, ref } : t)) };
}

/**
 * Make a preview tab a normal tab: the user edited it or double-clicked it.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   id: The tab to keep.
 *
 * Returns:
 *   The new state; the same state when the tab is not a preview.
 */
export function keepTab(state: PaneTabs, id: string): PaneTabs {
  if (!state.tabs.some((t) => t.id === id && t.preview)) return state;
  return { ...state, tabs: state.tabs.map((t) => (t.id === id ? { ...t, preview: false } : t)) };
}

/**
 * Pin or unpin a tab. A pinned tab is never a preview.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   id: The tab to pin.
 *   pinned: The new pin.
 *
 * Returns:
 *   The new state.
 */
export function pinTab(state: PaneTabs, id: string, pinned = true): PaneTabs {
  if (!state.tabs.some((t) => t.id === id)) return state;
  return {
    ...state,
    tabs: state.tabs.map((t) =>
      t.id === id ? { ...t, pinned, preview: pinned ? false : t.preview } : t,
    ),
  };
}

/**
 * Close an opened tab. A closed selected tab gives the selection to its neighbor.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   id: The tab to close.
 *
 * Returns:
 *   The new state; the same state for an id that is not open.
 */
export function closeTab(state: PaneTabs, id: string): PaneTabs {
  const at = state.tabs.findIndex((t) => t.id === id);
  if (at < 0) return state;
  const tabs = state.tabs.filter((t) => t.id !== id);
  if (state.active !== id) return { tabs, active: state.active };
  return { tabs, active: tabs[Math.min(at, tabs.length - 1)]?.id ?? null };
}

/**
 * Select an opened tab.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   id: An opened tab's id; null selects none.
 *
 * Returns:
 *   The new state; the same state for an id that is not a tab.
 */
function selectTab(state: PaneTabs, id: string | null): PaneTabs {
  if (state.active === id) return state;
  const known = id === null || state.tabs.some((t) => t.id === id);
  return known ? { ...state, active: id } : state;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// Tool results arrive as objects or as JSON text.
function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value === "string") {
    try {
      return asRecord(JSON.parse(value));
    } catch {
      return null;
    }
  }
  return isRecord(value) ? value : null;
}

/**
 * Read a tab request from a tool's `tab` object.
 *
 * Args:
 *   raw: The `tab` value: `{kind, ref, preview}`.
 *
 * Returns:
 *   The request, or null when the kind is unknown or an Artifact or File tab has no ref.
 */
function parseTabRequest(raw: unknown): TabRequest | null {
  const tab = asRecord(raw);
  if (!tab || !isTabKind(tab.kind)) return null;
  const ref = typeof tab.ref === "string" && tab.ref ? tab.ref : null;
  // A Data tab with no ref is the dataset list (SKY-1153); an Artifact tab needs its artifact.
  if ((tab.kind === "artifact" || tab.kind === "file") && !ref) return null;
  // A Data tab's ref goes into API paths, so only a dataset id's shape gets through.
  if (tab.kind === "data" && ref !== null && !isDatasetId(ref)) return null;
  return { kind: tab.kind, ref, preview: tab.preview === true };
}

// Dataset ids are UUIDs (the backend writes `uuid4().hex`; the dashed form is also accepted).
const DATASET_ID = /^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$/i;

/**
 * Check that a value has the shape of a dataset id, so it is safe in an API path.
 *
 * Args:
 *   value: A dataset id from a link, a tool result or saved tabs.
 *
 * Returns:
 *   True for a UUID, with or without dashes.
 */
export function isDatasetId(value: string): boolean {
  return DATASET_ID.test(value);
}

/**
 * Read what a live tool result asks of the pane.
 *
 * Args:
 *   tool: The tool's name.
 *   status: The tool call's end status.
 *   result: The tool's result: `{status: "queued", tab}` or `{status: "queued", action: "launch"}`.
 *     A `<provider>_import` result opens only its dataset's Data tab.
 *   live: The result came from the chat on screen while it streamed. A chat's
 *     history and a chat in the background open no tabs.
 *
 * Returns:
 *   The tab to open, the launch, or null.
 */
export function paneTabAction(
  tool: string,
  status: string,
  result: unknown,
  live: boolean,
): PaneTabAction | null {
  if (live && status === "ok" && BROWSER_TAB_TOOLS.has(tool))
    return { type: "open", tab: { kind: "browser", ref: null, preview: false, usedPage: true } };
  const connectorImport = CONNECTOR_IMPORT_TOOLS.has(tool);
  if (!live || status !== "ok" || !(TAB_TOOLS.has(tool) || connectorImport)) return null;
  const body = asRecord(result);
  if (body?.status !== "queued") return null;
  if (body.action === "launch") return connectorImport ? null : { type: "launch" };
  const tab = parseTabRequest(body.tab);
  // A connector import only opens the dataset that it saved.
  if (connectorImport && (tab?.kind !== "data" || !tab.ref)) return null;
  return tab ? { type: "open", tab } : null;
}

/**
 * Read a chat's saved `pane_tabs`. A missing or broken value is empty.
 *
 * Args:
 *   raw: The conversation's `pane_tabs` field.
 *
 * Returns:
 *   The opened tabs with their fixed ids, at most one preview, and a known selection.
 */
export function parsePaneTabs(raw: unknown): PaneTabs {
  const value = asRecord(raw);
  // A new object for each chat, so a pane that restores one chat's empty tabs restores the next one's too.
  if (!value || !Array.isArray(value.tabs)) return { tabs: [], active: null };
  let state = EMPTY_TABS;
  const unknown: unknown[] = [];
  for (const item of value.tabs) {
    // A newer client's kind stays in the save, so this client does not delete it.
    if (isRecord(item) && typeof item.kind === "string" && !isTabKind(item.kind)) {
      unknown.push(item);
      continue;
    }
    const request = parseTabRequest(item);
    if (!request) continue;
    const pinned = isRecord(item) && item.pinned === true;
    const id = isRecord(item) && typeof item.id === "string" ? item.id : "";
    // An extra Subagents tab keeps the subagent that it shows, and an extra Terminal tab its split
    // shells; other extra tabs save no ref.
    const plain = request.ref === null || ["subagents", "terminal"].includes(request.kind);
    if (isInstance(id) && plain && id.startsWith(`${request.kind}#`)) {
      state = setTabRef(addInstance(state, request.kind, id), id, request.ref);
      if (pinned) state = pinTab(state, id);
      continue;
    }
    state = openTab(state, { ...request, preview: request.preview && !pinned });
    if (pinned) state = pinTab(state, tabId(request.kind, request.ref));
  }
  const active = typeof value.active === "string" ? value.active : null;
  // An old save selected a fixed tab with no row, so its selection opens that tab.
  if (active && FIXED_KINDS.includes(active as TabKind) && !state.tabs.some((t) => t.id === active))
    state = openTab(state, { kind: active as TabKind, ref: null, preview: false });
  const tabs = {
    tabs: state.tabs,
    active: selectTab(state, active).active === active ? active : null,
  };
  return unknown.length ? { ...tabs, unknown } : tabs;
}

/**
 * Give the tabs in the shape that `pane_tabs` stores.
 *
 * Args:
 *   state: The opened tabs, the selection and the saved entries of unknown kinds.
 *
 * Returns:
 *   A plain copy for the conversation PATCH, with at most 50 tabs. Over the cap,
 *   the oldest tabs that are not pinned and not selected go first. A tab with a
 *   file path too long for the backend is not saved.
 */
export function paneTabsSnapshot(state: PaneTabs): PaneTabsSnapshot {
  const fits = (t: OpenTab) => t.id.length <= MAX_ID && (t.ref?.length ?? 0) <= MAX_REF;
  const tabs: unknown[] = [
    ...state.tabs
      .filter(fits)
      .map(({ id, kind, ref, pinned, preview }) => ({ id, kind, ref, pinned, preview })),
    ...(state.unknown ?? []),
  ];
  while (tabs.length > MAX_SAVED_TABS) {
    const at = tabs.findIndex((t) => !isRecord(t) || (t.pinned !== true && t.id !== state.active));
    tabs.splice(Math.max(at, 0), 1);
  }
  return { tabs, active: state.active && state.active.length <= MAX_ID ? state.active : null };
}

/**
 * Put the saved tabs that this window does not show back at their place, so a save does not delete them.
 *
 * Args:
 *   tabs: The tabs that the window shows.
 *   saved: The chat's saved tabs, in their order.
 *   shows: Whether the window shows a kind of tab.
 *
 * Returns:
 *   The tabs to save: each hidden tab follows the saved tab that was before it.
 */
export function withHiddenTabs(
  tabs: readonly OpenTab[],
  saved: readonly OpenTab[],
  shows: (kind: TabKind) => boolean,
): OpenTab[] {
  const all = [...tabs];
  saved.forEach((tab, i) => {
    if (shows(tab.kind) || all.some((t) => t.id === tab.id)) return;
    const before = saved.slice(0, i).findLast((b) => all.some((t) => t.id === b.id));
    all.splice(all.findIndex((t) => t.id === before?.id) + 1, 0, tab);
  });
  return all;
}

// A pane on screen sets this while `openPaneTab` dispatches.
let paneTabShown = false;

/** Tell `openPaneTab` that a pane on screen took its request. */
export function markPaneTabShown(): void {
  paneTabShown = true;
}

/**
 * Ask the pane on screen to open or focus a tab.
 *
 * Args:
 *   request: The tab to open.
 *
 * Returns:
 *   False when no pane on screen took the request.
 */
export function openPaneTab(request: TabRequest): boolean {
  paneTabShown = false;
  window.dispatchEvent(new CustomEvent<TabRequest>(PANE_TAB_OPEN_EVENT, { detail: request }));
  return paneTabShown;
}

/** Pass the agent's queued launch to the Setup tab; the pane holds it until that tab takes it. */
export function requestSetupLaunch(): void {
  window.dispatchEvent(new Event(SETUP_LAUNCH_EVENT));
}

/** What every tab's label and body get from the pane. */
export interface TabContext {
  /** The Changes pane, from the host. */
  changes: React.ReactNode;
  /** The chat whose jobs the Tasks tab and runs the Optimizations tab list. */
  conversationId: string | null;
  /** The chat that the pane shows, local or hosted; null for a blank chat. */
  chatKey: string | null;
  /** The chat's project folder on this Mac; file links in the terminal's output open from it. */
  folder?: string | null;
  /** Changes on each chat change, but not when a blank chat becomes a chat on its first turn. */
  paneChat: number;
  /** False while the host hides the pane; the open tab stays mounted, so its clock and live screen stop. */
  shown?: boolean;
  background: ArtifactJobsState;
  /** The job whose details the Tasks tab shows. */
  jobDetail: string | null;
  setJobDetail: (id: string | null) => void;
  library: UiLibrary;
  onVersion: (key: string, version: number | null) => void;
  onTitle: (key: string, title: string) => void;
  onSendError?: (prompt: Message) => void;
  onShowChat?: () => void;
  /** The agent's queued launches that the Setup tab has not taken; 0 when none wait. */
  setupLaunch: number;
  /** The Setup tab started the run, so the queued launches are taken. */
  takeSetupLaunch: () => void;
  /** Change what an opened tab shows; the Subagents tab selects a subagent with it. */
  setTabRef?: (id: string, ref: string | null) => void;
  /** Close an opened tab; the Browser tab closes itself when its page is gone. */
  closeTab?: (id: string) => void;
  /** The refs of the opened tabs of a kind; each Browser tab holds one page. */
  tabRefs?: (kind: TabKind) => ReadonlyArray<string | null>;
  /** The opened Terminal tabs, for a free shell number. */
  terminalTabs?: () => readonly OpenTab[];
  /** Give the ref its own tab of the kind (`openPageTab`), and select it unless `behind`. */
  openTab?: (kind: TabKind, ref: string, behind?: boolean) => void;
}

export interface TabProps {
  ctx: TabContext;
  tab: OpenTab;
  /** The artifact the tab shows; set only for an Artifact tab. */
  artifact?: PaneTab;
  active: boolean;
}

/** How one tab kind draws: each kind's file exports one, and the pane's map holds them all. */
export interface TabView {
  /** The tab's name, for the close button's label. */
  name: (props: TabProps) => string;
  /** The button's content: icon, name and any signal dot. */
  Label: React.ComponentType<TabProps>;
  /** What the pane shows while the tab is selected. */
  Body: React.ComponentType<TabProps>;
  /** Frees what the tab held, when the user closes it. */
  onClose?: (tab: OpenTab, ctx: TabContext) => void;
  /** The name of the program that a close stops, or null when none runs. No check: a close stops nothing. */
  running?: (tab: OpenTab, ctx: TabContext) => Promise<string | null> | null;
}
