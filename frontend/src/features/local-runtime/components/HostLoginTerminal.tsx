"use client";

/*
 * The sign-in terminal for every provider the Usage tab's terminal does not
 * connect. As in the Codex and Claude desktop apps, the Mac app starts the
 * user's login shell in a pseudo-terminal and types the CLI's own sign-in
 * command (or the ACP agent's terminal method) into it. This view is a real
 * terminal (xterm.js) on that shell's byte stream: keys and size changes go
 * back as they are. An agent that signs in by itself opens its page in the
 * browser and shows only a wait line. An install runs in the same frame: the
 * vendor's install command in the shell, or Skynet's registry install as lines.
 */

import * as React from "react";
import { useWait } from "@/shared/hooks/use-wait";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { DrawnCheck, IconSwap } from "@/shared/ui/icon-swap";
import { CopyButton } from "@/shared/ui/copy-button";
import { Square, Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { TerminalPrompt } from "@/shared/ui/terminal-prompt";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { TerminalFrame, XtermView, type ShellIo } from "@/shared/ui/xterm-view";
import {
  cancelHostLogin,
  readHostLoginOutput,
  resizeHostLogin,
  sendHostLogin,
  startHostLogin,
  type HostLogin,
  type HostLoginOutput,
} from "../hooks/use-host-cli-providers";
import type { HostCliProvider } from "../lib/add-provider";

type Kind = HostLogin["kind"];

const INSTALL_ERROR_KEYS: Record<string, MessageKey> = {
  install_failed: "local_providers.install.error.install_failed",
  start_failed: "local_providers.install.error.start_failed",
  timed_out: "local_providers.install.error.timed_out",
  cancelled: "local_providers.install.error.cancelled",
};

/** The status lines of a sign-in, and of an install where they differ. */
const TEXT = {
  login: {
    ready: "local_providers.login.ready",
    starting: "local_providers.login.starting",
    done: "local_providers.login.done",
    failed: "local_providers.login.error.sign_in_failed",
  },
  install: {
    ready: "local_providers.install.ready",
    starting: "local_providers.install.starting",
    done: "local_providers.install.done",
    failed: "local_providers.install.error.install_failed",
  },
} as const satisfies Record<Kind, Record<string, MessageKey>>;

const ERROR_KEYS: Record<string, MessageKey> = {
  not_installed: "local_providers.login.error.not_installed",
  start_failed: "local_providers.login.error.start_failed",
  timed_out: "local_providers.login.error.timed_out",
  sign_in_failed: "local_providers.login.error.sign_in_failed",
  cancelled: "local_providers.login.error.cancelled",
};

/** A glyph action with the hover tile, as in the Usage tab's terminal. */
const ACTION_CLASS =
  "size-6 text-muted-foreground duration-150 ease-out hover:bg-accent hover:text-foreground focus-visible:border-transparent focus-visible:text-primary focus-visible:ring-0 active:scale-90";

type View =
  | { kind: "idle" }
  | { kind: "starting" }
  | { kind: "refused"; reason: string }
  | { kind: "login"; login: HostLogin };

/** One status line: a glyph for its tone, the text, and actions at the end. */
function Line({
  tone,
  children,
  actions,
}: {
  tone: "run" | "ok" | "err" | "dim";
  children: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        "flex items-start gap-2",
        tone === "ok" && "text-[var(--status-success)]",
        tone === "err" && "text-[var(--status-failed)]",
        (tone === "dim" || tone === "run") && "text-muted-foreground",
      )}
      role={tone === "err" ? "alert" : undefined}
      aria-live={tone === "ok" || tone === "err" ? "polite" : undefined}
    >
      <span aria-hidden="true" className="flex h-5 w-3.5 shrink-0 items-center justify-center">
        <IconSwap id={tone}>
          {tone === "run" ? (
            <Spinner size="xs" className="text-primary" />
          ) : tone === "ok" ? (
            <DrawnCheck className="size-3.5" />
          ) : tone === "err" ? (
            <Warning className="size-3.5" />
          ) : (
            <span className="text-muted-foreground/70">{"$"}</span>
          )}
        </IconSwap>
      </span>
      <span className="min-w-0 flex-1 break-words">{children}</span>
      {actions && <span className="-my-0.5 flex shrink-0 items-center gap-1">{actions}</span>}
    </div>
  );
}

/** The login shell, drawn by xterm.js until the shell ends. */
function ShellView({
  providerId,
  running,
  onState,
  onLost,
}: {
  providerId: string;
  running: boolean;
  onState: (login: HostLogin) => void;
  onLost: () => void;
}) {
  const io = React.useMemo<ShellIo>(
    () => ({
      read: (since) => readHostLoginOutput(providerId, since),
      send: (data) => sendHostLogin(providerId, data),
      resize: (cols, rows) => resizeHostLogin(providerId, cols, rows),
    }),
    [providerId],
  );
  return (
    <XtermView
      io={io}
      running={running}
      onChunk={(chunk) => onState(chunk as HostLoginOutput)}
      onLost={onLost}
      label={msg("localUsage.terminal.label")}
      className="h-72"
    />
  );
}

/**
 * Sign in to (or install) one provider in a real terminal drawn in the app.
 * Nothing runs until the user presses Enter on the first line. Leaving the
 * view stops a sign-in or install that still runs.
 */
export function HostLoginTerminal({
  provider,
  kind = "login",
  method = null,
  onReady,
}: {
  provider: HostCliProvider;
  kind?: Kind;
  /** The sign-in method; none uses the provider's own default. Mount again for another one. */
  method?: string | null;
  /** The provider signed in (or offers no sign-in), or the install finished. */
  onReady?: () => void;
}) {
  const name = provider.label ?? provider.name;
  const text = TEXT[kind];
  const command = kind === "install" ? provider.install_command : provider.login_command;
  const [view, setView] = React.useState<View>({ kind: "idle" });
  // Each start gets a new terminal, so a retry starts on a clean screen.
  const [run, setRun] = React.useState(0);
  const startRef = React.useRef<HTMLButtonElement>(null);
  const running = view.kind === "login" && view.login.status === "running";

  const start = async () => {
    setView({ kind: "starting" });
    const result = await startHostLogin(provider.id, kind, method).catch(() => ({
      refused: "start_failed",
    }));
    setRun((n) => n + 1);
    setView(
      "refused" in result
        ? { kind: "refused", reason: result.refused }
        : { kind: "login", login: result },
    );
  };

  const onState = React.useCallback((login: HostLogin) => {
    // A stop the user made wins over output that was still on its way.
    setView((current) =>
      current.kind === "login" && current.login.status !== "running"
        ? current
        : { kind: "login", login },
    );
  }, []);

  const onLost = React.useCallback(() => {
    setView((current) =>
      current.kind === "login" && current.login.status === "running"
        ? { kind: "login", login: { ...current.login, status: "failed", error: "lost" } }
        : current,
    );
  }, []);

  const stop = () => {
    void cancelHostLogin(provider.id).catch(() => {});
    setView((current) =>
      current.kind === "login"
        ? { kind: "login", login: { ...current.login, status: "failed", error: "cancelled" } }
        : current,
    );
  };

  // A sign-in left open would keep its shell running for up to ten minutes.
  const runningRef = React.useRef(running);
  React.useEffect(() => {
    runningRef.current = running;
  }, [running]);
  React.useEffect(
    () => () => {
      if (runningRef.current) void cancelHostLogin(provider.id).catch(() => {});
    },
    [provider.id],
  );

  React.useEffect(() => {
    if (view.kind === "idle") startRef.current?.focus({ preventScroll: true });
  }, [view.kind]);

  const login = view.kind === "login" ? view.login : null;
  const noSignIn = view.kind === "refused" && view.reason === "no_sign_in";
  const failure =
    view.kind === "refused" && !noSignIn
      ? view.reason
      : login?.status === "failed"
        ? (login.error ?? "lost")
        : null;
  const failureKey =
    (kind === "install" ? INSTALL_ERROR_KEYS : ERROR_KEYS)[failure ?? ""] ?? text.failed;
  const ready = noSignIn || login?.status === "done";
  // Only an install works by itself: a sign-in waits for the user, so it has no time left.
  const installing = useWait({
    key: `cli-install:${provider.id}`,
    active: kind === "install" && (view.kind === "starting" || running),
    // A stop, an error and a refusal all end it with no install.
    failed: login?.status !== "done",
  });
  // Callers pass a new arrow each render; firing on that change would loop once
  // onReady sets state. Fire only when the session becomes ready.
  const onReadyRef = React.useRef(onReady);
  React.useEffect(() => {
    onReadyRef.current = onReady;
  });
  React.useEffect(() => {
    if (ready) onReadyRef.current?.();
  }, [ready]);

  return (
    <TerminalFrame aria-label={msg("localUsage.terminal.label")}>
      <div dir="ltr" className="flex flex-col gap-2 px-3.5 py-3 text-start leading-5">
        <Line
          tone="dim"
          actions={
            <>
              {command && (
                <CopyButton
                  text={command}
                  ariaLabel={msg("local_providers.wizard.copy_command")}
                  size="icon-xs"
                  className={ACTION_CLASS}
                />
              )}
              {running && (
                <Button
                  size="icon-xs"
                  variant="ghost"
                  className={ACTION_CLASS}
                  aria-label={msg("local_providers.login.stop")}
                  onClick={stop}
                >
                  <Square className="size-3.5" aria-hidden="true" />
                </Button>
              )}
            </>
          }
        >
          <span className="text-foreground">{command ?? name}</span>
          {view.kind === "idle" && (
            <TerminalPrompt
              ref={startRef}
              className="block text-muted-foreground"
              dir="auto"
              onClick={() => void start()}
            >
              {msg(text.ready, { name })}
            </TerminalPrompt>
          )}
        </Line>

        {view.kind === "starting" && <Line tone="run">{msg(text.starting)}</Line>}

        {/* The frame is left to right in every language; the label is not. */}
        {installing && (
          <div dir="auto">
            <WaitProgress
              wait={installing}
              label={msg("local_providers.install.running", { name })}
            />
          </div>
        )}

        {login?.mode === "terminal" && (
          <ShellView
            key={run}
            providerId={provider.id}
            running={running}
            onState={onState}
            onLost={onLost}
          />
        )}

        {login?.status === "running" && login.url && (
          <Line tone="run">
            <TerminalPrompt
              aria-label={msg("localUsage.terminal.openPage")}
              onClick={() => window.open(login.url ?? "", "_blank", "noopener,noreferrer")}
            >
              {msg("localUsage.terminal.browserWait")}
            </TerminalPrompt>
          </Line>
        )}

        {login?.status === "running" && login.user_code && (
          <Line
            tone="dim"
            actions={
              <CopyButton
                text={login.user_code}
                ariaLabel={msg("localUsage.terminal.copyCode")}
                copiedAriaLabel={msg("localUsage.terminal.copied")}
                size="icon-xs"
                className={ACTION_CLASS}
                autoTooltip
              />
            }
          >
            {msg("localUsage.setup.userCode")}{" "}
            <code className="rounded-md border border-primary/30 bg-primary/10 px-2 py-0.5 font-semibold tracking-[0.2em] text-foreground">
              {login.user_code}
            </code>
          </Line>
        )}

        {login?.status === "running" && login.mode === "agent" && (
          <Line tone="run">{msg("local_providers.login.agent", { name })}</Line>
        )}

        {login?.status === "done" && <Line tone="ok">{msg(text.done, { name })}</Line>}

        {noSignIn && (
          <Line tone="ok">{msg("local_providers.login.error.no_sign_in", { name })}</Line>
        )}

        {failure && (
          <Line tone="err">
            <TerminalPrompt aria-label={msg("localUsage.setup.retry")} onClick={() => void start()}>
              {msg(failureKey, { name })}
            </TerminalPrompt>
          </Line>
        )}
      </div>
    </TerminalFrame>
  );
}
