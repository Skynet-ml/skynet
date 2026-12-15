"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import type { CliProvider } from "@/features/billing";
import { cliLabel } from "@/features/local-runtime";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { CliLogo } from "@/shared/ui/cli-logo";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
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

function statusKey(setup: CliSetup): MessageKey {
  return STEP_KEYS[setup.step] ?? (setup.folder ? FOLDER_KEYS[setup.folder] : "localUsage.setup.status.checking");
}

/** The action a Settings row offers: add a CLI that is not in its folder, sign in a signed-out one, or try again. */
function rowAction(setup: CliSetup): MessageKey | null {
  if (RUNNING_STEPS.has(setup.step) || setup.step === "done") return null;
  if (setup.step === "failed" || setup.folder === "error") return "localUsage.setup.retry";
  if (setup.folder === "not_installed") return "localUsage.setup.add";
  if (setup.folder === "signed_out") return "localUsage.setup.signIn";
  return null;
}

/** The sign-in page link, Codex's device code, or the box for the code that the vendor's page shows. */
function SignInDetails({ cli, setup }: { cli: CliProvider; setup: CliSetup }) {
  const codeRef = useRef<HTMLInputElement>(null);
  const [sent, setSent] = useState<"idle" | "sending" | "sent" | "failed">("idle");
  const send = async (code: string) => {
    setSent("sending");
    setSent((await postCliLoginCode(cli, code)) ? "sent" : "failed");
  };
  return (
    <div className="flex flex-col gap-2 ps-7 text-xs text-muted-foreground">
      {setup.url && (
        <a href={setup.url} target="_blank" rel="noreferrer" className="w-fit text-primary underline underline-offset-2">
          {msg("localUsage.signInLink")}
        </a>
      )}
      {setup.userCode && (
        <p>
          {msg("localUsage.setup.userCode")}{" "}
          <code dir="ltr" className="rounded bg-muted px-1.5 py-0.5 font-mono text-foreground">
            {setup.userCode}
          </code>
        </p>
      )}
      {cli !== "codex" && setup.url && (
        <form
          className="flex items-center gap-2"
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
          <Input
            ref={codeRef}
            required
            placeholder={msg("localUsage.setup.codePlaceholder")}
            aria-label={msg("localUsage.setup.codePlaceholder")}
            dir="ltr"
            autoComplete="off"
            spellCheck={false}
            className="h-8 text-xs"
          />
          <Button type="submit" size="sm" variant="outline" disabled={sent === "sending"}>
            {msg("localUsage.setup.sendCode")}
          </Button>
        </form>
      )}
      {sent === "sent" && <p>{msg("localUsage.setup.codeSent")}</p>}
      {sent === "failed" && <p className="text-destructive">{msg("localUsage.setup.codeFailed")}</p>}
    </div>
  );
}

/**
 * Add and sign in the user's coding CLIs, so runs use their own subscriptions.
 * The tour card ("tour") starts with all three CLIs checked, so the user
 * unticks the ones they do not use, then sets up the checked ones one after
 * the other; Skip moves on and stores nothing.
 * Settings ("settings") lists the three CLIs with their state and one action each.
 */
export function SubscriptionsSetup({ variant, onSkip }: { variant: "tour" | "settings"; onSkip?: () => void }) {
  const setups = useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  const [picked, setPicked] = useState<ReadonlySet<CliProvider>>(() => new Set(SETUP_CLIS));

  useEffect(() => {
    void loadLoginFolders();
  }, []);

  const busy = SETUP_CLIS.some((cli) => RUNNING_STEPS.has(setups[cli].step));
  const toggle = (cli: CliProvider, on: boolean) => {
    const next = new Set(picked);
    if (on) next.add(cli);
    else next.delete(cli);
    setPicked(next);
  };

  return (
    <div className="flex flex-col gap-3">
      <ul className="flex flex-col gap-2">
        {SETUP_CLIS.map((cli) => {
          const setup = setups[cli];
          const name = cliLabel(cli);
          const action = variant === "settings" || setup.step === "failed" ? rowAction(setup) : null;
          return (
            <li key={cli} className="flex flex-col gap-2 rounded-lg border border-border px-3 py-2">
              <div className="flex items-center gap-2 text-sm">
                <label className="flex items-center gap-2">
                  {variant === "tour" && (
                    <input
                      type="checkbox"
                      className="size-4 accent-primary"
                      checked={picked.has(cli)}
                      disabled={RUNNING_STEPS.has(setup.step)}
                      onChange={(event) => toggle(cli, event.target.checked)}
                    />
                  )}
                  <CliLogo cli={cli} />
                  <span className="font-medium">{name}</span>
                </label>
                <span
                  className={
                    setup.step === "failed"
                      ? "ms-auto text-xs text-destructive"
                      : "ms-auto text-xs text-muted-foreground"
                  }
                  aria-live="polite"
                >
                  {msg(statusKey(setup))}
                </span>
                {action && (
                  <Button
                    size="sm"
                    variant="outline"
                    aria-label={`${msg(action)} ${name}`}
                    onClick={() => void setUpClis([cli])}
                  >
                    {msg(action)}
                  </Button>
                )}
              </div>
              {setup.step === "installing" && (
                <p className="ps-7 text-xs text-muted-foreground">{msg("localUsage.setup.installHint", { cli: name })}</p>
              )}
              {setup.step === "failed" && setup.error && (
                <p role="alert" className="ps-7 text-xs text-destructive">
                  {msg(ERROR_KEYS[setup.error], { cli: name })}
                </p>
              )}
              {setup.step === "signing_in" && <SignInDetails key={setup.url ?? ""} cli={cli} setup={setup} />}
            </li>
          );
        })}
      </ul>
      {variant === "tour" && (
        <div className="flex items-center justify-end gap-2">
          <Button size="sm" variant="ghost" onClick={onSkip}>
            {msg("localUsage.setup.skip")}
          </Button>
          <Button
            size="sm"
            disabled={busy || picked.size === 0}
            onClick={() => void setUpClis(SETUP_CLIS.filter((cli) => picked.has(cli)))}
          >
            {msg("localUsage.setup.start")}
          </Button>
        </div>
      )}
    </div>
  );
}
