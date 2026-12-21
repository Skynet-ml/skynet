"use client";

/*
 * The chat's Terminal tab, as in the Claude desktop app: the user's login shell
 * ($SHELL, else zsh, bash, sh) in the home folder, drawn by xterm.js. The chat's
 * agent types into the same shell with `terminal_write`, so the user sees each
 * key and can take over (or press Ctrl+C) at any time. Only the Mac app has it.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { fetchWithAuthRetry } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { ArrowClockwise, Terminal } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { XtermView, type ShellChunk, type ShellIo } from "@/shared/ui/xterm-view";

import { EmptyState } from "./empty-state";
import { openPaneTab, type TabProps, type TabView } from "./registry";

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
  if (!res.ok) throw new Error(`terminal: ${res.status}`);
  return (await res.json()) as T;
}

/** Start the chat's shell, or return the one that runs. */
const openTerminal = (chat: string) => call<TerminalState>(terminalPath(chat), { method: "POST" });

/**
 * Type a one-line command into the chat's shell and press Enter, for the Run button on a
 * chat code block. The Terminal tab opens first, so the user sees the line typed.
 */
export async function runInTerminal(chat: string, command: string): Promise<void> {
  openPaneTab({ kind: "terminal", ref: null, preview: false });
  const reply = await call<{ outcome: string }>(`${terminalPath(chat)}/run`, {
    method: "POST",
    body: JSON.stringify({ command }),
  }).catch(() => null);
  const outcome = reply?.outcome;
  if (outcome === "typed") return;
  // Skynet never types over a command that runs or a line the user started.
  toast.error(
    msg(outcome === "busy" || outcome === "in_use" ? "agent.terminal.run_busy" : "agent.terminal.run_failed"),
  );
}

function ChatTerminal({ chat }: { chat: string }) {
  const [state, setState] = React.useState<TerminalState | null>(null);
  const [failed, setFailed] = React.useState(false);

  const open = React.useCallback(async () => {
    setFailed(false);
    const next = await openTerminal(chat).catch(() => null);
    if (next) setState(next);
    else setFailed(true);
  }, [chat]);

  React.useEffect(() => {
    void open();
  }, [open]);

  const io = React.useMemo<ShellIo>(
    () => ({
      read: (since) => call<TerminalOutput>(`${terminalPath(chat)}/output?since=${since}`),
      send: (data) => call(`${terminalPath(chat)}/input`, { method: "POST", body: JSON.stringify({ data }) }),
      resize: (cols, rows) =>
        call(`${terminalPath(chat)}/resize`, { method: "POST", body: JSON.stringify({ cols, rows }) }),
    }),
    [chat],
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
        text={msg("agent.terminal.start_failed")}
        action={msg("agent.terminal.restart")}
        onAction={() => void open()}
      />
    );
  if (!state) return <div className="flex-1" />;
  const running = state.status === "running";
  return (
    <div dir="ltr" className="flex min-h-0 flex-1 flex-col">
      <XtermView
        io={io}
        running={running}
        follow
        onChunk={onChunk}
        label={msg("agent.terminal.tab")}
        className="min-h-0 flex-1 px-3 py-2"
      />
      {!running && (
        <div className="flex items-center gap-2 border-t border-border px-3 py-1.5 text-xs text-muted-foreground">
          <span className="min-w-0 flex-1 truncate" dir="auto">
            {formatMsg("agent.terminal.exited", { code: state.exit_code ?? 0 })}
          </span>
          <Button size="xs" variant="ghost" onClick={() => void open()}>
            <ArrowClockwise className="size-3.5" aria-hidden />
            {msg("agent.terminal.restart")}
          </Button>
        </div>
      )}
    </div>
  );
}

function TerminalBody({ ctx }: TabProps) {
  const chat = ctx.conversationId;
  if (!chat || !isLocalMode()) return <EmptyState icon={Terminal} text={msg("agent.terminal.unavailable")} />;
  // A new chat gets its own shell on a clean screen.
  return <ChatTerminal key={chat} chat={chat} />;
}

function TerminalLabel() {
  return (
    <>
      <Terminal className="size-3.5" aria-hidden />
      {msg("agent.terminal.tab")}
    </>
  );
}

export const terminalTab: TabView = {
  name: () => msg("agent.terminal.tab"),
  Label: TerminalLabel,
  Body: TerminalBody,
};
