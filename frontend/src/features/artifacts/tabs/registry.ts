/**
 * The chat pane's tab model (SKY-1150). Changes, Tasks and Library are fixed tabs:
 * always shown, never closed. Setup, Data and Artifact tabs open on request, each
 * with a fixed id, so a second open of the same thing focuses its tab. At most one
 * opened tab is a preview: the next preview replaces it, and a pin, an edit or a
 * double-click keeps it. The model is pure, so the pane, the chat and the saved
 * `pane_tabs` of a chat all read it the same way.
 */

import type * as React from "react";

import type { ConnectorProvider } from "@/shared/lib/api";

import type { ArtifactJobsState } from "../hooks/use-artifact-jobs";
import type { PaneTab, UiLibrary } from "../hooks/use-artifacts";

export type TabKind = "changes" | "tasks" | "library" | "artifact" | "setup" | "data";

export const TAB_KINDS: readonly TabKind[] = [
  "changes",
  "tasks",
  "library",
  "artifact",
  "setup",
  "data",
];

/** The fixed tabs, in their order at the row's start. */
export const FIXED_KINDS: readonly TabKind[] = ["changes", "tasks", "library"];

/** One opened tab, as `pane_tabs` stores it. */
export interface OpenTab {
  id: string;
  kind: TabKind;
  /** The artifact or dataset the tab shows; null for a tab with one instance (Setup). */
  ref: string | null;
  pinned: boolean;
  preview: boolean;
}

/** The opened tabs in the order they opened, and the selected tab's id. */
export interface PaneTabs {
  tabs: readonly OpenTab[];
  /** A fixed tab's kind or an opened tab's id; null selects Changes. */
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
}

/** What a tool result asks of the pane. */
export type PaneTabAction = { type: "open"; tab: TabRequest } | { type: "launch" };

export const EMPTY_TABS: PaneTabs = { tabs: [], active: null };

// The backend keeps at most this many saved tabs (`pane_tabs` max_length, SKY-1148).
const MAX_SAVED_TABS = 50;

/** Sent by `openPaneTab`; the pane on screen opens or focuses the tab. */
export const PANE_TAB_OPEN_EVENT = "skynet:pane-tab-open";

/** Sent by `requestSetupLaunch`; the Setup tab starts the run that the agent queued. */
export const SETUP_LAUNCH_EVENT = "skynet:setup-launch";

// The tools whose results carry a tab or the launch action (SKY-1149).
const TAB_TOOLS: ReadonlySet<string> = new Set([
  "open_tab",
  "start_optimization",
  "launch_optimization",
]);

// Each connector the backend gives a `<provider>_import` chat tool (SKY-1151). The
// Record type makes typecheck fail when `ConnectorProvider` gains a provider that this lacks.
const CONNECTOR_IMPORT_PROVIDERS: Record<ConnectorProvider, true> = {
  huggingface: true,
  kaggle: true,
  google_sheets: true,
  google_drive: true,
  onedrive: true,
  github: true,
  gitlab: true,
  bitbucket: true,
  s3: true,
  gcs: true,
  azure_blob: true,
  postgres: true,
  mysql: true,
  supabase: true,
  bigquery: true,
  snowflake: true,
  foundry: true,
  langfuse: true,
  langsmith: true,
  braintrust: true,
  notion: true,
};
const CONNECTOR_IMPORT_TOOLS: ReadonlySet<string> = new Set(
  Object.keys(CONNECTOR_IMPORT_PROVIDERS).map((provider) => `${provider}_import`),
);

/**
 * Check that a value names a tab kind.
 *
 * Args:
 *   value: Any value.
 *
 * Returns:
 *   True for one of `TAB_KINDS`.
 */
export function isTabKind(value: unknown): value is TabKind {
  return typeof value === "string" && (TAB_KINDS as readonly string[]).includes(value);
}

/**
 * Give the fixed id of a tab, so one thing has one tab.
 *
 * Args:
 *   kind: The tab's kind.
 *   ref: The artifact or dataset id; ignored for the fixed tabs and Setup.
 *
 * Returns:
 *   The kind for a fixed tab and Setup, `data:<ref>` and `artifact:<ref>` for the others.
 */
export function tabId(kind: TabKind, ref: string | null): string {
  if (kind === "data" || kind === "artifact") return ref ? `${kind}:${ref}` : kind;
  return kind;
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
  if (FIXED_KINDS.includes(request.kind))
    return state.active === id ? state : { ...state, active: id };
  const existing = state.tabs.find((t) => t.id === id);
  if (existing) {
    // An open that is not a preview keeps a preview tab, as a double-click does.
    const tabs =
      existing.preview && !request.preview
        ? state.tabs.map((t) => (t.id === id ? { ...t, preview: false } : t))
        : state.tabs;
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
  if (at < 0) return { tabs: [...state.tabs, tab], active: id };
  const tabs = [...state.tabs];
  tabs[at] = tab;
  return { tabs, active: id };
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
 *   The new state; the same state for a fixed tab or an id that is not open.
 */
export function closeTab(state: PaneTabs, id: string): PaneTabs {
  const at = state.tabs.findIndex((t) => t.id === id);
  if (at < 0) return state;
  const tabs = state.tabs.filter((t) => t.id !== id);
  if (state.active !== id) return { tabs, active: state.active };
  return { tabs, active: tabs[Math.min(at, tabs.length - 1)]?.id ?? null };
}

/**
 * Select a fixed tab or an opened tab.
 *
 * Args:
 *   state: The opened tabs and the selection.
 *   id: A fixed kind or an opened tab's id; null selects Changes.
 *
 * Returns:
 *   The new state; the same state for an id that is not a tab.
 */
export function selectTab(state: PaneTabs, id: string | null): PaneTabs {
  if (state.active === id) return state;
  const known =
    id === null || FIXED_KINDS.includes(id as TabKind) || state.tabs.some((t) => t.id === id);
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
 *   The request, or null when the kind is unknown or an Artifact tab has no ref.
 */
export function parseTabRequest(raw: unknown): TabRequest | null {
  const tab = asRecord(raw);
  if (!tab || !isTabKind(tab.kind)) return null;
  const ref = typeof tab.ref === "string" && tab.ref ? tab.ref : null;
  // A Data tab with no ref is the dataset list (SKY-1153); an Artifact tab needs its artifact.
  if (tab.kind === "artifact" && !ref) return null;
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
    if (!request || FIXED_KINDS.includes(request.kind)) continue;
    const pinned = isRecord(item) && item.pinned === true;
    state = openTab(state, { ...request, preview: request.preview && !pinned });
    if (pinned) state = pinTab(state, tabId(request.kind, request.ref));
  }
  const active = typeof value.active === "string" ? value.active : null;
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
 *   the oldest tabs that are not pinned and not selected go first.
 */
export function paneTabsSnapshot(state: PaneTabs): PaneTabsSnapshot {
  const tabs: unknown[] = [
    ...state.tabs.map(({ id, kind, ref, pinned, preview }) => ({ id, kind, ref, pinned, preview })),
    ...(state.unknown ?? []),
  ];
  while (tabs.length > MAX_SAVED_TABS) {
    const at = tabs.findIndex((t) => !isRecord(t) || (t.pinned !== true && t.id !== state.active));
    tabs.splice(Math.max(at, 0), 1);
  }
  return { tabs, active: state.active };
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
  /** The chat whose jobs and runs the Tasks tab lists. */
  conversationId: string | null;
  /** The chat that the pane shows, local or hosted; null for a blank chat. */
  chatKey: string | null;
  /** Changes on each chat change, but not when a blank chat becomes a chat on its first turn. */
  paneChat: number;
  /** The empty-tab ask actions that already sent their agent turn in this chat. */
  asked: ReadonlySet<string>;
  /** Mark one ask action as sent in this chat. */
  markAsked: (id: string) => void;
  background: ArtifactJobsState;
  /** The job whose details the Tasks tab shows. */
  jobDetail: string | null;
  setJobDetail: (id: string | null) => void;
  library: UiLibrary;
  onVersion: (key: string, version: number | null) => void;
  onTitle: (key: string, title: string) => void;
  onSendError?: (prompt: string) => void;
  onShowChat?: () => void;
  /** The agent's queued launches that the Setup tab has not taken; 0 when none wait. */
  setupLaunch: number;
  /** The Setup tab started the run, so the queued launches are taken. */
  takeSetupLaunch: () => void;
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
}
