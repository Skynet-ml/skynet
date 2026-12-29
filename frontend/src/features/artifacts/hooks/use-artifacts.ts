"use client";

import * as React from "react";

import { NO_EDITS_IN_ROWS, artifactEdits } from "@/shared/lib/list-edits";
import { listLibrary, listReceivedShares, listWorkspaceArtifacts } from "../lib/api";
import type { ArtifactKind, ArtifactSummary, LibraryEntry, ReceivedShare } from "../lib/types";

/**
 * The pane's tabs: Changes, then one tab for each open artifact. The chat's
 * artifact cards talk to the pane through two window events, so the chat and
 * the pane do not share a React tree.
 */

export const ARTIFACT_OPEN_EVENT = "skynet:artifact-open";
const ARTIFACT_DRAFT_EVENT = "skynet:artifact-draft";
const ARTIFACT_DRAFT_END_EVENT = "skynet:artifact-draft-end";

/** The selection key of the Changes tab. */
export const CHANGES_TAB = "changes";

/** The selection key of the Background tab: the chat's jobs and runs (SKY-1069). */
export const JOBS_TAB = "jobs";

/** The selection key of the Artifacts tab: the user's UI library and received shares (SKY-1057). */
export const LIBRARY_TAB = "library";

/** The library or the received shares changed, so every list reads them again. */
export const LIBRARY_CHANGED_EVENT = "skynet:ui-library-changed";

/**
 * The agent panel's chat store sends this after a chat delete or rename. The workspace artifact
 * list shows each artifact's chat title, so it reads again. The name is the store's own
 * ``CONVERSATIONS_CHANGED_EVENT``; an import from agent-panel would make a cycle of features.
 */
export const CONVERSATIONS_CHANGED_EVENT = "skynet:conversations-changed";

const FIXED_TABS: ReadonlySet<string> = new Set([CHANGES_TAB, JOBS_TAB, LIBRARY_TAB]);

/** What the agent writes while its artifact call still runs. */
export interface ArtifactDraft {
  /** The tool call's id. */
  callId: string;
  /** The artifact the call changes; null for a new one. */
  artifactId: string | null;
  title: string;
  kind: ArtifactKind | null;
  /** The text so far; null before the arguments arrive, or for an edit by replacement. */
  content: string | null;
  /** The placeholder call (`pending:N`) whose draft tab this started call takes over. */
  replaces?: string;
}

/** A draft's call ended with no saved result. */
export interface ArtifactDraftEnd {
  callId: string;
  artifactId: string | null;
  /** The call failed or was stopped; false when its row just went away. */
  failed: boolean;
}

export interface ArtifactOpen {
  id: string;
  /** A version to show; null shows the latest. */
  version?: number | null;
  /** The call whose draft tab this artifact takes over. */
  callId?: string;
  title?: string;
  kind?: ArtifactKind | null;
}

export interface PaneTab {
  /** The artifact's id, or `draft:<call id>` for a new artifact still being written. */
  key: string;
  /** The tab's first key; a takeover changes the key but not this, so the view stays mounted. */
  slot: string;
  id: string | null;
  title: string;
  kind: ArtifactKind | null;
  /** The version shown; null shows the latest. */
  version: number | null;
  /** A call writes the artifact now. */
  writing: boolean;
  /** The call that writes the artifact now, so an older call's end leaves it alone. */
  callId: string | null;
  /** The text the running call writes; null when no call runs or its text is not known. */
  draft: string | null;
  /** The call that wrote this new artifact failed, so nothing was saved. */
  failed: boolean;
  /** Bumps when the artifact changed, so the pane reads it again. */
  reload: number;
  /** The `reload` of the last save; a read from before it shows an older version. */
  saved: number;
}

export interface PaneState {
  tabs: readonly PaneTab[];
  /** `CHANGES_TAB`, `JOBS_TAB`, `LIBRARY_TAB` or a tab's key. */
  selected: string;
  /**
   * The calls whose writing tab the user closed, with that tab's key and the call's
   * latest text. Until an open, no call's draft for a closed key adds a tab.
   */
  closed: ReadonlyArray<{ callId: string; key: string; draft: string | null }>;
}

type TabState = Omit<PaneState, "closed">;

export type PaneAction =
  | ({ type: "open" } & ArtifactOpen)
  | { type: "draft"; draft: ArtifactDraft }
  | ({ type: "draft_end" } & ArtifactDraftEnd)
  | {
      type: "record";
      action: ({ type: "open" } & ArtifactOpen) | { type: "draft"; draft: ArtifactDraft };
    }
  | { type: "close"; key: string }
  | { type: "select"; key: string }
  | { type: "title"; key: string; title: string }
  | { type: "version"; key: string; version: number | null }
  | { type: "reset" };

export const EMPTY_PANE: PaneState = { tabs: [], selected: CHANGES_TAB, closed: [] };

const draftKey = (callId: string) => `draft:${callId}`;

// Placeholder ids start again at `pending:0` each turn, so a saved tab can still hold a
// slot that a new placeholder's key would take.
function freeSlot(tabs: readonly PaneTab[], key: string): string {
  let slot = key;
  for (let n = 1; tabs.some((t) => t.slot === slot); n++) slot = `${key}~${n}`;
  return slot;
}

/**
 * Apply one change to the pane's tabs.
 *
 * Args:
 *   state: The tabs, the selection and the closed writing calls.
 *   action: The change.
 *
 * Returns:
 *   The new state. Closing a tab never deletes its artifact.
 */
export function paneReducer(state: PaneState, action: PaneAction): PaneState {
  // A chat change drops the closed writing calls too, so a return to the chat shows their drafts.
  if (action.type === "reset") return EMPTY_PANE;
  const inner = action.type === "record" ? action.action : action;
  let closed = state.closed;
  let lifted: PaneState["closed"][number] | undefined;
  const has = (callId: string) => closed.some((c) => c.callId === callId);
  const without = (callId: string) => closed.filter((c) => c.callId !== callId);
  if (inner.type === "draft") {
    // Chunks come fast, so without this a closed writing tab would come back at once. A
    // call sends its text once, so the closed call keeps it for a reopen to show. A
    // second call on the same closed artifact stays closed too, as the tab holds one
    // writer. A tab the user left open still shows the other calls' drafts.
    const { callId, replaces, artifactId, content } = inner.draft;
    const key = artifactId ?? draftKey(callId);
    if (replaces && has(replaces))
      return { ...state, closed: [...without(replaces), { callId, key, draft: content }] };
    if (has(callId))
      return {
        ...state,
        closed: closed.map((c) => (c.callId === callId ? { ...c, draft: content } : c)),
      };
    if (!state.tabs.some((t) => t.key === key) && closed.some((c) => c.key === key)) {
      // The call's placeholder tab goes, as no later event of the call names it. As with a
      // row the turn takes away, the view goes back to Changes, not to another artifact.
      const gone = replaces ? draftKey(replaces) : null;
      const next = gone ? reduceTabs(state, { type: "close", key: gone }) : state;
      const selected = state.selected === gone ? CHANGES_TAB : next.selected;
      return { tabs: next.tabs, selected, closed: [...closed, { callId, key, draft: content }] };
    }
  } else if (inner.type === "open") {
    // The saved artifact is news, so the finished call still opens its tab once. The open
    // shows the newest other call whose tab the user closed, so the tab writes again for
    // that call and its next chunk does not select it. A tab that a call writes keeps it.
    const others = closed.filter((c) => c.callId !== inner.callId);
    const writers = others.filter((c) => c.key === inner.id);
    if (!state.tabs.some((t) => t.key === inner.id && t.writing && t.callId !== inner.callId))
      lifted = writers[writers.length - 1];
    const kept = others.filter((c) => c.key !== inner.id);
    if (kept.length !== closed.length) closed = kept;
  } else if (inner.type === "draft_end" && has(inner.callId)) {
    return { ...state, closed: without(inner.callId) };
  } else if (inner.type === "close") {
    const tab = state.tabs.find((t) => t.key === inner.key);
    if (tab?.writing && tab.callId)
      closed = [...closed, { callId: tab.callId, key: tab.key, draft: tab.draft }];
  }
  const next = reduceTabs(state, action);
  const tabs = lifted
    ? next.tabs.map((t) =>
        t.key === lifted.key
          ? { ...t, writing: true, callId: lifted.callId, draft: lifted.draft }
          : t,
      )
    : next.tabs;
  return next === state && closed === state.closed
    ? state
    : { tabs, selected: next.selected, closed };
}

/** Apply one change to the tabs and the selection; `paneReducer` keeps the closed calls. */
function reduceTabs(state: TabState, action: PaneAction): TabState {
  switch (action.type) {
    case "reset":
      return { tabs: [], selected: CHANGES_TAB };
    case "open": {
      const replaced = action.callId ? draftKey(action.callId) : null;
      const existing = state.tabs.find((t) => t.key === action.id);
      const drafted = replaced ? state.tabs.find((t) => t.key === replaced) : undefined;
      const base: PaneTab = existing ?? {
        key: action.id,
        slot: drafted?.slot ?? freeSlot(state.tabs, action.id),
        id: action.id,
        title: drafted?.title ?? "",
        kind: drafted?.kind ?? null,
        version: null,
        writing: false,
        callId: null,
        draft: null,
        failed: false,
        reload: 0,
        saved: 0,
      };
      // A card click while a call writes only selects the tab, so the draft stays on screen.
      if (existing?.writing && !action.callId) return { tabs: state.tabs, selected: action.id };
      // An older call's save reloads the artifact but keeps a newer call's draft on screen.
      if (existing?.writing && action.callId && existing.callId !== action.callId)
        return {
          tabs: state.tabs.map((t) =>
            t.key === action.id ? { ...t, reload: t.reload + 1, saved: t.reload + 1 } : t,
          ),
          selected: action.id,
        };
      const tab: PaneTab = {
        ...base,
        title: action.title || base.title,
        kind: action.kind ?? base.kind,
        version: action.version ?? null,
        writing: false,
        callId: null,
        draft: null,
        failed: false,
        reload: base.reload + 1,
        saved: action.callId ? base.reload + 1 : base.saved,
      };
      const tabs = state.tabs.filter((t) => t.key !== action.id);
      const at = replaced ? tabs.findIndex((t) => t.key === replaced) : -1;
      if (at >= 0) tabs[at] = tab;
      else {
        const old = state.tabs.findIndex((t) => t.key === action.id);
        tabs.splice(old >= 0 ? old : tabs.length, 0, tab);
      }
      return { tabs, selected: tab.key };
    }
    case "draft": {
      const { draft } = action;
      const key = draft.artifactId ?? draftKey(draft.callId);
      const from = draft.replaces ? draftKey(draft.replaces) : null;
      const placeholder = state.tabs.find(
        (t) => t.key === from && t.writing && t.callId === draft.replaces,
      );
      if (placeholder) {
        // The started call takes the placeholder's place and keeps the user's selection.
        const tabs = state.tabs.some((t) => t.key === key)
          ? state.tabs.filter((t) => t !== placeholder)
          : state.tabs.map((t) => (t === placeholder ? { ...t, key, id: draft.artifactId } : t));
        const selected = state.selected === from ? key : state.selected;
        const next = reduceTabs(
          { tabs, selected },
          { type: "draft", draft: { ...draft, replaces: undefined } },
        );
        return { ...next, selected };
      }
      const existing = state.tabs.find((t) => t.key === key);
      if (existing) {
        if (
          existing.writing &&
          existing.callId === draft.callId &&
          existing.draft === draft.content
        )
          return state;
        // Only the draft's start selects the tab, so later chunks do not take the user back.
        const starts = !existing.writing;
        return {
          tabs: state.tabs.map((t) =>
            t.key === key
              ? {
                  ...t,
                  title: t.title || draft.title,
                  kind: t.kind ?? draft.kind,
                  writing: true,
                  callId: draft.callId,
                  draft: draft.content,
                  failed: false,
                  version: null,
                }
              : t,
          ),
          selected: starts ? key : state.selected,
        };
      }
      const tab: PaneTab = {
        key,
        slot: freeSlot(state.tabs, key),
        id: draft.artifactId,
        title: draft.title,
        kind: draft.kind,
        version: null,
        writing: true,
        callId: draft.callId,
        draft: draft.content,
        failed: false,
        reload: 0,
        saved: 0,
      };
      return { tabs: [...state.tabs, tab], selected: key };
    }
    case "draft_end": {
      const key = action.artifactId ?? draftKey(action.callId);
      const tab = state.tabs.find((t) => t.key === key);
      if (!tab?.writing || tab.callId !== action.callId) return state;
      // A saved artifact goes back to its saved latest version.
      if (tab.id)
        return {
          ...state,
          tabs: state.tabs.map((t) =>
            t.key === key
              ? { ...t, writing: false, callId: null, draft: null, reload: t.reload + 1 }
              : t,
          ),
        };
      // A new artifact that failed keeps its tab with the failure; a dropped row takes its tab away.
      if (action.failed)
        return {
          ...state,
          tabs: state.tabs.map((t) =>
            t.key === key ? { ...t, writing: false, callId: null, draft: null, failed: true } : t,
          ),
        };
      // A row the turn took away gives the view back to Changes, not to another artifact.
      const next = reduceTabs(state, { type: "close", key });
      return state.selected === key ? { ...next, selected: CHANGES_TAB } : next;
    }
    case "record": {
      // A pane off screen keeps its tabs current, but its selection stays, so no tab comes to the front.
      const next = reduceTabs(state, action.action);
      const kept =
        FIXED_TABS.has(state.selected) || next.tabs.some((t) => t.key === state.selected);
      return { ...next, selected: kept ? state.selected : next.selected };
    }
    case "close": {
      const at = state.tabs.findIndex((t) => t.key === action.key);
      if (at < 0) return state;
      const tabs = state.tabs.filter((t) => t.key !== action.key);
      if (state.selected !== action.key) return { tabs, selected: state.selected };
      const next = tabs[Math.min(at, tabs.length - 1)];
      return { tabs, selected: next?.key ?? CHANGES_TAB };
    }
    case "select":
      if (!FIXED_TABS.has(action.key) && !state.tabs.some((t) => t.key === action.key))
        return state;
      return { ...state, selected: action.key };
    case "title":
      // An edit's draft has no title, so the tab takes the loaded artifact's title.
      if (
        !action.title ||
        !state.tabs.some((t) => t.key === action.key && t.title !== action.title)
      )
        return state;
      return {
        ...state,
        tabs: state.tabs.map((t) => (t.key === action.key ? { ...t, title: action.title } : t)),
      };
    case "version":
      return {
        ...state,
        tabs: state.tabs.map((t) => (t.key === action.key ? { ...t, version: action.version } : t)),
      };
  }
}

// A pane on screen sets this while `openArtifact` dispatches; with none, a chat card opens the artifact itself.
let shown = false;

/**
 * Open an artifact's tab in the pane and select it.
 *
 * Args:
 *   open: The artifact and the version to show.
 *
 * Returns:
 *   False when no pane is on screen to show it.
 */
export function openArtifact(open: ArtifactOpen): boolean {
  if (open.callId) writeStarts.delete(open.callId);
  shown = false;
  window.dispatchEvent(new CustomEvent<ArtifactOpen>(ARTIFACT_OPEN_EVENT, { detail: open }));
  return shown;
}

// When each running call began to write. It outlives the pane and the card, so a view that
// opens in the middle of a write still shows and learns the whole time.
const writeStarts = new Map<string, number>();

/** When a running artifact call began to write (`Date.now()`), or null for another call. */
export function artifactWriteStart(callId: string | null): number | null {
  return callId === null ? null : (writeStarts.get(callId) ?? null);
}

/** Show what a running artifact call writes, in the artifact's tab. */
export function publishArtifactDraft(draft: ArtifactDraft): void {
  if (!writeStarts.has(draft.callId)) {
    const before = draft.replaces ? writeStarts.get(draft.replaces) : undefined;
    writeStarts.set(draft.callId, before ?? Date.now());
    if (draft.replaces) writeStarts.delete(draft.replaces);
  }
  window.dispatchEvent(new CustomEvent<ArtifactDraft>(ARTIFACT_DRAFT_EVENT, { detail: draft }));
}

/** End a running artifact call's draft: a saved artifact reverts, a new one fails or closes. */
export function endArtifactDraft(end: ArtifactDraftEnd): void {
  // A started call whose card goes while it runs still writes. A placeholder id comes back each turn.
  if (end.failed || end.callId.startsWith("pending:")) writeStarts.delete(end.callId);
  window.dispatchEvent(
    new CustomEvent<ArtifactDraftEnd>(ARTIFACT_DRAFT_END_EVENT, { detail: end }),
  );
}

/**
 * Hold the pane's tabs and follow the chat's open and draft events.
 *
 * Args:
 *   onOpen: Called when an event opens or selects an artifact, so the host can show the pane.
 *   root: The pane's element. Under a `hidden` ancestor (a wizard step not on
 *     screen) the pane takes no card click, does not ask to be shown and
 *     does not change its selection.
 *
 * Returns:
 *   The tabs and selection, and the dispatch for the pane's own controls.
 */
export function useArtifactPane(
  onOpen?: () => void,
  root?: React.RefObject<HTMLElement | null>,
): [PaneState, React.Dispatch<PaneAction>] {
  const [state, apply] = React.useReducer(paneReducer, EMPTY_PANE);
  // The listeners must know what an action did before React renders it, so a copy of the
  // state goes through the same pure reducer.
  const latest = React.useRef(EMPTY_PANE);
  const dispatch = React.useCallback((action: PaneAction) => {
    latest.current = paneReducer(latest.current, action);
    apply(action);
  }, []);
  const onOpenRef = React.useRef(onOpen);
  React.useEffect(() => {
    onOpenRef.current = onOpen;
  }, [onOpen]);
  React.useEffect(() => {
    // UnifiedWizard keeps a visited step mounted under `hidden`.
    const onScreen = () => !root?.current?.closest("[hidden]");
    const open = (e: Event) => {
      const detail = (e as CustomEvent<ArtifactOpen>).detail;
      if (!onScreen()) {
        // A finished call still settles its tab; a card click goes to the card's own dialog.
        if (detail.callId) dispatch({ type: "record", action: { type: "open", ...detail } });
        return;
      }
      shown = true;
      dispatch({ type: "open", ...detail });
      onOpenRef.current?.();
    };
    const started = new Set<string>();
    const draft = (e: Event) => {
      const detail = (e as CustomEvent<ArtifactDraft>).detail;
      const visible = onScreen();
      dispatch(
        visible
          ? { type: "draft", draft: detail }
          : { type: "record", action: { type: "draft", draft: detail } },
      );
      if (detail.replaces && started.delete(detail.replaces)) started.add(detail.callId);
      // Only a draft's start shows the pane, so a user who hides it keeps it hidden.
      // A start off screen counts too, so the step's return does not show the pane.
      if (started.has(detail.callId)) return;
      started.add(detail.callId);
      // A draft the pane keeps closed shows nothing, so it does not show the pane.
      const hidden = latest.current.closed.some((c) => c.callId === detail.callId);
      if (visible && !hidden) onOpenRef.current?.();
    };
    const end = (e: Event) => {
      const detail = (e as CustomEvent<ArtifactDraftEnd>).detail;
      // Placeholder ids (`pending:0`) start again each turn, so the next draft shows the pane again.
      started.delete(detail.callId);
      dispatch({ type: "draft_end", ...detail });
    };
    window.addEventListener(ARTIFACT_OPEN_EVENT, open);
    window.addEventListener(ARTIFACT_DRAFT_EVENT, draft);
    window.addEventListener(ARTIFACT_DRAFT_END_EVENT, end);
    return () => {
      window.removeEventListener(ARTIFACT_OPEN_EVENT, open);
      window.removeEventListener(ARTIFACT_DRAFT_EVENT, draft);
      window.removeEventListener(ARTIFACT_DRAFT_END_EVENT, end);
    };
  }, [root, dispatch]);
  return [state, dispatch];
}

/** Tell every library list that the library or the received shares changed. */
export function announceLibraryChange(): void {
  window.dispatchEvent(new Event(LIBRARY_CHANGED_EVENT));
}

export interface UiLibrary {
  entries: readonly LibraryEntry[];
  shares: readonly ReceivedShare[];
  /** The artifacts of every chat in the workspace. */
  artifacts: readonly ArtifactSummary[];
  /** Every list read succeeded at least once, so empty lists mean an empty library. */
  loaded: boolean;
  /** The last read of a list failed, and no later read of that list succeeded. */
  error: boolean;
  /** Read the lists again. */
  reload: () => void;
}

/**
 * Hold the user's UI library, received shares (SKY-1057) and workspace artifacts.
 *
 * Args:
 *   enabled: False reads nothing, so the lists stay empty.
 *
 * Returns:
 *   The entries, the pending shares, the artifacts, the load state and a reload. A failed read
 *   keeps the last lists.
 */
export function useUiLibrary(enabled = true): UiLibrary {
  // Each list keeps the renames that its rows already hold.
  const [entryRead, setEntryRead] = React.useState({
    rows: [] as LibraryEntry[],
    edits: NO_EDITS_IN_ROWS,
  });
  const [shares, setShares] = React.useState<readonly ReceivedShare[]>([]);
  const [artifactRead, setArtifactRead] = React.useState({
    rows: [] as ArtifactSummary[],
    edits: NO_EDITS_IN_ROWS,
  });
  const edits = artifactEdits.useEdits();
  const entries = React.useMemo(
    () => artifactEdits.show(entryRead.rows, entryRead.edits, (entry) => entry.id),
    [entryRead, edits],
  );
  const artifacts = React.useMemo(
    () => artifactEdits.show(artifactRead.rows, artifactRead.edits, (artifact) => artifact.id),
    [artifactRead, edits],
  );
  const [tick, setTick] = React.useState(0);
  const [artifactTick, setArtifactTick] = React.useState(0);
  const [done, setDone] = React.useState({ entries: false, shares: false, artifacts: false });
  // Each list keeps its own error, so a later good read of one list clears only that list's error.
  const [failedLists, setFailedLists] = React.useState({
    entries: false,
    shares: false,
    artifacts: false,
  });
  const reload = React.useCallback(() => {
    setFailedLists({ entries: false, shares: false, artifacts: false });
    setTick((n) => n + 1);
  }, []);
  const reloadArtifacts = React.useCallback(() => setArtifactTick((n) => n + 1), []);
  const failed = React.useCallback(
    (list: "entries" | "shares" | "artifacts", value: boolean) =>
      setFailedLists((f) => (f[list] === value ? f : { ...f, [list]: value })),
    [],
  );
  React.useEffect(() => {
    if (!enabled) return;
    let live = true;
    const saved = artifactEdits.savedNow();
    void listLibrary().then(
      (list) => {
        if (!live) return;
        setEntryRead({ rows: list, edits: saved });
        setDone((d) => (d.entries ? d : { ...d, entries: true }));
        failed("entries", false);
      },
      () => live && failed("entries", true),
    );
    void listReceivedShares().then(
      (list) => {
        if (!live) return;
        setShares(list);
        setDone((d) => (d.shares ? d : { ...d, shares: true }));
        failed("shares", false);
      },
      () => live && failed("shares", true),
    );
    return () => {
      live = false;
    };
  }, [enabled, tick, failed]);
  React.useEffect(() => {
    if (!enabled) return;
    let live = true;
    const saved = artifactEdits.savedNow();
    void listWorkspaceArtifacts().then(
      (list) => {
        if (!live) return;
        setArtifactRead({ rows: list, edits: saved });
        setDone((d) => (d.artifacts ? d : { ...d, artifacts: true }));
        failed("artifacts", false);
      },
      () => live && failed("artifacts", true),
    );
    return () => {
      live = false;
    };
  }, [enabled, tick, artifactTick, failed]);
  React.useEffect(() => {
    if (!enabled) return;
    // A share from another account arrives with no event here, so a return to the tab reads again.
    // A finished agent write opens its artifact, so an open reads the workspace list again (new
    // artifact, new change time); it does not read the library or the shares.
    window.addEventListener(LIBRARY_CHANGED_EVENT, reload);
    window.addEventListener(ARTIFACT_OPEN_EVENT, reloadArtifacts);
    window.addEventListener(CONVERSATIONS_CHANGED_EVENT, reloadArtifacts);
    window.addEventListener("focus", reload);
    return () => {
      window.removeEventListener(LIBRARY_CHANGED_EVENT, reload);
      window.removeEventListener(ARTIFACT_OPEN_EVENT, reloadArtifacts);
      window.removeEventListener(CONVERSATIONS_CHANGED_EVENT, reloadArtifacts);
      window.removeEventListener("focus", reload);
    };
  }, [enabled, reload, reloadArtifacts]);
  const loaded = done.entries && done.shares && done.artifacts;
  const error = failedLists.entries || failedLists.shares || failedLists.artifacts;
  return { entries, shares, artifacts, loaded, error, reload };
}
