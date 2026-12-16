"use client";

import { useEffect, useRef, useState, useSyncExternalStore, type KeyboardEvent, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";

import type { CliProvider } from "@/features/billing";
import { cliLabel } from "@/features/local-runtime";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CliLogo } from "@/shared/ui/cli-logo";
import { CopyButton } from "@/shared/ui/copy-button";
import { ArrowClockwise, ArrowSquareOut, CaretRight, Check, Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import {
  RUNNING_STEPS,
  SETUP_CLIS,
  loadLoginFolders,
  postCliLoginCode,
  readSetups,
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

type Tone = "run" | "ok" | "err" | "dim";

/** One output line: a glyph for its kind, then the text. New lines slide in; reduced motion only fades. */
function Line({ tone, children, live }: { tone: Tone; children: ReactNode; live?: boolean }) {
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
      <span aria-hidden="true" className="flex h-5 w-3.5 shrink-0 items-center justify-center">
        {tone === "run" ? (
          <Spinner size="xs" className="text-primary" />
        ) : tone === "ok" ? (
          <Check className="size-3.5" />
        ) : tone === "err" ? (
          <Warning className="size-3.5" />
        ) : (
          "·"
        )}
      </span>
      <span className="min-w-0 flex-1 break-words">{children}</span>
    </motion.div>
  );
}

/** The prompt that starts each command, as a shell shows it. */
function Prompt({ children }: { children: ReactNode }) {
  return (
    <div className="flex items-start gap-2 text-foreground">
      <span aria-hidden="true" className="w-3.5 shrink-0 text-center font-semibold text-primary">
        $
      </span>
      <span className="min-w-0 flex-1">{children}</span>
    </div>
  );
}

/** The paste-the-code line: a prompt with a caret, for Claude Code and Antigravity, whose page shows a code. */
function CodePrompt({ cli }: { cli: CliProvider }) {
  const codeRef = useRef<HTMLInputElement>(null);
  const [sent, setSent] = useState<"idle" | "sending" | "sent" | "failed">("idle");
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
          if (!input || !code) return;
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
        <Button type="submit" size="xs" variant="outline" className="font-sans" disabled={sent === "sending"}>
          {msg("localUsage.setup.sendCode")}
        </Button>
      </form>
      {sent === "sending" && <Line tone="run">{msg("localUsage.terminal.sendingCode")}</Line>}
      {sent === "sent" && <Line tone="ok">{msg("localUsage.setup.codeSent")}</Line>}
      {sent === "failed" && <Line tone="err">{msg("localUsage.setup.codeFailed")}</Line>}
    </>
  );
}

/** The output of one CLI's setup, line by line, as each real step starts and ends. */
function SetupLog({ cli, setup, reading }: { cli: CliProvider; setup: CliSetup; reading: boolean }) {
  const name = cliLabel(cli);
  const { step } = setup;
  return (
    <div data-cli={cli} className="flex flex-col gap-0.5">
      {/* A shell command, so it stays in English in every locale. */}
      <Prompt>
        {`connect `}
        <span className="text-primary">{cli}</span>
      </Prompt>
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
          <Line tone="dim">
            <span className="flex flex-wrap items-center gap-x-2">
              <a
                href={setup.url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 font-medium text-primary underline-offset-2 hover:underline"
              >
                {msg("localUsage.signInLink")}
                <ArrowSquareOut className="size-3.5" aria-hidden="true" />
              </a>
              <span className="min-w-0 max-w-full truncate text-muted-foreground/70">{setup.url}</span>
              <CopyButton
                text={setup.url}
                ariaLabel={msg("localUsage.terminal.copyLink")}
                copiedAriaLabel={msg("localUsage.terminal.copied")}
                size="icon-xs"
                className="-my-1"
              />
            </span>
          </Line>
          {setup.userCode && (
            <Line tone="dim">
              <span className="flex flex-wrap items-center gap-2">
                {msg("localUsage.setup.userCode")}
                <code className="rounded-md border border-primary/30 bg-primary/10 px-2 py-0.5 text-sm font-semibold tracking-[0.2em] text-foreground">
                  {setup.userCode}
                </code>
                <CopyButton
                  text={setup.userCode}
                  ariaLabel={msg("localUsage.terminal.copyCode")}
                  copiedAriaLabel={msg("localUsage.terminal.copied")}
                  size="icon-xs"
                  className="-my-1"
                />
              </span>
            </Line>
          )}
          {cli !== "codex" && <CodePrompt key={setup.url} cli={cli} />}
          <Line tone="run" live>
            {msg("localUsage.terminal.browserWait")}
          </Line>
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
          <Line tone="err">{msg(ERROR_KEYS[setup.error ?? "sign_in"], { cli: name })}</Line>
          <div className="ps-5.5 pt-1">
            <Button size="xs" variant="outline" className="font-sans" onClick={() => void setUpClis([cli])}>
              <ArrowClockwise className="size-3.5" aria-hidden="true" />
              {msg("localUsage.setup.retry")}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}

/** The CLI menu: arrows move, Enter or a click connects, as a terminal picker does. */
function CliMenu({
  clis,
  setups,
  onPick,
}: {
  clis: readonly CliProvider[];
  setups: Readonly<Record<CliProvider, CliSetup>>;
  onPick: (cli: CliProvider) => void;
}) {
  // Until the user moves, the first CLI that is not signed in leads, also once the folder reads arrive.
  const [moved, setActive] = useState<number | null>(null);
  const active = moved ?? Math.max(0, clis.findIndex((cli) => !setupSignedIn(setups[cli])));
  const pickable = (cli: CliProvider) => !setupSignedIn(setups[cli]) && !RUNNING_STEPS.has(setups[cli].step);
  const onKeyDown = (event: KeyboardEvent<HTMLUListElement>) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      setActive((active + delta + clis.length) % clis.length);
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
              onMouseEnter={() => setActive(index)}
              onClick={() => {
                setActive(index);
                if (pickable(cli)) onPick(cli);
              }}
              className={cn(
                "relative flex cursor-pointer items-center gap-2 rounded-md px-1 py-1 transition-colors duration-150",
                current && "bg-primary/10",
                !pickable(cli) && "cursor-default",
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
                {msg(setupStatusKey(setup))}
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
 * sign-in. With several CLIs it opens on a menu; with one it offers that
 * CLI's connect line. The backend has no way to stop a running sign-in, so
 * there is no cancel; the sign-in ends on its own when its time runs out.
 */
export function CliTerminal({
  clis = SETUP_CLIS,
  reading = false,
  onPick,
  onSkip,
  skipLabel,
  onDone,
  locked = false,
  className,
}: {
  clis?: readonly CliProvider[];
  /** A CLI just signed in and its usage read is still out. */
  reading?: boolean;
  /** The user picked a CLI to connect. */
  onPick?: (cli: CliProvider) => void;
  /** Leave without a connect; absent hides the button. */
  onSkip?: () => void;
  skipLabel?: string;
  /** Leave after a CLI signed in; absent hides the button. */
  onDone?: () => void;
  /** A sign-out of the CLI still runs, so no connect may start. */
  locked?: boolean;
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
  const busy = clis.some((cli) => RUNNING_STEPS.has(setups[cli].step));
  const anyDone = clis.some((cli) => setups[cli].step === "done");
  const pick = (cli: CliProvider) => {
    onPick?.(cli);
    void setUpClis([cli]);
  };
  const logs = clis.filter((cli) => setups[cli].step !== "idle");

  return (
    <div className={cn("flex flex-col gap-3", className)}>
      <section
        aria-label={msg("localUsage.terminal.label")}
        className="overflow-hidden rounded-xl border border-border bg-[color-mix(in_oklab,var(--muted)_55%,var(--background))] shadow-[inset_0_1px_0_color-mix(in_oklab,var(--foreground)_4%,transparent)]"
      >
        <div className="flex items-center gap-2 border-b border-border/70 px-3 py-2">
          <span aria-hidden="true" className="flex gap-1.5">
            {[0, 1, 2].map((dot) => (
              <span key={dot} className="size-2.5 rounded-full bg-foreground/15" />
            ))}
          </span>
          <span dir="ltr" className="flex-1 truncate text-center font-mono text-[11px] text-muted-foreground">
            {single ? `connect ${single}` : "connect"}
          </span>
          <span className="flex size-4 items-center justify-center text-primary">
            {busy && <Spinner size="xs" />}
          </span>
        </div>
        <motion.div
          layout={!reduce}
          transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
          dir="ltr"
          className="flex flex-col gap-3 px-3.5 py-3 text-start font-mono text-[12.5px] leading-5"
        >
          {single === null && <CliMenu clis={clis} setups={setups} onPick={pick} />}
          {single !== null && setups[single].step === "idle" && <ConnectLine cli={single} setup={setups[single]} locked={locked} onPick={pick} />}
          {logs.map((cli) => (
            <div key={cli} className="animate-in fade-in duration-150 motion-reduce:animate-none">
              <SetupLog cli={cli} setup={setups[cli]} reading={reading} />
            </div>
          ))}
        </motion.div>
      </section>
      {/* After a sign-in, "Done" is the one way out: a skip next to it would offer the remote models again. */}
      {((onSkip && !anyDone) || (onDone && anyDone)) && (
        <div className="flex items-center justify-end gap-2">
          {onSkip && !anyDone && (
            <Button size="sm" variant="ghost" onClick={onSkip}>
              {skipLabel ?? msg("localUsage.setup.skip")}
            </Button>
          )}
          {onDone && anyDone && (
            <Button size="sm" disabled={busy} onClick={onDone}>
              {msg("localUsage.terminal.done")}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** One CLI that is not connected: what the folder says, and the prompt that connects it. */
function ConnectLine({
  cli,
  setup,
  locked,
  onPick,
}: {
  cli: CliProvider;
  setup: CliSetup;
  locked: boolean;
  onPick: (cli: CliProvider) => void;
}) {
  const name = cliLabel(cli);
  if (setup.folder === null) return <Line tone="run">{msg("localUsage.terminal.checking", { cli: name })}</Line>;
  return (
    <div className="flex flex-col gap-1.5">
      <Line tone={setup.folder === "error" ? "err" : "dim"}>
        {setup.folder === "not_installed"
          ? msg("localUsage.terminal.notInstalled", { cli: name })
          : setup.folder === "error"
            ? msg("localUsage.setup.error.check", { cli: name })
            : msg("localUsage.signedOut", { cli: name })}
      </Line>
      <button
        type="button"
        disabled={locked}
        onClick={() => onPick(cli)}
        className="group/connect flex w-fit items-center gap-2 rounded-md px-1 py-1 text-foreground transition-colors hover:bg-primary/10 focus-visible:bg-primary/10 focus-visible:outline-none disabled:pointer-events-none disabled:opacity-50"
      >
        <CaretRight aria-hidden="true" className="size-3.5 text-primary" />
        <span>{msg(setup.folder === "error" ? "localUsage.setup.retry" : "localUsage.terminal.connect", { cli: name })}</span>
        <span
          aria-hidden="true"
          className="inline-block h-4 w-2 animate-pulse bg-primary/80 motion-reduce:animate-none"
        />
      </button>
    </div>
  );
}
