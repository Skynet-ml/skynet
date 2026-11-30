"use client";

import * as React from "react";

import type { ArtifactKind } from "../lib/types";

/**
 * The pane's tabs: Changes, then one tab for each open artifact. The chat's
 * artifact cards talk to the pane through two window events, so the chat and
 * the pane do not share a React tree.
 */

export const ARTIFACT_OPEN_EVENT = "skynet:artifact-open";
export const ARTIFACT_DRAFT_EVENT = "skynet:artifact-draft";

/** The selection key of the Changes tab. */
export const CHANGES_TAB = "changes";

/** What the agent writes while its artifact call still runs. */
export interface ArtifactDraft {
  /** The tool call's id. */
  callId: string;
  /** The artifact the call changes; null for a new one. */
  artifactId: string | null;
  title: string;
  kind: ArtifactKind | null;
  content: string;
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
  id: string | null;
  title: string;
  kind: ArtifactKind | null;
  /** The version shown; null shows the latest. */
  version: number | null;
  /** The text the agent writes now; null when no call runs. */
  draft: string | null;
  /** Bumps when the artifact changed, so the pane reads it again. */
  reload: number;
}

export interface PaneState {
  tabs: readonly PaneTab[];
  /** `CHANGES_TAB` or a tab's key. */
  selected: string;
}

export type PaneAction =
  | ({ type: "open" } & ArtifactOpen)
  | { type: "draft"; draft: ArtifactDraft }
  | { type: "close"; key: string }
  | { type: "select"; key: string }
  | { type: "version"; key: string; version: number | null };

export const EMPTY_PANE: PaneState = { tabs: [], selected: CHANGES_TAB };

const draftKey = (callId: string) => `draft:${callId}`;

/**
 * Apply one change to the pane's tabs.
 *
 * Args:
 *   state: The tabs and the selection.
 *   action: The change.
 *
 * Returns:
 *   The new state. Closing a tab never deletes its artifact.
 */
export function paneReducer(state: PaneState, action: PaneAction): PaneState {
  switch (action.type) {
    case "open": {
      const replaced = action.callId ? draftKey(action.callId) : null;
      const existing = state.tabs.find((t) => t.key === action.id);
      const drafted = replaced ? state.tabs.find((t) => t.key === replaced) : undefined;
      const base: PaneTab = existing ?? {
        key: action.id,
        id: action.id,
        title: drafted?.title ?? "",
        kind: drafted?.kind ?? null,
        version: null,
        draft: null,
        reload: 0,
      };
      const tab: PaneTab = {
        ...base,
        title: action.title || base.title,
        kind: action.kind ?? base.kind,
        version: action.version ?? null,
        draft: null,
        reload: base.reload + 1,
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
      const existing = state.tabs.find((t) => t.key === key);
      if (existing) {
        if (existing.draft === draft.content) return state;
        // Only the draft's start selects the tab, so later chunks do not take the user back.
        const starts = existing.draft === null;
        return {
          tabs: state.tabs.map((t) =>
            t.key === key ? { ...t, draft: draft.content, version: null } : t,
          ),
          selected: starts ? key : state.selected,
        };
      }
      const tab: PaneTab = {
        key,
        id: draft.artifactId,
        title: draft.title,
        kind: draft.kind,
        version: null,
        draft: draft.content,
        reload: 0,
      };
      return { tabs: [...state.tabs, tab], selected: key };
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
      if (action.key !== CHANGES_TAB && !state.tabs.some((t) => t.key === action.key)) return state;
      return { ...state, selected: action.key };
    case "version":
      return {
        ...state,
        tabs: state.tabs.map((t) => (t.key === action.key ? { ...t, version: action.version } : t)),
      };
  }
}

/** Open an artifact's tab in the pane and select it. */
export function openArtifact(open: ArtifactOpen): void {
  window.dispatchEvent(new CustomEvent<ArtifactOpen>(ARTIFACT_OPEN_EVENT, { detail: open }));
}

/** Show what a running artifact call writes, in the artifact's tab. */
export function publishArtifactDraft(draft: ArtifactDraft): void {
  window.dispatchEvent(new CustomEvent<ArtifactDraft>(ARTIFACT_DRAFT_EVENT, { detail: draft }));
}

/**
 * Hold the pane's tabs and follow the chat's open and draft events.
 *
 * Args:
 *   onOpen: Called when an event opens or selects an artifact, so the host can show the pane.
 *
 * Returns:
 *   The tabs and selection, and the dispatch for the pane's own controls.
 */
export function useArtifactPane(
  onOpen?: () => void,
): [PaneState, React.Dispatch<PaneAction>] {
  const [state, dispatch] = React.useReducer(paneReducer, EMPTY_PANE);
  const onOpenRef = React.useRef(onOpen);
  React.useEffect(() => {
    onOpenRef.current = onOpen;
  }, [onOpen]);
  React.useEffect(() => {
    const open = (e: Event) => {
      dispatch({ type: "open", ...(e as CustomEvent<ArtifactOpen>).detail });
      onOpenRef.current?.();
    };
    const started = new Set<string>();
    const draft = (e: Event) => {
      const detail = (e as CustomEvent<ArtifactDraft>).detail;
      dispatch({ type: "draft", draft: detail });
      // Only a draft's start shows the pane, so a user who hides it keeps it hidden.
      if (started.has(detail.callId)) return;
      started.add(detail.callId);
      onOpenRef.current?.();
    };
    window.addEventListener(ARTIFACT_OPEN_EVENT, open);
    window.addEventListener(ARTIFACT_DRAFT_EVENT, draft);
    return () => {
      window.removeEventListener(ARTIFACT_OPEN_EVENT, open);
      window.removeEventListener(ARTIFACT_DRAFT_EVENT, draft);
    };
  }, []);
  return [state, dispatch];
}
