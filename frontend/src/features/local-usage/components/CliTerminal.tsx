"use client";

import { useEffect, useRef, useState, useSyncExternalStore, type KeyboardEvent, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";

import type { CliProvider } from "@/features/billing";
import { cliLabel } from "@/features/local-runtime";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CliLogo } from "@/shared/ui/cli-logo";
import { CopyButton } from "@/shared/ui/copy-button";
import { AccountInfo } from "./AccountInfo";
import {
  ArrowClockwise,
  ArrowSquareOut,
  CaretRight,
  Check,
  SignIn,
  Warning,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import {
  RUNNING_STEPS,
  SETUP_CLIS,
  autoConnectHeld,
  cancelSetup,
  holdAutoConnect,
  loadLoginFolders,
  postCliLoginCode,
  readSetups,
  useLocalCliUsage,
  setUpClis,
  subscribeSetups,
  type CliSetup,
  type SetupError,
} from "../hooks/use-local-cli-usage";

const STEP_KEYS: Partial<Record<CliSetup["step"], MessageKey>> = {
  waiting: "localUsage.setup.step.waiting",
  checking: "localUsage.setup.status.checking",
  installing: "localUsage.setup.step.installing",
  signing_in: "localUsage.setup.step.signing_in",
  done: "localUsage.setup.status.signed_in",
  failed: "localUsage.setup.step.failed",
};

const FOLDER_KEYS: Record<NonNullable<CliSetup["folder"]>, MessageKey> = {
  not_installed: "localUsage.setup.status.not_installed",
  signed_out: "localUsage.setup.status.signed_out",
  signed_in: "localUsage.setup.status.signed_in",
  signing_in: "localUsage.setup.step.signing_in",
  error: "localUsage.setup.status.error",
};

const ERROR_KEYS: Record<SetupError, MessageKey> = {
  check: "localUsage.setup.error.check",
  install: "localUsage.setup.error.install",
  sign_in: "localUsage.setup.error.sign_in",
  timeout: "localUsage.setup.error.timeout",
};

/** The short state of one CLI: its running step, else its last folder read. */
export function setupStatusKey(setup: CliSetup): MessageKey {
  return STEP_KEYS[setup.step] ?? (setup.folder ? FOLDER_KEYS[setup.folder] : "localUsage.setup.status.checking");
}

/** Whether the CLI is signed in, by its setup or its last folder read. */
export function setupSignedIn(setup: CliSetup): boolean {
  return setup.step === "done" || (setup.step === "idle" && setup.folder === "signed_in");
}

// The pages the user opened, kept across remounts while the sign-in runs.
const openedPages = new Set<string>();

/** Forget the opened sign-in pages, so a test starts as a new app. */
export function resetOpenedPagesForTests(): void {
  openedPages.clear();
}

/** The coding CLIs whose binary is on this Mac, as the Mac app reports them; none in a browser. */
function useClisOnHost(): readonly string[] {
  const [found, setFound] = useState<readonly string[]>([]);
  useEffect(() => {
    void window.skynetDesktop?.clisOnHost?.().then(setFound, () => {});
  }, []);
  return found;
}

type Tone = "run" | "ok" | "err" | "dim";

/**
 * A terminal action is a bare glyph with a tooltip: no frame on hover or focus.
 * Color and a small spring in scale show hover, focus and press, so the glyph
 * answers at once without a box around it.
 */
const ACTION_CLASS =
  "size-6 text-muted-foreground duration-150 ease-[cubic-bezier(0.16,1,0.3,1)] hover:scale-110 hover:bg-transparent hover:text-foreground focus-visible:scale-110 focus-visible:border-transparent focus-visible:text-primary focus-visible:ring-0 active:scale-90 active:duration-75 dark:hover:bg-transparent [&_svg]:transition-transform [&_svg]:duration-200 [&_svg]:ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:[&_svg]:transition-none";

/** Hover accents for single glyphs: the open arrow points out, the retry arrow turns. */
const OPEN_GLYPH =
  "group-hover/action:translate-x-px group-hover/action:-translate-y-px rtl:group-hover/action:-translate-x-px motion-reduce:transform-none";
const RETRY_GLYPH = "group-hover/action:rotate-45 motion-reduce:transform-none";

/** Everything in the terminal that the arrows can stop on. */
const STOPS = '[role="listbox"], input, [data-terminal-action]:not(:disabled)';

/** Move between the terminal's stops with the arrows; Enter runs the focused one natively. */
function moveFocus(event: KeyboardEvent<HTMLElement>) {
  if (event.defaultPrevented) return;
  const vertical = event.key === "ArrowDown" || event.key === "ArrowUp";
  const horizontal = event.key === "ArrowRight" || event.key === "ArrowLeft";
  if (!vertical && !horizontal) return;
  const stops = [...event.currentTarget.querySelectorAll<HTMLElement>(STOPS)];
  const index = stops.indexOf(event.target as HTMLElement);
  if (index < 0) return;
  const input = event.target as HTMLInputElement;
  // Left and right belong to the text while there is text to move through.
  if (horizontal && input.tagName === "INPUT" && input.value) return;
  event.preventDefault();
  const delta = event.key === "ArrowDown" || event.key === "ArrowRight" ? 1 : -1;
  stops[(index + delta + stops.length) % stops.length]?.focus();
}

/** One output line: a glyph for its kind, then the text. New lines slide in; reduced motion only fades. */
function Line({
  tone,
  children,
  live,
  title,
  actions,
}: {
  tone: Tone;
  children: ReactNode;
  live?: boolean;
  /** The full text of a line that truncates. */
  title?: string;
  /** Icon buttons at the end of the line; with them the text stays on one line. */
  actions?: ReactNode;
}) {
  const reduce = useReducedMotion();
  return (
    <motion.div
      layout={reduce ? false : "position"}
      initial={reduce ? { opacity: 0 } : { opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.18, ease: "easeOut" }}
      className={cn(
        "flex items-start gap-2",
        tone === "ok" && "text-[var(--success)]",
        tone === "err" && "text-destructive",
        (tone === "dim" || tone === "run") && "text-muted-foreground",
      )}
      role={tone === "err" ? "alert" : undefined}
      aria-live={live ? "polite" : undefined}
    >
      {tone !== "dim" && (
        <span aria-hidden="true" className="flex h-5 w-3.5 shrink-0 items-center justify-center">
          {tone === "run" ? (
            <Spinner size="xs" className="text-primary" />
          ) : tone === "ok" ? (
            <Check className="size-3.5" />
          ) : (
            <Warning className="size-3.5" />
          )}
        </span>
      )}
      <span title={title} className={cn("min-w-0 flex-1", actions ? "truncate" : "break-words")}>
        {children}
      </span>
      {actions && <span className="-my-0.5 flex shrink-0 items-center gap-1">{actions}</span>}
    </motion.div>
  );
}

type CodeState = "idle" | "sending" | "sent" | "failed";

/** The paste-the-code line: a prompt with a caret, for Claude Code and Antigravity, whose page shows a code. */
function CodePrompt({
  cli,
  sent,
  setSent,
}: {
  cli: CliProvider;
  sent: CodeState;
  setSent: (sent: CodeState) => void;
}) {
  const codeRef = useRef<HTMLInputElement>(null);
  const send = async (code: string) => {
    setSent("sending");
    setSent((await postCliLoginCode(cli, code)) ? "sent" : "failed");
  };
  return (
    <>
      <form
        className="group/code flex items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          const input = codeRef.current;
          const code = input?.value.trim();
          if (!input || !code || sent === "sending") return;
          // The code is one use; the page does not keep it after it goes.
          input.value = "";
          void send(code);
        }}
      >
        <span aria-hidden="true" className="w-3.5 shrink-0 text-center font-semibold text-primary">
          ›
        </span>
        <label className="flex min-w-0 flex-1 items-center gap-2">
          <span className="shrink-0 text-muted-foreground">{msg("localUsage.setup.codePlaceholder")}:</span>
          <input
            ref={codeRef}
            required
            aria-label={msg("localUsage.setup.codePlaceholder")}
            autoComplete="off"
            spellCheck={false}
            className="min-w-0 flex-1 border-0 bg-transparent p-0 font-mono text-foreground caret-primary outline-none placeholder:text-muted-foreground/60"
            placeholder="_"
          />
        </label>
      </form>
      {sent === "sending" && <Line tone="run">{msg("localUsage.terminal.sendingCode")}</Line>}
      {sent === "failed" && <Line tone="err">{msg("localUsage.setup.codeFailed")}</Line>}
    </>
  );
}

/** The output of one CLI's setup, line by line, as each real step starts and ends. */
function SetupLog({ cli, setup, reading }: { cli: CliProvider; setup: CliSetup; reading: boolean }) {
  const name = cliLabel(cli);
  const { step } = setup;
  // Codex has one fixed page URL, so its device code is what tells one attempt from the next.
  const page = step === "signing_in" && (cli !== "codex" || setup.userCode) ? setup.url : null;
  const attempt = page && `${page} ${setup.userCode ?? ""}`;
  // The code belongs to one sign-in page, so a new page starts from idle.
  const [code, setCode] = useState<{ url: string | null; sent: CodeState }>({ url: null, sent: "idle" });
  const sent = code.url === setup.url ? code.sent : "idle";
  const [, setOpenCount] = useState(0);
  const opened = !!attempt && openedPages.has(attempt);
  // The page opens only on the user's Enter or click, never on its own.
  const openPage = (event: { currentTarget: HTMLElement }) => {
    if (!page || !attempt) return;
    openedPages.add(attempt);
    window.open(page, "_blank", "noopener,noreferrer");
    setOpenCount((n) => n + 1);
    event.currentTarget
      .closest("[data-cli]")
      ?.querySelector<HTMLElement>("input")
      ?.focus({ preventScroll: true });
  };
  return (
    <div data-cli={cli} className="flex flex-col gap-0.5">
      {step === "waiting" && <Line tone="dim">{msg("localUsage.terminal.waiting")}</Line>}
      {step === "checking" && <Line tone="run">{msg("localUsage.terminal.checking", { cli: name })}</Line>}
      {step === "installing" && <Line tone="run">{msg("localUsage.setup.installHint", { cli: name })}</Line>}
      {/* The setup keeps the first folder read until it ends, so "not_installed" here means it installed the CLI. */}
      {step === "signing_in" && setup.folder === "not_installed" && (
        <Line tone="ok">{msg("localUsage.terminal.installed", { cli: name })}</Line>
      )}
      {step === "signing_in" && !setup.url && <Line tone="run">{msg("localUsage.terminal.starting")}</Line>}
      {step === "signing_in" && setup.url && (
        <>
          <Line
            tone="dim"
            actions={
              page && (
                <Button
                  size="icon-xs"
                  variant="ghost"
                  className={`group/action ${ACTION_CLASS}`}
                  data-terminal-action
                  data-terminal-first={opened ? undefined : ""}
                  aria-label={msg("localUsage.terminal.openPage")}
                  onClick={openPage}
                >
                  <ArrowSquareOut className={`size-3.5 ${OPEN_GLYPH}`} aria-hidden="true" />
                </Button>
              )
            }
          >
            {msg(opened ? "localUsage.terminal.pageOpened" : "localUsage.terminal.pressEnter")}
          </Line>
          {setup.userCode && (
            <Line
              tone="dim"
              actions={
                <CopyButton
                  text={setup.userCode}
                  ariaLabel={msg("localUsage.terminal.copyCode")}
                  copiedAriaLabel={msg("localUsage.terminal.copied")}
                  size="icon-xs"
                  className={ACTION_CLASS}
                  data-terminal-action
                  autoTooltip
                />
              }
            >
              {msg("localUsage.setup.userCode")}{" "}
              <code className="rounded-md border border-primary/30 bg-primary/10 px-2 py-0.5 text-sm font-semibold tracking-[0.2em] text-foreground">
                {setup.userCode}
              </code>
            </Line>
          )}
          {cli !== "codex" && <CodePrompt key={setup.url} cli={cli} sent={sent} setSent={(next) => setCode({ url: setup.url, sent: next })} />}
          {sent !== "sending" && (
            <Line tone="run" live>
              {sent === "sent" ? msg("localUsage.terminal.finishing", { cli: name }) : msg("localUsage.terminal.browserWait")}
            </Line>
          )}
        </>
      )}
      {step === "done" && (
        <Line tone="ok" live>
          {msg("localUsage.terminal.signedIn", { cli: name })}
        </Line>
      )}
      {step === "done" && reading && <Line tone="run">{msg("localUsage.terminal.reading", { cli: name })}</Line>}
      {step === "failed" && (
        <>
          <Line
            tone="err"
            title={msg(ERROR_KEYS[setup.error ?? "sign_in"], { cli: name })}
            actions={
              <Button
                size="icon-xs"
                variant="ghost"
                className={`group/action ${ACTION_CLASS}`}
                data-terminal-action
                aria-label={msg("localUsage.setup.retry")}
                onClick={() => void setUpClis([cli])}
              >
                <ArrowClockwise className={`size-3.5 ${RETRY_GLYPH}`} aria-hidden="true" />
              </Button>
            }
          >
            {msg(ERROR_KEYS[setup.error ?? "sign_in"], { cli: name })}
          </Line>
        </>
      )}
    </div>
  );
}

/** Whether focus sits in a text field, which the terminal must not take keys from. */
function typingElsewhere(): boolean {
  const focused = document.activeElement;
  return focused instanceof HTMLElement && (focused.isContentEditable || focused.matches("input, textarea, select"));
}

/** The CLI menu: arrows move and Enter connects, as a terminal picker does. It does not react to the mouse. */
function CliMenu({
  clis,
  setups,
  onHost,
  onPick,
}: {
  clis: readonly CliProvider[];
  onHost: readonly string[];
  setups: Readonly<Record<CliProvider, CliSetup>>;
  onPick: (cli: CliProvider) => void;
}) {
  // Until the user moves, the first CLI that is not signed in leads, also once the folder reads arrive.
  const [moved, setActive] = useState<number | null>(null);
  const report = useLocalCliUsage();
  const open = clis.flatMap((cli, index) => (setupSignedIn(setups[cli]) ? [] : [index]));
  const active = moved !== null && open.includes(moved) ? moved : (open[0] ?? 0);
  const pickable = (cli: CliProvider) => !setupSignedIn(setups[cli]) && !RUNNING_STEPS.has(setups[cli].step);
  const onKeyDown = (event: KeyboardEvent<HTMLUListElement>) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      // The arrows stop only on a CLI that can still connect.
      setActive(open[(open.indexOf(active) + delta + open.length) % open.length] ?? active);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      const cli = clis[active];
      if (cli && pickable(cli)) onPick(cli);
    }
  };
  return (
    <div className="flex flex-col gap-1">
      <div className="flex flex-wrap items-baseline gap-x-3 text-foreground">
        <span>
          <span aria-hidden="true" className="me-2 text-primary">
            ?
          </span>
          <span id="cli-terminal-ask">{msg("localUsage.terminal.ask")}</span>
        </span>
        <span className="text-xs text-muted-foreground/80">{msg("localUsage.terminal.keys")}</span>
      </div>
      <ul
        role="listbox"
        tabIndex={0}
        aria-labelledby="cli-terminal-ask"
        aria-activedescendant={`cli-terminal-${clis[active]}`}
        onKeyDown={onKeyDown}
        className="flex flex-col rounded-md outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
      >
        {clis.map((cli, index) => {
          const setup = setups[cli];
          const current = index === active;
          const signedIn = setupSignedIn(setup);
          return (
            <li
              key={cli}
              id={`cli-terminal-${cli}`}
              role="option"
              aria-selected={current}
              aria-disabled={!pickable(cli)}
              className={cn(
                "relative flex items-center gap-2 rounded-md px-1 py-1 transition-colors duration-150",
                current && "bg-primary/10",
              )}
            >
              <CaretRight
                aria-hidden="true"
                className={cn(
                  "size-3.5 shrink-0 text-primary transition-opacity duration-150",
                  current ? "opacity-100" : "opacity-0",
                )}
              />
              <CliLogo cli={cli} size={14} />
              <span className={cn("min-w-0 flex-1 truncate", current ? "text-foreground" : "text-foreground/80")}>
                {cliLabel(cli)}
              </span>
              <span
                aria-live="polite"
                data-status
                className={cn(
                  "flex shrink-0 items-center gap-1.5 text-xs",
                  signedIn
                    ? "text-[var(--success)]"
                    : setup.step === "failed"
                      ? "text-destructive"
                      : "text-muted-foreground",
                )}
              >
                {RUNNING_STEPS.has(setup.step) && setup.step !== "waiting" && <Spinner size="xs" />}
                {signedIn && <Check className="size-3.5" aria-hidden="true" />}
                {msg(
                  setup.step === "idle" && setup.folder === "not_installed" && onHost.includes(cli)
                    ? "localUsage.terminal.foundOnMac"
                    : setupStatusKey(setup),
                )}
                {signedIn && (
                  <AccountInfo cli={cli} account={report.report?.clis.find((entry) => entry.cli === cli)?.quota.account ?? null} />
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/**
 * Connect the user's coding CLIs in a terminal drawn in the app: one view for
 * the first-start question, the setup tour and Settings > Usage. Every line
 * comes from the setup store, so the output follows the real install and
 * sign-in. With several CLIs it opens on a menu, which gives way to the CLI
 * the user picked; with one it offers that CLI's connect line.
 */
export function CliTerminal({
  clis = SETUP_CLIS,
  reading = false,
  onPick,
  locked = false,
  autoConnect = false,
  className,
}: {
  clis?: readonly CliProvider[];
  /** A CLI just signed in and its usage read is still out. */
  reading?: boolean;
  /** The user picked a CLI to connect. */
  onPick?: (cli: CliProvider) => void;
  /** A sign-out of the CLI still runs, so no connect may start. */
  locked?: boolean;
  /** Start the sign-in of the first installed, signed-out CLI at once, one time per app session. */
  autoConnect?: boolean;
  className?: string;
}) {
  const reduce = useReducedMotion();
  const setups = useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  const unread = clis.some((cli) => setups[cli].folder === null && setups[cli].step === "idle");
  useEffect(() => {
    // Each read can start a helper VM, so only a view with an unread CLI reads.
    if (unread) void loadLoginFolders();
  }, []);
  const single = clis.length === 1 ? (clis[0] ?? null) : null;
  const onHost = useClisOnHost();
  const pick = (cli: CliProvider) => {
    onPick?.(cli);
    // In one CLI's tab the user left any other CLI's browser sign-in, which would hold this setup for minutes.
    if (single !== null) SETUP_CLIS.filter((other) => other !== cli).forEach((other) => void cancelSetup(other));
    void setUpClis([cli]);
  };
  const logs = clis.filter((cli) => setups[cli].step !== "idle");
  // A connected CLI keeps its menu row; only its output drops. With none left to connect, the output says so.
  const open = clis.filter((cli) => !setupSignedIn(setups[cli]));
  const shownLogs = logs.filter((cli) => single !== null || open.length === 0 || setups[cli].step !== "done");
  // While one CLI sets up, only that CLI shows; Escape leaves its sign-in and brings the menu back.
  const chosen =
    single === null
      ? (clis.find((cli) => RUNNING_STEPS.has(setups[cli].step) && setups[cli].step !== "waiting") ??
        clis.find((cli) => setups[cli].step === "waiting") ??
        null)
      : null;
  const leavable = chosen !== null && setups[chosen].step === "signing_in" ? chosen : null;
  useEffect(() => {
    if (leavable === null) return;
    // On the window, in capture: a dialog around the terminal closes on Escape from a document listener.
    const onKey = (event: globalThis.KeyboardEvent) => {
      const focused = document.activeElement;
      if (event.key !== "Escape") return;
      // Anywhere in the dialog around the terminal counts, or Escape would close that dialog instead.
      const scope = terminalRef.current?.closest('[role="dialog"]') ?? terminalRef.current;
      if (focused !== document.body && !scope?.contains(focused)) return;
      event.preventDefault();
      event.stopPropagation();
      void cancelSetup(leavable);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [leavable]);
  const terminalRef = useRef<HTMLElement>(null);
  // An install changes the user's computer, so a CLI that is not installed waits for Enter. A single CLI
  // that shows here although its folder says signed in has a sign-in its usage read refused.
  // A setup of any CLI, also one in another tab, would hold this sign-in in the queue.
  const autoTarget =
    !autoConnect || locked || unread || logs.length > 0 || SETUP_CLIS.some((cli) => RUNNING_STEPS.has(setups[cli].step))
      ? null
      : (clis.find(
          (cli) =>
            !autoConnectHeld(cli) && (setups[cli].folder === "signed_out" || (cli === single && setups[cli].folder === "signed_in")),
        ) ?? null);
  useEffect(() => {
    if (autoTarget === null) return;
    holdAutoConnect(autoTarget);
    pick(autoTarget);
  }, [autoTarget]);
  const view = clis.map((cli) => `${setups[cli].step}:${setups[cli].folder}:${setups[cli].url ?? ""}`).join("|");
  useEffect(() => {
    const terminal = terminalRef.current;
    // The terminal is keyboard-only, so it takes the keys at once, but never from a text field.
    if (!terminal || typingElsewhere() || terminal.contains(document.activeElement)) return;
    const stops = [...terminal.querySelectorAll<HTMLElement>(STOPS)];
    (
      stops.find((stop) => stop.hasAttribute("data-terminal-first")) ??
      stops.find((stop) => stop.tagName === "INPUT") ??
      stops[0]
    )?.focus({
      preventScroll: true,
    });
  }, [view, locked]);

  return (
    <div className={className}>
      <section
        ref={terminalRef}
        onKeyDown={moveFocus}
        data-cli-terminal
        aria-label={msg("localUsage.terminal.label")}
        data-cli={single}
        className="overflow-hidden rounded-xl border border-border bg-[color-mix(in_oklab,var(--muted)_55%,var(--background))]"
      >
        <motion.div
          layout={!reduce}
          transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
          dir="ltr"
          className="flex flex-col gap-3 px-3.5 py-3 text-start font-mono text-[12.5px] leading-5"
        >
          {single === null && chosen === null && open.length > 0 && <CliMenu clis={clis} setups={setups} onHost={onHost} onPick={pick} />}
          {chosen !== null && (
            <div className="flex items-center gap-2 text-foreground">
              <CliLogo cli={chosen} size={14} />
              <span className="min-w-0 flex-1 truncate">{cliLabel(chosen)}</span>
              {leavable !== null && (
                <span className="flex shrink-0 items-center gap-1.5 text-[11px] text-muted-foreground/70">
                  <kbd className="rounded border border-border px-1 font-mono leading-4 text-muted-foreground">{"esc"}</kbd>
                  {msg("localUsage.terminal.back")}
                </span>
              )}
            </div>
          )}
          {single !== null && setups[single].step === "idle" && <ConnectLine cli={single} setup={setups[single]} onHost={onHost.includes(single)} locked={locked} onPick={pick} />}
          {shownLogs
            .filter((cli) => chosen === null || cli === chosen)
            .map((cli) => (
            <div key={cli} className="animate-in fade-in duration-150 motion-reduce:animate-none">
              <SetupLog cli={cli} setup={setups[cli]} reading={reading} />
            </div>
          ))}
        </motion.div>
      </section>
    </div>
  );
}

/** One CLI that is not connected: what the folder says, and the prompt that connects it. */
function ConnectLine({
  cli,
  setup,
  onHost,
  locked,
  onPick,
}: {
  cli: CliProvider;
  setup: CliSetup;
  onHost: boolean;
  locked: boolean;
  onPick: (cli: CliProvider) => void;
}) {
  const name = cliLabel(cli);
  if (setup.folder === null) return <Line tone="run">{msg("localUsage.terminal.checking", { cli: name })}</Line>;
  const text =
    setup.folder === "not_installed"
      ? msg(onHost ? "localUsage.terminal.foundNotConnected" : "localUsage.terminal.notInstalled", { cli: name })
      : setup.folder === "error"
        ? msg("localUsage.setup.error.check", { cli: name })
        : msg("localUsage.signedOut", { cli: name });
  const failed = setup.folder === "error";
  const Icon = failed ? ArrowClockwise : SignIn;
  return (
    <Line
      tone={failed ? "err" : "dim"}
      title={text}
      actions={
        <Button
          size="icon-xs"
          variant="ghost"
          className={`group/action ${ACTION_CLASS}`}
          data-terminal-action
          disabled={locked}
          aria-label={msg(failed ? "localUsage.setup.retry" : "localUsage.terminal.connect", { cli: name })}
          onClick={() => onPick(cli)}
        >
          <Icon className={`size-3.5 ${failed ? RETRY_GLYPH : OPEN_GLYPH}`} aria-hidden="true" />
        </Button>
      }
    >
      {text}
    </Line>
  );
}
