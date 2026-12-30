"use client";

/*
 * The chat's Terminal tab, as in the Claude desktop app: the user's login shell
 * ($SHELL, else zsh, bash, sh) in the home folder, drawn by xterm.js. A chat of the
 * engine shows the engine's terminal instead, in the chat's folder. The chat's
 * agent types into the same shell with `terminal_write`, so the user sees each
 * key and can take over (or press Ctrl+C) at any time. Only the Mac app has it.
 *
 * The user can open more shells as tabs. When a shell ends, a new one starts in its place.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { useWait } from "@/shared/hooks/use-wait";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { Terminal } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Bone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import {
  TerminalFrame,
  XtermView,
  type ShellChunk,
  type ShellIo,
  type XtermControl,
} from "@/shared/ui/xterm-view";

import { EmptyState } from "./empty-state";
import {
  openPaneTab,
  type OpenTab,
  type TabContext,
  type TabProps,
  type TabView,
} from "./registry";
import { MAX_TAB, tabQuery } from "./terminal-tabs";

/** The chat's shell: its id changes when the shell starts again. */
interface TerminalState {
  id: string;
  status: string;
  exit_code: number | null;
}

type TerminalOutput = TerminalState & ShellChunk;

const terminalPath = (chat: string) => `/local/terminal/${encodeURIComponent(chat)}`;

/** Call a Terminal route on the Mac app's backend and return the JSON body. */
async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${path}`, {
    ...init,
    headers: init.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (res.status === 409) throw new AccountRefusedError();
  if (!res.ok) throw new Error(`terminal: ${res.status}`);
  return (await res.json()) as T;
}

// The calls that start, stop or move shells go out one after the other. A close that arrives
// after the next open of the same tab would stop the new shell, and a close or an open that
// passes the move of a draft's shells would miss them.
let last: Promise<unknown> = Promise.resolve();
function inOrder<T>(run: () => Promise<T>): Promise<T> {
  const next = last.then(run);
  last = next.catch(() => null);
  return next;
}

// The CLI accounts the user picked in the chat on view. A new shell gets them, so a CLI typed in
// it uses the account that the chat's next message uses. A new chat has no id, as its draft key.
let picked: { chat: string | null; accounts: Readonly<Record<string, string>> } = { chat: null, accounts: {} };

/** Tell the Terminal tab the account picks of the chat on view. */
export function setTerminalAccounts(
  chat: string | null,
  accounts: Readonly<Record<string, string>>,
): void {
  picked = { chat, accounts };
}

/** The backend would start the shell on an account that the user did not choose. */
class AccountRefusedError extends Error {}

/** The body part with the picks of `chat`; throws when the user must choose an account first. */
function accountsFor(chat: string): { accounts?: Readonly<Record<string, string>> } {
  const { accounts } = picked;
  const same = picked.chat === null ? chat.startsWith("draft-") : picked.chat === chat;
  if (!same || Object.keys(accounts).length === 0) return {};
  // An empty pick means that the chat's account is not known.
  if (Object.values(accounts).includes("")) throw new AccountRefusedError();
  return { accounts };
}

/** Start a tab's shell, or return the one that runs. */
const openTerminal = (chat: string, tab: number) =>
  inOrder(async () => {
    const body = accountsFor(chat);
    return call<TerminalState>(`${terminalPath(chat)}${tabQuery(tab)}`, {
      method: "POST",
      ...(body.accounts ? { body: JSON.stringify(body) } : {}),
    });
  });

/**
 * Type a one-line command into the chat's shell and press Enter, for the Run button on a
 * chat code block. The Terminal tab opens first, so the user sees the line typed.
 */
export async function runInTerminal(chat: string, command: string): Promise<void> {
  openPaneTab({ kind: "terminal", ref: null, preview: false });
  await last;
  let refused = false;
  const reply = await (async () =>
    call<{ outcome: string }>(`${terminalPath(chat)}/run`, {
      method: "POST",
      body: JSON.stringify({ command, ...accountsFor(chat) }),
    }))().catch((error: unknown) => {
    refused = error instanceof AccountRefusedError;
    return null;
  });
  if (refused) {
    toast.error(msg("cli_accounts.terminal_refused"));
    return;
  }
  const outcome = reply?.outcome;
  if (outcome === "typed") return;
  // Skynet never types over a command that runs or a line the user started.
  toast.error(
    msg(outcome === "busy" || outcome === "in_use" ? "agent.terminal.run_busy" : "agent.terminal.run_failed"),
  );
}

const tabName = (tab: number) => formatMsg("agent.terminal.name", { n: tab + 1 });

/**
 * The shell number of a pane tab: `terminal` is the agent's shell 0, `terminal#2` is 1.
 *
 * Args:
 *   tab: The pane tab.
 *
 * Returns:
 *   The shell's tab number on the backend.
 */
const shellOf = (tab: OpenTab) => {
  const n = Number(tab.id.split("#")[1] ?? 1);
  return Number.isInteger(n) && n > 0 && n <= MAX_TAB + 1 ? n - 1 : 0;
};

// A new chat has no id until its first message, so its shells start under one draft
// key for each pane chat; every Terminal tab of that pane shares it. The key goes away
// when the saved chat has the shells, and then the tabs change to the chat.
const drafts = new Map<number, string>();
const draftListeners = new Set<() => void>();
const onDrafts = (listener: () => void) => {
  draftListeners.add(listener);
  return () => void draftListeners.delete(listener);
};
// The shells that a move gave another tab number, by chat. The user can leave the chat before
// the move ends, so they wait here until the chat's pane shows them.
const movedShells = new Map<string, ReadonlyArray<[number, number]>>();
const draftOf = (paneChat: number) => {
  let key = drafts.get(paneChat);
  if (!key) {
    key = `draft-${crypto.randomUUID()}`;
    drafts.set(paneChat, key);
  }
  return key;
};

/** A shell that ends this soon after its start, this many times in a row, does not start again. */
const QUICK_END_MS = 2000;
const MAX_QUICK_ENDS = 3;

const ADOPT_TRIES = 5;
const ADOPT_RETRY_MS = 1000;

/**
 * Move a new chat's shells to the chat that its first message saved. The pane calls it, not
 * a Terminal tab: a hidden tab runs no effects, and the agent can use the chat's shell at once.
 *
 * Args:
 *   paneChat: The number of the pane's chat, which keys the draft.
 *   chat: The saved chat.
 */
export async function adoptTerminals(paneChat: number, chat: string): Promise<void> {
  const draft = drafts.get(paneChat);
  if (!draft) return;
  const moved = await inOrder(async () => {
    for (let n = 1; n <= ADOPT_TRIES; n++) {
      if (n > 1) await new Promise((resolve) => setTimeout(resolve, ADOPT_RETRY_MS));
      const reply = await call<{ moved: Record<string, number> }>(
        `${terminalPath(draft)}/adopt?chat=${encodeURIComponent(chat)}`,
        { method: "POST" },
      ).catch(() => null);
      if (reply) return reply.moved;
    }
    return {};
  });
  drafts.delete(paneChat);
  const pairs = Object.entries(moved).map(([from, to]): [number, number] => [Number(from), to]);
  if (pairs.length > 0) movedShells.set(chat, pairs);
  for (const listener of draftListeners) listener();
}

/**
 * Give a chat's pane each shell that the move had to give another tab number, because the
 * agent's shell has the old one. Each move shows once.
 *
 * Args:
 *   chat: The chat whose pane can show tabs now, or null.
 *   show: Called with the old and new tab number of each shell.
 */
export function useMovedShells(
  chat: string | null,
  show: (moved: ReadonlyArray<[number, number]>) => void,
): void {
  const read = () => (chat === null ? undefined : movedShells.get(chat));
  const moved = React.useSyncExternalStore(onDrafts, read, read);
  React.useEffect(() => {
    if (chat === null || !moved) return;
    movedShells.delete(chat);
    show(moved);
  });
}

/**
 * One tab's shell, in the frame of the CLI sign-in terminal. A new shell starts when it ends.
 *
 * Args:
 *   chat: The chat, or its draft key.
 *   tab: The shell's tab number.
 *   active: Whether the tab is on show.
 *   folder: The chat's project folder; file links in the output open from it.
 */
function ChatTerminal({
  chat,
  tab,
  active,
  folder,
}: {
  chat: string;
  tab: number;
  active: boolean;
  folder: string | null;
}) {
  const [state, setState] = React.useState<TerminalState | null>(null);
  const [failed, setFailed] = React.useState<
    "agent.terminal.start_failed" | "cli_accounts.terminal_refused" | null
  >(null);
  const wait = useWait({
    key: "terminal-start",
    active: active && !state && !failed,
    failed: failed !== null || !state,
  });
  const control = React.useRef<XtermControl>(null);
  // A shell whose start-up files make it exit would start again without end.
  const quickEnds = React.useRef(0);
  const openedAt = React.useRef(0);

  const open = React.useCallback(async () => {
    setFailed(null);
    try {
      const next = await openTerminal(chat, tab);
      openedAt.current = Date.now();
      setState(next);
    } catch (error) {
      setFailed(
        error instanceof AccountRefusedError ? "cli_accounts.terminal_refused" : "agent.terminal.start_failed",
      );
    }
  }, [chat, tab]);

  React.useEffect(() => {
    void open();
  }, [open]);

  const ended = state && state.status !== "running" ? state.id : null;
  React.useEffect(() => {
    if (!ended) return;
    quickEnds.current = Date.now() - openedAt.current < QUICK_END_MS ? quickEnds.current + 1 : 0;
    if (quickEnds.current < MAX_QUICK_ENDS) void open();
    else {
      quickEnds.current = 0;
      setFailed("agent.terminal.start_failed");
    }
  }, [ended, open]);

  React.useEffect(() => {
    if (active) control.current?.focus();
  }, [active]);

  const io = React.useMemo<ShellIo>(
    () => ({
      read: (since) =>
        call<TerminalOutput>(`${terminalPath(chat)}/output${tabQuery(tab, { since })}`),
      send: (data) =>
        call(`${terminalPath(chat)}/input${tabQuery(tab)}`, {
          method: "POST",
          body: JSON.stringify({ data }),
        }),
      resize: (cols, rows) =>
        call(`${terminalPath(chat)}/resize${tabQuery(tab)}`, {
          method: "POST",
          body: JSON.stringify({ cols, rows }),
        }),
    }),
    [chat, tab],
  );

  const onChunk = React.useCallback((chunk: ShellChunk) => {
    const out = chunk as TerminalOutput;
    setState((s) =>
      s && s.id === out.id && s.status === out.status && s.exit_code === out.exit_code
        ? s
        : { id: out.id, status: out.status, exit_code: out.exit_code },
    );
  }, []);

  if (failed)
    return (
      <EmptyState
        icon={Terminal}
        text={msg(failed)}
        action={msg("agent.terminal.restart")}
        onAction={() => void open()}
      />
    );
  if (!state)
    return (
      <TerminalFrame className="m-3 flex min-h-0 flex-1 flex-col">
        <div
          dir="ltr"
          className={cn(
            "flex min-h-0 flex-1 flex-col gap-4 px-3.5 py-3",
            wait && "items-center justify-center",
          )}
        >
          <LoadingState
            wait={wait}
            srLabel={msg("artifacts.loading")}
            // The terminal has its own colors, so its bones take the text color.
            skeleton={
              <div className="space-y-2 py-0.5">
                <Bone className="h-3.5 w-2/5 bg-current opacity-15" />
                <Bone className="h-3.5 w-1/4 bg-current opacity-15" />
              </div>
            }
            className="py-0"
          />
          <WaitProgress wait={wait} label={msg("artifacts.loading")} />
        </div>
      </TerminalFrame>
    );
  return (
    <TerminalFrame className="m-3 flex min-h-0 flex-1 flex-col">
      <div dir="ltr" className="flex min-h-0 flex-1 flex-col px-3.5 py-3 text-start leading-5">
        <XtermView
          io={io}
          running={state.status === "running"}
          follow
          onChunk={onChunk}
          controlRef={control}
          label={tabName(tab)}
          folder={folder}
          className="min-h-0 flex-1"
        />
      </div>
    </TerminalFrame>
  );
}

/**
 * The shell of one Terminal tab. A new chat's shells start under the pane's draft key;
 * when the chat gets its id, `adoptTerminals` moves them to it.
 *
 * Args:
 *   chat: The saved chat, or null for a new chat.
 *   paneChat: The number of the pane's chat, which keys the draft.
 *   tab: The shell's tab number.
 *   active: Whether the tab is on show.
 *   folder: The chat's project folder; file links in the output open from it.
 */
function PaneTerminal({
  chat,
  paneChat,
  tab,
  active,
  folder,
}: {
  chat: string | null;
  paneChat: number;
  tab: number;
  active: boolean;
  folder: string | null;
}) {
  const [blank] = React.useState(chat === null);
  const ownerOf = () =>
    chat === null ? draftOf(paneChat) : (blank && drafts.get(paneChat)) || chat;
  const owner = React.useSyncExternalStore(onDrafts, ownerOf, ownerOf);

  return <ChatTerminal key={owner} chat={owner} tab={tab} active={active} folder={folder} />;
}

/** The tab's body: the pane's shell, or a note outside the Mac app. */
function TerminalBody({ ctx, tab, active }: TabProps) {
  if (!isLocalMode())
    return <EmptyState icon={Terminal} text={msg("agent.terminal.unavailable")} />;
  // A change to another chat starts its own shells on clean screens.
  return (
    <PaneTerminal
      key={ctx.paneChat}
      chat={ctx.conversationId}
      paneChat={ctx.paneChat}
      tab={shellOf(tab)}
      active={active}
      folder={ctx.folder ?? null}
    />
  );
}

/** The tab's icon and name; an extra shell shows its number. */
function TerminalLabel({ tab }: TabProps) {
  const n = shellOf(tab);
  return (
    <>
      <Terminal className="size-3.5" aria-hidden />
      {n === 0 ? msg("agent.terminal.tab") : tabName(n)}
    </>
  );
}

/** The shell that a close stops. Null for the agent's shell 0, which stays for its tools. */
function closableShell(tab: OpenTab, ctx: TabContext) {
  const n = shellOf(tab);
  const chat = ctx.conversationId ?? drafts.get(ctx.paneChat);
  return n === 0 || !isLocalMode() || !chat ? null : { n, chat };
}

/** The program in a shell that a close stops. The tab's own name stands for a program without one. */
function runningProgram(tab: OpenTab, ctx: TabContext): Promise<string | null> | null {
  const shell = closableShell(tab, ctx);
  if (!shell) return null;
  return call<{ running: boolean; command: string | null }>(
    `${terminalPath(shell.chat)}/activity${tabQuery(shell.n)}`,
    // The tab must also close when the backend does not answer.
    { signal: AbortSignal.timeout(3000) },
  ).then(({ running, command }) => (running ? (command ?? tabName(shell.n)) : null));
}

/**
 * Stop a closed Terminal tab's shell. The agent's shell 0 stays for its tools.
 *
 * Args:
 *   tab: The closed tab.
 *   ctx: The pane's context.
 */
function closeTerminal(tab: OpenTab, ctx: TabContext) {
  const shell = closableShell(tab, ctx);
  if (!shell) return;
  const { n, chat } = shell;
  void inOrder(() => call(`${terminalPath(chat)}${tabQuery(n)}`, { method: "DELETE" })).catch(
    () => {},
  );
}

export const terminalTab: TabView = {
  name: ({ tab }) => (shellOf(tab) === 0 ? msg("agent.terminal.tab") : tabName(shellOf(tab))),
  Label: TerminalLabel,
  Body: TerminalBody,
  onClose: closeTerminal,
  running: runningProgram,
};
