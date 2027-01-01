"use client";

/*
 * The sign-in terminal for every provider the Usage tab's terminal does not
 * connect. As in the Codex and Claude desktop apps, the Mac app starts the
 * user's login shell in a pseudo-terminal and types the CLI's own sign-in
 * command (or the ACP agent's terminal method) into it. This view is a real
 * terminal (xterm.js) on that shell's byte stream: keys and size changes go
 * back as they are. An install runs in the same terminal: the vendor's install
 * command in the shell, or Skynet's registry install as lines. The sign-in
 * follows it there by itself.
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
  agreeHostLogin,
  cancelHostLogin,
  getLoginStatus,
  readHostLoginOutput,
  resizeHostLogin,
  sendHostLogin,
  startHostLogin,
  type HostLogin,
  type HostLoginOutput,
} from "../hooks/use-host-cli-providers";
import type { HostCliProvider } from "../lib/add-provider";
import { LOGIN_ERROR_KEYS } from "../lib/login-errors";

type Kind = HostLogin["kind"];

const INSTALL_ERROR_KEYS: Record<string, MessageKey> = {
  not_available: "local_providers.login.error.not_available",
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

// The output comes in parts, so a sign-in link opens only after it stays the same for this long.
const LINK_SETTLED_MS = 600;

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
            <Spinner size="xs" className="text-primary" now />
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
  signInNext,
}: {
  providerId: string;
  running: boolean;
  onState: (login: HostLogin) => void;
  onLost: () => void;
  /** Start the sign-in after the install; null when the terminal ends here. */
  signInNext: () => Promise<HostLogin | null>;
}) {
  const next = React.useRef(signInNext);
  React.useEffect(() => {
    next.current = signInNext;
  });
  const size = React.useRef<[number, number] | null>(null);
  const io = React.useMemo<ShellIo>(
    () => ({
      read: async (since) => {
        const out = await readHostLoginOutput(providerId, since);
        if (out.kind !== "install" || out.status !== "done") return out;
        const login = await next.current();
        if (!login) return out;
        // The sign-in is a new shell with the default size, and its output starts at 0.
        if (size.current) void resizeHostLogin(providerId, ...size.current).catch(() => {});
        return { ...login, data: `${out.data}\r\n`, offset: 0 };
      },
      send: (data) => sendHostLogin(providerId, data),
      resize: (cols, rows) => {
        size.current = [cols, rows];
        return resizeHostLogin(providerId, cols, rows);
      },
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
 * Sign in to one provider in a real terminal drawn in the app. With the kind
 * `install` it installs the CLI first, and the sign-in follows with no click.
 * It runs when the user presses Enter on the first line, or at once with
 * `autoStart`. The page of a sign-in opens by itself, and only once.
 * Leaving the view stops a sign-in or install that still runs.
 */
export function HostLoginTerminal({
  provider,
  kind: firstKind = "login",
  autoStart = false,
  onInstalled,
  onReady,
}: {
  provider: HostCliProvider;
  kind?: Kind;
  /** The user already asked for this sign-in, so it needs no Enter. */
  autoStart?: boolean;
  /** The install finished; the sign-in goes on in this terminal. */
  onInstalled?: () => void;
  /** The provider is signed in, or it needs no sign-in after its install. */
  onReady?: () => void;
}) {
  const name = provider.label ?? provider.name;
  // The parent may see the CLI as installed while this terminal still works, so a start keeps its kind.
  const [startedKind, setStartedKind] = React.useState<Kind | null>(null);
  const kind = startedKind ?? firstKind;
  const text = TEXT[kind];
  const command = kind === "install" ? provider.install_command : provider.login_command;
  const [view, setView] = React.useState<View>({ kind: "idle" });
  // Each start gets a new terminal, so a retry starts on a clean screen.
  const [run, setRun] = React.useState(0);
  // The CLI says it is signed in although this attempt failed or was stopped.
  const [signedInAnyway, setSignedInAnyway] = React.useState(false);
  // The install ended well, and its sign-in did not start yet.
  const [installed, setInstalled] = React.useState(false);
  const startRef = React.useRef<HTMLButtonElement>(null);
  const running = view.kind === "login" && view.login.status === "running";

  // A stop or a closed view during the change from install to sign-in must not start the sign-in.
  const halted = React.useRef(false);

  const start = async () => {
    halted.current = false;
    setView({ kind: "starting" });
    setSignedInAnyway(false);
    setInstalled(false);
    setStartedKind(kind);
    const result = await startHostLogin(provider.id, kind).catch(() => ({
      refused: "start_failed",
    }));
    if (halted.current) {
      if (!("refused" in result)) void cancelHostLogin(provider.id).catch(() => {});
      return;
    }
    setRun((n) => n + 1);
    setView(
      "refused" in result
        ? { kind: "refused", reason: result.refused }
        : { kind: "login", login: result },
    );
  };

  const onState = React.useCallback((login: HostLogin) => {
    // A stop the user made, or a refused sign-in, wins over output that was still on its way.
    setView((current) =>
      current.kind === "login" && current.login.status === "running"
        ? { kind: "login", login }
        : current,
    );
  }, []);

  const onLost = React.useCallback(() => {
    setView((current) =>
      current.kind === "login" && current.login.status === "running"
        ? { kind: "login", login: { ...current.login, status: "failed", error: "lost" } }
        : current,
    );
  }, []);

  const signInNext = async (): Promise<HostLogin | null> => {
    if (halted.current) return null;
    setInstalled(true);
    onInstalled?.();
    const status = await getLoginStatus(provider.id).catch(() => null);
    if (halted.current || status?.signed_in || status?.ready) return null;
    const result = await startHostLogin(provider.id, "login").catch(() => ({
      refused: "start_failed",
    }));
    if (halted.current) {
      void cancelHostLogin(provider.id).catch(() => {});
      return null;
    }
    setStartedKind("login");
    if (!("refused" in result)) return result;
    setView({ kind: "refused", reason: result.refused });
    return null;
  };

  const stop = () => {
    halted.current = true;
    void cancelHostLogin(provider.id).catch(() => {});
    setView((current) =>
      current.kind === "login"
        ? { kind: "login", login: { ...current.login, status: "failed", error: "cancelled" } }
        : current,
    );
  };

  React.useEffect(() => {
    halted.current = false;
    return () => {
      halted.current = true;
    };
  }, []);

  // A sign-in left open would keep its shell running for up to five minutes.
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

  const autoStarted = React.useRef(false);
  React.useEffect(() => {
    if (!autoStart || autoStarted.current) return;
    autoStarted.current = true;
    if (view.kind === "idle") void start();
    // `start` is new each render, and only `autoStart` turning on may run it.
  }, [autoStart]);

  const login = view.kind === "login" ? view.login : null;

  // Most CLIs open the page themselves, and a second open would give a second tab.
  const page =
    login?.kind === "login" && login.status === "running" && !login.opens_page ? login.url : null;
  const openedRun = React.useRef<number | null>(null);
  React.useEffect(() => {
    if (!page || openedRun.current === run) return;
    const timer = window.setTimeout(() => {
      openedRun.current = run;
      window.open(page, "_blank", "noopener,noreferrer");
    }, LINK_SETTLED_MS);
    return () => window.clearTimeout(timer);
  }, [page, run]);

  // The sign-in can finish in the browser while its terminal ends badly, so the CLI has the last word.
  const loginFailed = kind === "login" && login?.status === "failed";
  React.useEffect(() => {
    if (!loginFailed) return;
    let active = true;
    getLoginStatus(provider.id).then(
      (status) => {
        if (active && status.signed_in) setSignedInAnyway(true);
      },
      () => {},
    );
    return () => {
      active = false;
    };
  }, [loginFailed, provider.id]);

  const failure = signedInAnyway
    ? null
    : view.kind === "refused"
      ? view.reason
      : login?.status === "failed"
        ? (login.error ?? "lost")
        : null;
  const failureKey =
    (kind === "install" ? INSTALL_ERROR_KEYS : LOGIN_ERROR_KEYS)[failure ?? ""] ?? text.failed;
  const done = login?.status === "done" || signedInAnyway;
  // Only an install works by itself: a sign-in waits for the user, so it has no time left.
  const installing = useWait({
    key: `cli-install:${provider.id}`,
    active: kind === "install" && !installed && (view.kind === "starting" || running),
    // A stop, an error and a refusal all end it with no install.
    failed: !installed,
  });
  // Callers pass a new arrow each render; firing on that change would loop once
  // onReady sets state. Fire only when the session is done.
  const onReadyRef = React.useRef(onReady);
  React.useEffect(() => {
    onReadyRef.current = onReady;
  });
  React.useEffect(() => {
    if (done) onReadyRef.current?.();
  }, [done]);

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

        {login && login.error !== "command_failed" && (
          <ShellView
            key={run}
            providerId={provider.id}
            running={running}
            onState={onState}
            onLost={onLost}
            signInNext={signInNext}
          />
        )}

        {kind === "install" && installed && running && (
          <Line tone="run">{msg(TEXT.login.starting)}</Line>
        )}

        {login?.status === "running" && login.url && (
          <Line tone="run">
            <TerminalPrompt
              aria-label={msg("localUsage.terminal.openPage")}
              onClick={() => {
                openedRun.current = run;
                if (login.needs_consent) agreeHostLogin(provider.id).then(onState, onLost);
                window.open(login.url ?? "", "_blank", "noopener,noreferrer");
              }}
            >
              {login.needs_consent
                ? msg("local_providers.login.open_address", { address: new URL(login.url).host })
                : msg("localUsage.terminal.browserWait")}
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

        {done && <Line tone="ok">{msg(text.done, { name })}</Line>}

        {failure && (
          <Line tone="err">
            <TerminalPrompt aria-label={msg("localUsage.setup.retry")} onClick={() => void start()}>
              {msg(failureKey, { name })}
              {failure === "command_failed" && login?.detail && (
                <>
                  {" "}
                  <bdi>{login.detail}</bdi>
                </>
              )}
            </TerminalPrompt>
          </Line>
        )}
      </div>
    </TerminalFrame>
  );
}
