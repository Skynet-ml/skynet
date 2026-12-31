"use client";

/*
 * The chat's Terminal tab, as in the Claude desktop app: the user's login shell
 * ($SHELL, else zsh, bash, sh) in the home folder, drawn by xterm.js. A chat of the
 * engine shows the engine's terminal instead, in the chat's folder. The chat's
 * agent types into the same shell with `terminal_write`, so the user sees each
 * key and can take over (or press Ctrl+C) at any time. Only the Mac app has it.
 *
 * The user can open more shells as tabs, and split a tab into some shells. When a shell ends, a new one starts in its place.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { CloseTerminalDialog, useTerminalClose } from "@/features/desktop-behaviour";
import { useWait } from "@/shared/hooks/use-wait";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { Columns, Rows, Terminal, X } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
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
import { useClearKey, useFrontTerminal } from "./terminal-keys";
import { formatSplits, MAX_PANES, parseSplits, type SplitDirection } from "./terminal-splits";
import { freeShell, MAX_TAB, tabQuery, terminalsFull } from "./terminal-tabs";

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

// The chats whose shell 0 must show again: the user closed it in a split tab, and a command goes to it.
const wanted = new Set<string>();
const wantedListeners = new Set<() => void>();
const onWanted = (listener: () => void) => {
  wantedListeners.add(listener);
  return () => void wantedListeners.delete(listener);
};

/** Open the Terminal tab of the chat's shell 0 with that shell on show. */
function showFirstShell(chat: string): void {
  wanted.add(chat);
  openPaneTab({ kind: "terminal", ref: null, preview: false });
  for (const listener of wantedListeners) listener();
}

/**
 * Type a one-line command into the chat's shell and press Enter, for the Run button on a
 * chat code block. The Terminal tab opens first, so the user sees the line typed.
 */
export async function runInTerminal(chat: string, command: string): Promise<void> {
  showFirstShell(chat);
  await last;
  report(await typeLine(chat, command));
}

/** What became of a line: the shell has it, a command or a half line is in the way, or it did not go. */
type Outcome = "typed" | "busy" | "refused" | "failed";

/** Type a line into one shell of the chat. */
async function typeLine(chat: string, command: string, tab = 0, stopOnSettle = false): Promise<Outcome> {
  try {
    const { outcome } = await call<{ outcome: string }>(`${terminalPath(chat)}/run${tabQuery(tab)}`, {
      method: "POST",
      body: JSON.stringify({ command, ...(stopOnSettle && { stop_on_settle: true }), ...accountsFor(chat) }),
    });
    if (outcome === "typed") return outcome;
    // Skynet never types over a command that runs or a line the user started.
    return outcome === "busy" || outcome === "in_use" ? "busy" : "failed";
  } catch (error) {
    return error instanceof AccountRefusedError ? "refused" : "failed";
  }
}

function report(outcome: Outcome): void {
  if (outcome === "refused") toast.error(msg("cli_accounts.terminal_refused"));
  else if (outcome === "busy") toast.error(msg("agent.terminal.run_busy"));
  else if (outcome === "failed") toast.error(msg("agent.terminal.run_failed"));
}

/**
 * Run a project action. It takes the chat's shell while that one is free, else a new Terminal tab,
 * so a dev server does not keep the next action out.
 *
 * Args:
 *   chat: The saved chat.
 *   command: The one-line command.
 *   stopOnSettle: Always use a new shell, which the engine closes when the chat is done.
 *
 * Returns:
 *   True when the shell has the line.
 */
export async function runAction(chat: string, command: string, stopOnSettle: boolean): Promise<boolean> {
  let outcome: Outcome = "busy";
  if (!stopOnSettle) {
    await last;
    outcome = await typeLine(chat, command);
    // The tab opens after the line, because a busy shell must not come to the front.
    if (outcome !== "busy") showFirstShell(chat);
  }
  if (outcome === "busy") {
    let run: Promise<Outcome> | null = null;
    openPaneTab({
      kind: "terminal",
      ref: null,
      preview: false,
      // In the queue before the new tab's own start, because only the first start of a shell can set the stop.
      ownShell: (id) => {
        const tab = Number(id.split("#")[1]) - 1;
        if (tab <= MAX_TAB) run = inOrder(() => typeLine(chat, command, tab, stopOnSettle));
      },
    });
    outcome = await (run ?? Promise.resolve<Outcome>("busy"));
  }
  report(outcome);
  return outcome === "typed";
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
const shellOf = (tab: Pick<OpenTab, "id">) => {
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

  const frame = React.useRef<HTMLDivElement>(null);
  useClearKey(frame, state?.status === "running", () => {
    // A form feed leaves the lines above the screen in xterm.js.
    control.current?.clear();
    void call(`${terminalPath(chat)}/clear${tabQuery(tab)}`, { method: "POST" })
      // The screen must also clear when the engine kept its history.
      .catch(() => null)
      // The shell clears its own screen on a form feed, and draws its prompt again.
      .then(() => io.send("\u000c"))
      .catch(() => {});
  });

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
      <TerminalFrame className="flex min-h-0 flex-1 flex-col">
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
    <TerminalFrame className="flex min-h-0 flex-1 flex-col">
      <div
        ref={frame}
        dir="ltr"
        className="flex min-h-0 flex-1 flex-col px-3.5 py-3 text-start leading-5"
      >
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

/** Stop a shell for good. */
const stopShell = (chat: string, n: number) =>
  void inOrder(() => call(`${terminalPath(chat)}${tabQuery(n)}`, { method: "DELETE" })).catch(
    () => {},
  );

/** The program that runs in a shell, or null. The shell's own name stands for a program without one. */
const programIn = (chat: string, n: number): Promise<string | null> =>
  call<{ running: boolean; command: string | null }>(
    `${terminalPath(chat)}/activity${tabQuery(n)}`,
    // The shell must also close when the backend does not answer.
    { signal: AbortSignal.timeout(3000) },
  ).then(({ running, command }) => (running ? (command ?? tabName(n)) : null));

/** A small button for the shells of a tab. */
function ShellButton({
  label,
  disabled,
  onClick,
  variant = "ghost",
  className,
  children,
}: {
  label: string;
  disabled?: boolean;
  onClick: () => void;
  variant?: "ghost" | "secondary";
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        size="icon-sm"
        variant={variant}
        aria-label={label}
        disabled={disabled}
        className={className}
        onClick={onClick}
      >
        {children}
      </Button>
    </TooltipButton>
  );
}

/**
 * The shells of one Terminal tab. A new chat's shells start under the pane's draft key;
 * when the chat gets its id, `adoptTerminals` moves them to it.
 *
 * Args:
 *   ctx: The pane's context.
 *   tab: The pane tab; its `ref` holds the split shells.
 *   active: Whether the tab is on show.
 */
function PaneTerminal({ ctx, tab, active }: { ctx: TabContext; tab: OpenTab; active: boolean }) {
  const chat = ctx.conversationId;
  const { paneChat } = ctx;
  const folder = ctx.folder ?? null;
  const [blank] = React.useState(chat === null);
  const ownerOf = () =>
    chat === null ? draftOf(paneChat) : (blank && drafts.get(paneChat)) || chat;
  const owner = React.useSyncExternalStore(onDrafts, ownerOf, ownerOf);

  const own = shellOf(tab);
  const splits = parseSplits(tab.ref);
  const shells = splits.own ? [own, ...splits.shells] : splits.shells;
  const [picked, setPicked] = React.useState(own);
  const front = shells.includes(picked) ? picked : shells[0]!;
  const host = React.useRef<HTMLDivElement>(null);
  // A command can bring the closed first shell back, so its place stays free.
  const full = splits.shells.length >= MAX_PANES - 1 || terminalsFull(ctx.terminalTabs?.() ?? []);
  const { question, drop, closing } = useTerminalClose();

  const split = (direction: SplitDirection) => {
    const used = (ctx.terminalTabs?.() ?? []).flatMap((t) => [
      shellOf(t),
      ...parseSplits(t.ref).shells,
    ]);
    const next = full ? null : freeShell([...used, own, ...splits.shells]);
    if (next === null) return;
    const at = splits.shells.indexOf(front) + 1;
    ctx.setTabRef?.(
      tab.id,
      formatSplits({ ...splits, direction, shells: splits.shells.toSpliced(at, 0, next) }),
    );
    setPicked(next);
  };
  const remove = React.useEffectEvent((n: number) => {
    // The last shell closes with its tab.
    if (!shells.includes(n) || shells.length === 1) return;
    // The agent's shell stays for its tools.
    if (n !== 0) stopShell(owner, n);
    const at = shells.indexOf(n);
    if (front === n) setPicked(shells[at - 1] ?? shells[at + 1]!);
    ctx.setTabRef?.(
      tab.id,
      formatSplits({
        ...splits,
        own: splits.own && n !== own,
        shells: splits.shells.filter((each) => each !== n),
      }),
    );
  });
  const asked = React.useSyncExternalStore(
    onWanted,
    () => own === 0 && chat !== null && wanted.has(chat),
    () => false,
  );
  const showOwn = React.useEffectEvent(() => {
    if (chat !== null) wanted.delete(chat);
    for (const listener of wantedListeners) listener();
    if (splits.own) return;
    ctx.setTabRef?.(tab.id, formatSplits({ ...splits, own: true }));
    setPicked(own);
  });
  React.useEffect(() => {
    if (asked) showOwn();
  }, [asked]);
  // The question can wait for a while, so the close then works on the newest shells.
  const [gone, setGone] = React.useState<number | null>(null);
  React.useEffect(() => {
    if (gone === null) return;
    setGone(null);
    remove(gone);
  }, [gone]);
  const askRemove = (n: number) => closing(
      // A close hides the agent's shell and stops nothing in it.
      () => (n === 0 ? [] : [programIn(owner, n)]),
      () => setGone(n),
    );

  useFrontTerminal(active, (command, alone) => {
    if (command === "terminal.toggle")
      host.current?.querySelector<HTMLElement>(`[data-shell="${front}"] textarea`)?.focus();
    else if (command === "terminal.split") split("h");
    else if (command === "terminal.splitVertical") split("v");
    else if (command === "terminal.close") {
      // The close of the last shell is the close of the tab.
      if (shells.length === 1) return false;
      askRemove(front);
    } else {
      const at = shells.indexOf(front) + (command === "terminal.next" ? 1 : -1);
      const next = shells[alone ? (at + shells.length) % shells.length : at];
      if (next === undefined) return false;
      setPicked(next);
    }
    return true;
  });

  return (
    <div ref={host} data-thread-terminal-drawer className="flex min-h-0 flex-1 flex-col">
      <div className="flex shrink-0 justify-end gap-1 px-3 pt-2">
        <ShellButton
          label={msg("keybindings.terminal_split")}
          disabled={full}
          onClick={() => split("h")}
        >
          <Columns className="size-3.5" aria-hidden />
        </ShellButton>
        <ShellButton
          label={msg("keybindings.terminal_split_vertical")}
          disabled={full}
          onClick={() => split("v")}
        >
          <Rows className="size-3.5" aria-hidden />
        </ShellButton>
      </div>
      <div
        className={cn(
          "m-3 mt-2 flex min-h-0 flex-1 gap-2",
          splits.direction === "v" && "flex-col",
        )}
      >
        {shells.map((n) => (
          <div
            key={n}
            data-shell={n}
            className="relative flex min-h-0 min-w-0 flex-1 flex-col"
            onFocusCapture={() => setPicked(n)}
          >
            <ChatTerminal
              key={owner}
              chat={owner}
              tab={n}
              active={active && front === n}
              folder={folder}
            />
            {shells.length > 1 && (
              <ShellButton
                label={formatMsg("keybindings.terminal_close_one", { name: tabName(n) })}
                variant="secondary"
                className="absolute end-1.5 top-1.5"
                onClick={() => askRemove(n)}
              >
                <X className="size-3.5" aria-hidden />
              </ShellButton>
            )}
          </div>
        ))}
      </div>
      <CloseTerminalDialog
        open={question.open}
        command={question.command}
        onOpenChange={(open) => !open && drop()}
        onConfirm={() => {
          // A second click while the dialog fades out must not close again.
          if (question.open) question.close();
          drop();
        }}
      />
    </div>
  );
}

/** The tab's body: the pane's shells, or a note outside the Mac app. */
function TerminalBody({ ctx, tab, active }: TabProps) {
  if (!isLocalMode())
    return <EmptyState icon={Terminal} text={msg("agent.terminal.unavailable")} />;
  // A change to another chat starts its own shells on clean screens.
  return <PaneTerminal key={ctx.paneChat} ctx={ctx} tab={tab} active={active} />;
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

/** The shells that a close of the tab stops. The agent's shell 0 stays for its tools. */
function closableShells(tab: OpenTab, ctx: TabContext) {
  const chat = ctx.conversationId ?? drafts.get(ctx.paneChat);
  if (!isLocalMode() || !chat) return null;
  const splits = parseSplits(tab.ref);
  const shells = [...(splits.own ? [shellOf(tab)] : []), ...splits.shells].filter((n) => n !== 0);
  return shells.length > 0 ? { chat, shells } : null;
}

/** The programs in the shells that a close stops, one on each line. */
function runningProgram(tab: OpenTab, ctx: TabContext): Promise<string | null> | null {
  const closable = closableShells(tab, ctx);
  if (!closable) return null;
  return Promise.all(
    // A shell that cannot be read must not hide the program of another.
    closable.shells.map((n) => programIn(closable.chat, n).catch(() => null)),
  ).then((names) => names.filter((name) => name !== null).join("\n") || null);
}

/**
 * Stop a closed Terminal tab's shells. The agent's shell 0 stays for its tools.
 *
 * Args:
 *   tab: The closed tab.
 *   ctx: The pane's context.
 */
function closeTerminal(tab: OpenTab, ctx: TabContext) {
  const closable = closableShells(tab, ctx);
  for (const n of closable?.shells ?? []) stopShell(closable!.chat, n);
}

export const terminalTab: TabView = {
  name: ({ tab }) => (shellOf(tab) === 0 ? msg("agent.terminal.tab") : tabName(shellOf(tab))),
  Label: TerminalLabel,
  Body: TerminalBody,
  onClose: closeTerminal,
  running: runningProgram,
};
