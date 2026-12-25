"use client";

import * as React from "react";

import { storedOptimizerChoice, type DataMode } from "@/shared/types/unified-run";
import type { FileTarget } from "@/shared/ui/agent/file-actions";
import { carryLineCommentId, lineCommentId, type LineComment } from "@/shared/ui/agent/line-comments";

import type { ScreenNav, ScreenNavigator } from "../lib/screen-agent";
import { nextReturnScreen, reachedReturnScreen, runPendingScreenNavs } from "../lib/screen-agent";
import type { FileEdit } from "../lib/turn-edits";
import { appendPulse, type AgentPulse } from "../lib/agent-pulse";
import { mergedPatch, rolesFields } from "../lib/wizard-write";
import type { ScreenNote, WizardState } from "../lib/types";

type WizardKey = keyof WizardState;
type WriteSource = "user" | "agent";

const NO_KEYS: readonly string[] = [];
const NO_LINE_COMMENTS: readonly LineComment[] = [];

interface WizardStateContextValue {
  state: WizardState;
  overriddenFields: string[];
  /** Bumped whenever the agent writes a field so consumers can pulse. */
  agentPulseTick: number;
  /**
   * Keys touched by the most recent agent write. Persists until the next agent
   * write replaces it; consumers gate on ``agentPulseTick`` (not on a clearing
   * tick) to detect new pulses.
   */
  agentPulseKeys: readonly string[];
  /**
   * The recent agent writes, oldest first, each with the tick it bumped.
   * Several writes can land in one render (one turn's tool results), so a
   * consumer joins every entry after the last tick it applied.
   */
  agentPulseLog: readonly AgentPulse[];
  setField: (key: WizardKey, value: WizardState[WizardKey], source?: WriteSource) => void;
  applyAgentPatch: (patch: Partial<WizardState>) => void;
  clearField: (key: WizardKey) => void;
  /**
   * Wipe all shared wizard state back to empty. Called after a submit so the
   * next optimization (and the agent's readiness gate) starts clean instead of
   * inheriting the just-submitted run's dataset, code, and readiness flags.
   */
  reset: () => void;
  /**
   * The wizard screen on view, which bounds what the agent may edit in a
   * turn. Null when the wizard is not mounted, which leaves the agent
   * unscoped.
   */
  wizardScreen: string | null;
  /** The screen on view comes from a chat's Setup tab, not from the /submit page. */
  wizardInPane: boolean;
  /**
   * A wizard frame shows `wizardScreen`. False while a chat's Setup tab is
   * closed: its screen still scopes the agent, but the user cannot see it.
   */
  wizardFramed: boolean;
  setWizardScreen: (screen: string | null, pane?: boolean, framed?: boolean) => void;
  /** What the Continue button refuses on the screen on view; null when it is open. */
  screenIssue: string | null;
  setScreenIssue: (issue: string | null) => void;
  /** The wizard holds the agent's own Continue until pricing loads. */
  moveHeld: boolean;
  setMoveHeld: (held: boolean) => void;
  /** The screen the wizard's Continue shows next; null on the last screen or off the wizard. */
  nextScreen: string | null;
  setNextScreen: (screen: string | null) => void;
  /** The wizard frame registers its own Continue / Back handlers here. */
  setScreenNavigator: (navigator: ScreenNavigator | null) => void;
  /**
   * The screen a reload reopened, until the user leaves it. Its agent does
   * not open the chat by itself: the screen was filled before the reload.
   */
  reopenedScreen: string | null;
  setReopenedScreen: (screen: string | null) => void;
  /**
   * The wizard on view came back from the tab's saved session. Fixed at the
   * wizard's mount, so unlike ``reopenedScreen`` it still reads true after
   * the wizard moves off the reopened screen — the agent panel loads lazily
   * and may only look once that move already happened.
   */
  restoredSetup: boolean;
  setRestoredSetup: (restored: boolean) => void;
  /** Move the wizard as a screen agent asked, through the frame's handlers. */
  navigateScreen: (nav: ScreenNav) => void;
  /**
   * The screen the agent's go-back left, until the wizard reaches it again.
   * The agent's next Continue jumps there, so the user does not walk every
   * finished screen between.
   */
  returnScreen: string | null;
  /** The wizard's agent is running or waiting on a turn. */
  agentBusy: boolean;
  setAgentBusy: (busy: boolean) => void;
  /** Fields a running agent write is changing; the form locks them until it lands. */
  agentWritingFields: readonly string[];
  setAgentWritingFields: (fields: readonly string[]) => void;
  /** The newest message the wizard sends the agent by itself, such as a failed setup check. */
  autoFeedback: AutoFeedback | null;
  /** Queue a message for the agent; returns its id. */
  sendAutoFeedback: (text: string) => number;
  /** The id of the newest automatic message whose turn the agent finished. */
  finishedAutoFeedback: number;
  setFinishedAutoFeedback: (id: number) => void;
  /** What each wizard write's fields held on the form when it landed, by tool call id. */
  writeBefore: Readonly<Record<string, Record<string, unknown>>>;
  noteWriteBefore: (callId: string, before: Record<string, unknown>) => void;
  /** Bring back the before-states a reopened chat kept, so its edits show again. */
  restoreWriteBefore: (ledger: Readonly<Record<string, Record<string, unknown>>>) => void;
  /**
   * Opens the Changes pane, at one file when given; `paths` marks one turn's
   * files there. Null while no pane is mounted.
   */
  viewChanges: ViewChanges | null;
  setViewChanges: (open: ViewChanges | null) => void;
  /** Opens the project files that chat messages name; null while no file pane is mounted. */
  fileLinks: FileLinkHost | null;
  setFileLinks: (host: FileLinkHost | null) => void;
  /** The chat header's Changes button: whether the pane is open, and its toggle. Null with no pane beside the chat. */
  changesToggle: ChangesToggle | null;
  setChangesToggle: (toggle: ChangesToggle | null) => void;
  /** The repository's text of the setup draft's files, by path; null while no Changes pane is mounted. */
  repoBase: ReadonlyMap<string, string> | null;
  setRepoBase: (base: ReadonlyMap<string, string> | null) => void;
  /** The repository's file paths, for the composer's @file mentions; null while no Changes pane is mounted. */
  repoPaths: readonly string[] | null;
  setRepoPaths: (paths: readonly string[] | null) => void;
  /** Set while the chat floats over the full-view Changes pane; null while it is docked. */
  chatFloat: ChatFloat | null;
  setChatFloat: (float: ChatFloat | null) => void;
  /** The draft's files as the Changes pane holds them; null while no pane is mounted. */
  draftFiles: DraftFiles | null;
  setDraftFiles: (files: DraftFiles | null) => void;
  /** The chat setup's title, step progress and budget, for the chat's setup card; null with no chat setup. */
  setupSummary: SetupSummary | null;
  setSetupSummary: (summary: SetupSummary | null) => void;
  /** Bumped when the agent's start writes the chat's draft; the wizard reads the draft again. */
  setupStartTick: number;
  noteSetupStart: () => void;
  /** Comments on diff lines that wait for the next message of the chat on screen. */
  lineComments: readonly LineComment[];
  addLineComment: (comment: LineComment) => void;
  removeLineComment: (comment: LineComment) => void;
  /** Change a comment's text in place, so it keeps its place and its id. */
  updateLineComment: (comment: LineComment, text: string) => void;
  /** Put each comment where `place` says; it returns the same object for no change. */
  placeLineComments: (place: (comment: LineComment) => LineComment) => void;
  /** The Changes pane finds each comment's line in its file now; null while no pane is mounted. */
  setCommentLine: (find: CommentLine | null, readAgain?: () => void) => void;
  /** Read the files again whose read failed, so their comments can find their lines. */
  readCommentFiles: () => void;
  /** Drop the comments of one composer draft; of the draft on screen when no id is given. */
  clearLineComments: (draftId?: string) => void;
  /** One composer draft has comments, on screen or not. */
  hasLineComments: (draftId: string) => boolean;
  /** The chat panel names the composer draft on screen, whose comments show. */
  setLineCommentsDraft: (draftId: string) => void;
}

/** The line of a comment in its file now; null when no line matches or the file is not loaded. */
export type CommentLine = (comment: LineComment) => number | null;

/** A chat setup as its card in the chat shows it (SKY-1164). */
export interface SetupSummary {
  /** The setup's name; empty until the user or the agent names it. */
  title: string;
  /** The steps the Setup tab stepper shows as done: each step before the one on view that has no issue. */
  done: number;
  /** The steps the Setup tab stepper shows. */
  total: number;
  /** The run's spending limit; null when the setup has no limit or the limit is unknown. */
  budgetCents: number | null;
  /** The user chose no limit. */
  budgetUncapped: boolean;
}

/** Read the draft's files, or write a turn's edits back to one side, as Undo and Reapply do. */
export interface DraftFiles {
  /** A file's text now. */
  text: (path: string) => string;
  /** Write each edit's text before or after its turn; false while the agent is on a turn. */
  write: (edits: readonly FileEdit[], side: "before" | "after") => boolean;
}

/** The page that shows the project's files, for the file links in a chat. */
export interface FileLinkHost {
  /** The project folder on this computer, or null for a hosted repository or a draft alone. */
  folder: string | null;
  /** The project is known to hold this path. */
  has: (path: string) => boolean;
  /** This page can answer for the path, if only with a notice that it is not there. */
  canOpen: (path: string) => boolean;
  /** Open the file where Settings > Chat says; `reveal` shows a local file in Finder instead. */
  open: (path: string, line: number | null, reveal?: boolean) => void;
  target: (path: string) => FileTarget;
}

/**
 * Open the Changes pane at `path`, marking `paths` (one turn's files) when given.
 * `comment`, a line comment's id, scrolls the diff to that comment.
 */
export type ViewChanges = (path?: string, paths?: readonly string[], comment?: string) => void;

/** The Changes pane's open state and its toggle, for the chat header's button. */
export interface ChangesToggle {
  open: boolean;
  toggle: () => void;
}

/** The full view's floating chat: whether its thread shows, and its bar's actions. */
export interface ChatFloat {
  expanded: boolean;
  onExpand: (expanded: boolean) => void;
  onDock: () => void;
}

/** A message the wizard sends its agent without the user typing it. */
export interface AutoFeedback {
  /** Grows with each message, so the same text sent twice still counts twice. */
  id: number;
  text: string;
}

const Ctx = React.createContext<WizardStateContextValue | null>(null);

/**
 * Shared wizard state between the submit wizard and the generalist
 * agent. Every field write records the source; user writes after the
 * agent wrote are marked as overridden so the UI can surface a dot.
 */
export function WizardStateProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = React.useState<WizardState>({});
  const [overridden, setOverridden] = React.useState<Set<string>>(() => new Set());
  const [pulseLog, setPulseLog] = React.useState<readonly AgentPulse[]>([]);
  const pulseTick = pulseLog.at(-1)?.tick ?? 0;
  const pulseKeys = pulseLog.at(-1)?.keys ?? NO_KEYS;
  // The tick the next render shows, known at once: a move that comes with
  // the write it follows reads it before that render.
  const pulseTickRef = React.useRef(0);
  const pushPulse = React.useCallback((keys: readonly string[]) => {
    pulseTickRef.current += 1;
    setPulseLog((prev) => {
      return appendPulse(prev, keys);
    });
  }, []);
  const agentWrittenRef = React.useRef<Set<string>>(new Set());
  // One state for the screen and its frame: a reader never sees a new screen
  // with the old frame's flag (SKY-1160).
  const [shownWizard, setShownWizard] = React.useState<{
    screen: string | null;
    pane: boolean;
    framed: boolean;
  }>({
    screen: null,
    pane: false,
    framed: true,
  });
  const wizardScreen = shownWizard.screen;
  const wizardInPane = shownWizard.pane;
  const wizardFramed = shownWizard.framed;
  const setWizardScreen = React.useCallback(
    (screen: string | null, pane = false, framed = true) => {
      setShownWizard((prev) =>
        prev.screen === screen && prev.pane === pane && prev.framed === framed
          ? prev
          : { screen, pane, framed },
      );
    },
    [],
  );
  const [screenIssue, setScreenIssue] = React.useState<string | null>(null);
  const [moveHeld, setMoveHeld] = React.useState(false);
  const [nextScreen, setNextScreen] = React.useState<string | null>(null);
  const [reopenedScreen, setReopenedScreen] = React.useState<string | null>(null);
  const [restoredSetup, setRestoredSetup] = React.useState(false);
  const [agentBusy, setAgentBusy] = React.useState(false);
  const [agentWritingFields, setAgentWritingFieldsState] = React.useState<readonly string[]>([]);
  const setAgentWritingFields = React.useCallback((fields: readonly string[]) => {
    setAgentWritingFieldsState((prev) =>
      prev.length === fields.length && prev.every((f, i) => f === fields[i]) ? prev : fields,
    );
  }, []);
  const [autoFeedback, setAutoFeedback] = React.useState<AutoFeedback | null>(null);
  const feedbackIdRef = React.useRef(0);
  const sendAutoFeedback = React.useCallback((text: string) => {
    feedbackIdRef.current += 1;
    const id = feedbackIdRef.current;
    setAutoFeedback({ id, text });
    return id;
  }, []);
  const [finishedAutoFeedback, setFinishedAutoFeedback] = React.useState(0);
  const [writeBefore, setWriteBefore] = React.useState<Record<string, Record<string, unknown>>>({});
  const noteWriteBefore = React.useCallback((callId: string, before: Record<string, unknown>) => {
    setWriteBefore((prev) => ({ ...prev, [callId]: before }));
  }, []);
  const restoreWriteBefore = React.useCallback(
    (ledger: Readonly<Record<string, Record<string, unknown>>>) => {
      setWriteBefore((prev) => ({ ...ledger, ...prev }));
    },
    [],
  );
  const [viewChanges, setViewChangesState] = React.useState<ViewChanges | null>(null);
  // A function in state must go through the updater form, or React calls it.
  const setViewChanges = React.useCallback((open: ViewChanges | null) => {
    setViewChangesState(() => open);
  }, []);
  const [fileLinks, setFileLinks] = React.useState<FileLinkHost | null>(null);
  const [changesToggle, setChangesToggle] = React.useState<ChangesToggle | null>(null);
  const [repoBase, setRepoBase] = React.useState<ReadonlyMap<string, string> | null>(null);
  const [repoPaths, setRepoPaths] = React.useState<readonly string[] | null>(null);
  const [chatFloat, setChatFloat] = React.useState<ChatFloat | null>(null);
  const [draftFiles, setDraftFiles] = React.useState<DraftFiles | null>(null);
  const [setupSummary, setSetupSummaryState] = React.useState<SetupSummary | null>(null);
  // The wizard publishes on each render, so an equal summary keeps the old object and renders nothing.
  const setSetupSummary = React.useCallback((next: SetupSummary | null) => {
    setSetupSummaryState((prev) =>
      prev && next && (Object.keys(next) as Array<keyof SetupSummary>).every((k) => prev[k] === next[k])
        ? prev
        : next,
    );
  }, []);
  const [setupStartTick, setSetupStartTick] = React.useState(0);
  const noteSetupStart = React.useCallback(() => setSetupStartTick((t) => t + 1), []);
  // Each chat's composer draft has its own comments, by draft id.
  const [commentsByDraft, setCommentsByDraft] = React.useState<
    Readonly<Record<string, readonly LineComment[]>>
  >({});
  const [commentsDraft, setLineCommentsDraft] = React.useState("");
  const queuedComments = commentsByDraft[commentsDraft] ?? NO_LINE_COMMENTS;
  const [commentLine, setCommentLineState] = React.useState<CommentLine | null>(null);
  const readAgainRef = React.useRef<(() => void) | undefined>(undefined);
  const setCommentLine = React.useCallback(
    (find: CommentLine | null, readAgain?: () => void) => {
      readAgainRef.current = readAgain;
      setCommentLineState(() => find);
    },
    [],
  );
  const readCommentFiles = React.useCallback(() => readAgainRef.current?.(), []);
  // Always worked out from the text the user commented on, never stored: a file
  // can change while its chat is off screen, where nothing moves the line.
  const lineComments = React.useMemo(
    () =>
      queuedComments.length === 0
        ? NO_LINE_COMMENTS
        : queuedComments.map((c) => {
            if (c.on === undefined) return c;
            const line = commentLine?.(c) ?? null;
            if (line === c.line) return c;
            return carryLineCommentId(c, line === null ? { ...c, lost: true } : { ...c, line });
          }),
    [queuedComments, commentLine],
  );
  const setLineComments = React.useCallback(
    (change: (prev: readonly LineComment[]) => readonly LineComment[]) =>
      setCommentsByDraft((all) => {
        const prev = all[commentsDraft] ?? NO_LINE_COMMENTS;
        const next = change(prev);
        return next === prev ? all : { ...all, [commentsDraft]: next };
      }),
    [commentsDraft],
  );
  const addLineComment = React.useCallback(
    (comment: LineComment) => setLineComments((prev) => [...prev, comment]),
    [setLineComments],
  );
  const removeLineComment = React.useCallback(
    (comment: LineComment) =>
      setLineComments((prev) => prev.filter((c) => lineCommentId(c) !== lineCommentId(comment))),
    [setLineComments],
  );
  const updateLineComment = React.useCallback(
    (comment: LineComment, text: string) =>
      setLineComments((prev) =>
        prev.map((c) =>
          lineCommentId(c) === lineCommentId(comment) ? carryLineCommentId(c, { ...c, text }) : c,
        ),
      ),
    [setLineComments],
  );
  const placeLineComments = React.useCallback(
    (place: (comment: LineComment) => LineComment) =>
      setLineComments((prev) => {
        const next = prev.map((c) => {
          const placed = place(c);
          return placed === c ? c : carryLineCommentId(c, placed);
        });
        return next.some((c, n) => c !== prev[n]) ? next : prev;
      }),
    [setLineComments],
  );
  const clearLineComments = React.useCallback(
    (draftId = commentsDraft) => setCommentsByDraft(({ [draftId]: _gone, ...rest }) => rest),
    [commentsDraft],
  );
  const hasLineComments = React.useCallback(
    (draftId: string) => Boolean(commentsByDraft[draftId]?.length),
    [commentsByDraft],
  );
  // A ref, not state: the frame re-registers on every render that changes its
  // handlers, and the agent reads it only when a move arrives.
  const navigatorRef = React.useRef<ScreenNavigator | null>(null);
  const [returnScreen, setReturnScreen] = React.useState<string | null>(null);
  // A move from the same tool result as a write waits until the form holds
  // that write: the Continue handlers read the form, and a Continue on the
  // older form holds on a field the agent already filled. Moves that wait
  // together run in order, one for each registration of the navigator. A held
  // Continue opens no screen and so brings no registration: the provider's
  // own render, in the same batch as the move's updates, runs the next move
  // after that commit, as the moves ran before the wait.
  const pendingNavsRef = React.useRef<readonly ScreenNav[]>([]);
  const [navRun, setNavRun] = React.useState(0);
  const navRunRef = React.useRef(0);
  const runPendingNavs = React.useCallback((navigator: ScreenNavigator | null) => {
    const pending = pendingNavsRef.current;
    if (pending.length === 0) return;
    // Clear before the run: a Continue can register the next screen's navigator
    // synchronously, and that call must not run the same moves again.
    pendingNavsRef.current = [];
    const rest = runPendingScreenNavs(pending, navigator, pulseTickRef.current);
    pendingNavsRef.current = rest;
    if (rest.length === pending.length || rest.length === 0) return;
    navRunRef.current += 1;
    setNavRun(navRunRef.current);
  }, []);
  React.useEffect(() => {
    // A registration in the same commit already ran the next move.
    if (navRun === navRunRef.current) runPendingNavs(navigatorRef.current);
  }, [navRun, runPendingNavs]);
  const setScreenNavigator = React.useCallback((navigator: ScreenNavigator | null) => {
    navigatorRef.current = navigator;
    if (navigator === null) pendingNavsRef.current = [];
    else runPendingNavs(navigator);
    // Null means the wizard unmounted. The provider outlives it, so the next
    // setup must not inherit this one's return screen. The screen alone cannot
    // say so: on an account switch the new frame's screen lands in the same
    // render as the old frame's null.
    if (navigator === null) setReturnScreen(null);
  }, []);
  // Clear it when the wizard moves to it or past it, not while the wizard
  // still shows the screen the go-back left: that screen is the return screen.
  const [seenScreen, setSeenScreen] = React.useState<string | null>(wizardScreen);
  if (seenScreen !== wizardScreen) {
    setSeenScreen(wizardScreen);
    if (returnScreen !== null && reachedReturnScreen(returnScreen, wizardScreen)) {
      setReturnScreen(null);
    }
  }
  const navigateScreen = React.useCallback((nav: ScreenNav) => {
    // The navigator, not wizardScreen: the frame registers it in the same
    // commit as the screen change, so a move that arrives right after a
    // Continue still sees the screen the user is on.
    const shown = navigatorRef.current?.screen ?? null;
    setReturnScreen((prev) => nextReturnScreen(prev, nav, shown));
    // With no wizard on view the move has no screen to act on; a wizard that
    // mounts later must not run it.
    if (!navigatorRef.current) return;
    pendingNavsRef.current = [...pendingNavsRef.current, nav];
    runPendingNavs(navigatorRef.current);
  }, [runPendingNavs]);
  const setField = React.useCallback<WizardStateContextValue["setField"]>(
    (key, value, source = "user") => {
      setState((prev) => {
        if (prev[key] === value) return prev;
        return { ...prev, [key]: value } as WizardState;
      });
      if (source === "user") {
        if (agentWrittenRef.current.has(key)) {
          setOverridden((prev) => {
            if (prev.has(key)) return prev;
            const next = new Set(prev);
            next.add(key);
            return next;
          });
        }
      } else {
        agentWrittenRef.current.add(key);
        setOverridden((prev) => {
          if (!prev.has(key)) return prev;
          const next = new Set(prev);
          next.delete(key);
          return next;
        });
        pushPulse([key]);
      }
    },
    [pushPulse],
  );

  const applyAgentPatch = React.useCallback((patch: Partial<WizardState>) => {
    const keys = Object.keys(patch) as WizardKey[];
    if (keys.length === 0) return;
    setState((prev) => {
      let changed = false;
      const next = { ...prev };
      const merged = mergedPatch(prev, patch);
      for (const k of keys) {
        const v = merged[k];
        if (v !== undefined && prev[k] !== v) {
          (next as Record<string, unknown>)[k] = v;
          changed = true;
        }
      }
      return changed ? withoutStaleBranch(prev, next, patch) : prev;
    });
    for (const k of keys) agentWrittenRef.current.add(k);
    setOverridden((prev) => {
      let changed = false;
      const next = new Set(prev);
      for (const k of keys) {
        if (next.has(k)) {
          next.delete(k);
          changed = true;
        }
      }
      return changed ? next : prev;
    });
    pushPulse(keys);
  }, [pushPulse]);

  const clearField = React.useCallback<WizardStateContextValue["clearField"]>((key) => {
    setState((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete (next as Record<string, unknown>)[key];
      return next;
    });
    setOverridden((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
  }, []);

  const reset = React.useCallback(() => {
    agentWrittenRef.current = new Set();
    setState({});
    setOverridden(new Set());
    // Clear the pulse keys (but don't bump the tick) so a wizard mounting
    // afterwards early-returns from its incoming-sync effect instead of
    // replaying the last agent write onto an otherwise-empty form.
    setPulseLog((prev) => {
      const tick = prev.at(-1)?.tick ?? 0;
      return tick === 0 ? prev : [{ tick, keys: NO_KEYS }];
    });
    setAutoFeedback(null);
    setWriteBefore({});
    clearLineComments();
    setReturnScreen(null);
    pendingNavsRef.current = [];
  }, [clearLineComments]);

  const overriddenFields = React.useMemo(() => Array.from(overridden).sort(), [overridden]);

  const value = React.useMemo<WizardStateContextValue>(
    () => ({
      state,
      overriddenFields,
      agentPulseTick: pulseTick,
      agentPulseKeys: pulseKeys,
      agentPulseLog: pulseLog,
      setField,
      applyAgentPatch,
      clearField,
      reset,
      wizardScreen,
      wizardInPane,
      wizardFramed,
      setWizardScreen,
      screenIssue,
      setScreenIssue,
      moveHeld,
      setMoveHeld,
      nextScreen,
      setNextScreen,
      setScreenNavigator,
      navigateScreen,
      returnScreen,
      reopenedScreen,
      setReopenedScreen,
      restoredSetup,
      setRestoredSetup,
      agentBusy,
      setAgentBusy,
      agentWritingFields,
      setAgentWritingFields,
      autoFeedback,
      sendAutoFeedback,
      finishedAutoFeedback,
      setFinishedAutoFeedback,
      writeBefore,
      noteWriteBefore,
      restoreWriteBefore,
      viewChanges,
      setViewChanges,
      fileLinks,
      setFileLinks,
      changesToggle,
      setChangesToggle,
      repoBase,
      setRepoBase,
      repoPaths,
      setRepoPaths,
      chatFloat,
      setChatFloat,
      draftFiles,
      setDraftFiles,
      setupSummary,
      setSetupSummary,
      setupStartTick,
      noteSetupStart,
      lineComments,
      addLineComment,
      removeLineComment,
      updateLineComment,
      setCommentLine,
      readCommentFiles,
      placeLineComments,
      clearLineComments,
      hasLineComments,
      setLineCommentsDraft,
    }),
    [
      state,
      overriddenFields,
      pulseTick,
      pulseKeys,
      pulseLog,
      setField,
      applyAgentPatch,
      clearField,
      reset,
      wizardScreen,
      wizardInPane,
      wizardFramed,
      setWizardScreen,
      screenIssue,
      moveHeld,
      nextScreen,
      setScreenNavigator,
      navigateScreen,
      returnScreen,
      reopenedScreen,
      restoredSetup,
      agentBusy,
      agentWritingFields,
      setAgentWritingFields,
      autoFeedback,
      sendAutoFeedback,
      finishedAutoFeedback,
      writeBefore,
      noteWriteBefore,
      restoreWriteBefore,
      viewChanges,
      changesToggle,
      setViewChanges,
      fileLinks,
      setFileLinks,
      repoBase,
      setRepoBase,
      repoPaths,
      chatFloat,
      draftFiles,
      setupSummary,
      setSetupSummary,
      setupStartTick,
      noteSetupStart,
      lineComments,
      addLineComment,
      removeLineComment,
      updateLineComment,
      setCommentLine,
      readCommentFiles,
      placeLineComments,
      clearLineComments,
      hasLineComments,
    ],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/** Safe variant — returns null when outside a provider. */
export function useWizardStateOptional(): WizardStateContextValue | null {
  return React.useContext(Ctx);
}

/** Whether a running agent write is changing this wizard field (or any of these), so the form holds it. */
export function useAgentFieldLock(
  field: keyof WizardState | ReadonlyArray<keyof WizardState>,
): boolean {
  const writing = React.useContext(Ctx)?.agentWritingFields ?? [];
  const fields: readonly string[] = typeof field === "string" ? [field] : field;
  return fields.some((f) => writing.includes(f));
}

const DATA_MODES: readonly DataMode[] = ["single", "pairs"];

/**
 * Drop the held branch when an agent write picks another repository and names no branch.
 *
 * Args:
 *   prev: The shared state before the write.
 *   next: The shared state with the write merged in.
 *   patch: The agent's write.
 *
 * Returns:
 *   ``next`` without ``repo_branch`` when the branch belonged to the old repository.
 */
export function withoutStaleBranch(
  prev: WizardState,
  next: WizardState,
  patch: Partial<WizardState>,
): WizardState {
  if (!patch.repository || patch.repository === prev.repository || "repo_branch" in patch) return next;
  if (!("repo_branch" in next)) return next;
  const rest = { ...next };
  delete rest.repo_branch;
  return rest;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

const isStringList = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((x) => typeof x === "string");

/** Notes screen agents left for later screens; anything malformed drops the list. */
function parseScreenNotes(value: unknown): ScreenNote[] | null {
  if (!Array.isArray(value)) return null;
  const notes = value.filter(
    (entry): entry is ScreenNote =>
      isRecord(entry) && typeof entry.screen === "string" && typeof entry.note === "string",
  );
  return notes.length === value.length ? notes : null;
}

/**
 * Extract the subset of a tool result that updates the wizard. Defensive:
 * accepts any object and picks only known wizard keys with expected types.
 */
export function extractWizardPatch(result: unknown): Partial<WizardState> {
  if (!isRecord(result)) return {};
  const wrap = isRecord(result.wizard_state) ? result.wizard_state : result;
  const patch: Partial<WizardState> = {};

  for (const key of [
    "dataset_ready",
    "columns_configured",
    "model_configured",
    "shuffle",
    "is_private",
    "repo_created_by_skynet",
  ] as const) {
    if (typeof wrap[key] === "boolean") patch[key] = wrap[key] as boolean;
  }
  for (const key of [
    "job_name",
    "job_description",
    "task_objective",
    "task_background",
    "optimizer_name",
    "run_code",
    "metric_code",
    "ascent_toml",
    // An empty branch is the repository's default branch.
    "repo_branch",
  ] as const) {
    if (typeof wrap[key] === "string") patch[key] = wrap[key] as string;
  }
  for (const key of [
    "staged_dataset_id",
    "source_dataset_id",
    "expected_field",
    "repository",
    "workspace_base",
  ] as const) {
    if (typeof wrap[key] === "string" && wrap[key]) patch[key] = wrap[key] as string;
  }
  if (isRecord(wrap.workspace_files)) {
    const files = Object.entries(wrap.workspace_files).filter(
      (entry): entry is [string, string] => typeof entry[1] === "string",
    );
    if (files.length > 0) patch.workspace_files = Object.fromEntries(files);
  }
  // Sent whole, so an empty list clears the deletes.
  if (isStringList(wrap.workspace_deleted)) patch.workspace_deleted = wrap.workspace_deleted;
  if (isStringList(wrap.dataset_columns)) patch.dataset_columns = wrap.dataset_columns;
  const notes = parseScreenNotes(wrap.screen_notes);
  if (notes) patch.screen_notes = notes;
  if (isStringList(wrap.input_fields)) patch.input_fields = wrap.input_fields;
  const roles = rolesFields(wrap.column_roles);
  if (roles && !patch.input_fields && !patch.expected_field) Object.assign(patch, roles);

  const mode = DATA_MODES.find((m) => m === wrap.data_mode);
  if (mode) patch.data_mode = mode;
  // Only Auto and repository engines run, so any other id from the agent is dropped.
  const choice = storedOptimizerChoice(wrap.optimizer_choice);
  if (choice) patch.optimizer_choice = choice;

  if (isRecord(wrap.workflow) && Array.isArray(wrap.workflow.nodes)) {
    patch.workflow = wrap.workflow as unknown as WizardState["workflow"];
  }
  if (isRecord(wrap.model_config)) patch.model_config = wrap.model_config;
  if (isRecord(wrap.reflection_model_config))
    patch.reflection_model_config = wrap.reflection_model_config;

  if (isRecord(wrap.split_fractions)) {
    const { train, val, test } = wrap.split_fractions;
    if (typeof train === "number" && typeof val === "number" && typeof test === "number") {
      patch.split_fractions = { train, val, test };
    }
  }
  if (typeof wrap.seed === "number" && Number.isFinite(wrap.seed)) patch.seed = wrap.seed;
  if (wrap.max_cost_cents === null) {
    patch.max_cost_cents = null;
  } else if (
    typeof wrap.max_cost_cents === "number" &&
    Number.isInteger(wrap.max_cost_cents) &&
    wrap.max_cost_cents > 0
  ) {
    patch.max_cost_cents = wrap.max_cost_cents;
  }

  return patch;
}
