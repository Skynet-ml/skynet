"use client";

import * as React from "react";

import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { listSavedSecrets, saveSecret } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { secretHostMatches } from "@/shared/lib/secret-hosts";
import { cn } from "@/shared/lib/utils";
import { Key } from "@/shared/ui/icons";
import { BusyLabel } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";

import { visibleText } from "../lib/exact-value";
import type { PendingApprovalPayload } from "../lib/types";

interface SecretRequestCardProps {
  payload: PendingApprovalPayload;
  onResolve: (approved: boolean) => void | Promise<void>;
  className?: string;
}

interface SecretCardFrameProps {
  title: string;
  purpose: string;
  busy: boolean;
  canSave: boolean;
  canSkip?: boolean;
  saveLabel: string;
  /** Set when a paired browser may not send this: there, the card shows this text and not its fields. */
  onComputer?: string;
  failed: boolean;
  /** Why it failed; without it, that the secret was not saved. */
  failedText?: string;
  icon?: typeof Key;
  onSave: (event: React.FormEvent) => void;
  onSkip: () => void;
  className?: string;
  children: React.ReactNode;
}

/** The look of each card with inputs for the agent: what it wants, the inputs, and Skip and Save. */
export function SecretCardFrame({
  title,
  purpose,
  busy,
  canSave,
  canSkip = true,
  saveLabel,
  onComputer,
  failed,
  failedText,
  icon: Icon = Key,
  onSave,
  onSkip,
  className,
  children,
}: SecretCardFrameProps) {
  const elsewhere = usePairedBrowser() && onComputer;
  return (
    <form
      onSubmit={onSave}
      autoComplete="off"
      className={cn("rounded-md border border-border/50 bg-white dark:bg-card overflow-hidden", className)}
    >
      <div className="flex items-start gap-2.5 px-4 py-2.5 border-b border-border/40">
        <span className="inline-flex size-7 shrink-0 items-center justify-center bg-foreground/10 text-foreground/70">
          <Icon className="size-3.5" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[0.875rem] font-semibold leading-tight text-foreground">{title}</div>
          <div className="text-[0.75rem] mt-1 leading-snug text-muted-foreground">{visibleText(purpose)}</div>
        </div>
      </div>

      <div className="flex flex-col gap-2 px-4 py-3">
        {elsewhere ? <p className="text-[0.8125rem] text-foreground">{elsewhere}</p> : children}
        {failed && (
          <p role="alert" className="text-[0.75rem] text-destructive">
            {failedText ?? msg("agent.secret_card.save_failed")}
          </p>
        )}
      </div>

      <div className="flex items-center gap-2 px-4 py-2.5 border-t border-border/40">
        <Button type="button" variant="outline" onClick={onSkip} disabled={busy || !canSkip} className="flex-1 justify-center">
          {msg("agent.secret_card.skip")}
        </Button>
        {!elsewhere && (
          <Button type="submit" disabled={busy || !canSave} className="flex-1 justify-center">
            <BusyLabel busy={busy} name="secret-request">
              {saveLabel}
            </BusyLabel>
          </Button>
        )}
      </div>
    </form>
  );
}

/**
 * The card for the agent's `request_secret` call (SKY-641). The user types the
 * value here, and the card saves it with `PUT /secrets` straight from the
 * browser. Only then does it confirm the call, with a plain yes or no, so the
 * agent learns the name and "saved" or "skipped" and never the value.
 */
export function SecretRequestCard({ payload, onResolve, className }: SecretRequestCardProps) {
  const name = String(payload.arguments?.name ?? "");
  const purpose = String(payload.arguments?.purpose ?? "");
  const host = String(payload.arguments?.host ?? "").trim().replace(/\.$/, "").toLowerCase();
  const [value, setValue] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const [storedHosts, setStoredHosts] = React.useState<string[] | null>(null);
  // The saved value may be kept only when the user already approved this
  // host for it; a new host needs the value typed again with the host shown.
  // A request with no host (SKY-994) adds no host, so any saved value fits.
  const alreadySaved = storedHosts !== null && (!host || storedHosts.some((entry) => secretHostMatches(host, entry)));
  const withHost = (hosts: string[] | null) => [...new Set([...(hosts ?? []), ...(host ? [host] : [])])];

  const paired = usePairedBrowser();
  React.useEffect(() => {
    if (paired) return;
    let live = true;
    // A card shown again after a failed confirm finds the value it saved.
    listSavedSecrets()
      .then((res) => {
        // A network secret's value reaches no command, so it cannot answer this request.
        const saved = res.secrets.find((secret) => secret.name === name && !secret.header);
        if (live && saved) setStoredHosts(saved.allowed_hosts ?? []);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [name, paired]);

  const resolve = async (approved: boolean) => {
    setBusy(true);
    try {
      await onResolve(approved);
    } finally {
      setBusy(false);
    }
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!value) {
      if (alreadySaved) await resolve(true);
      return;
    }
    setBusy(true);
    setFailed(false);
    try {
      // The host shown here is the consent the user gives, so it is stored
      // with the secret, and the server sends the secret to no other host.
      await saveSecret(name, value, withHost(storedHosts));
    } catch {
      // The server's error text stays out of the card; it may name the input.
      setFailed(true);
      setBusy(false);
      return;
    }
    setValue("");
    setStoredHosts(withHost);
    await resolve(true);
  };

  return (
    <SecretCardFrame
      title={msg("agent.tool.request_secret.title")}
      purpose={purpose}
      busy={busy}
      canSave={Boolean(value) || alreadySaved}
      onComputer={msg("agent.secret_card.on_computer")}
      saveLabel={!value && alreadySaved ? msg("agent.secret_card.keep") : msg("agent.tool.request_secret.confirm")}
      failed={failed}
      onSave={save}
      onSkip={() => resolve(false)}
      className={className}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[0.75rem] text-muted-foreground">
        <code dir="ltr" className="rounded bg-muted px-1.5 py-0.5 font-mono text-foreground">
          {visibleText(name)}
        </code>
        <span>{host ? formatMsg("agent.secret_card.host", { host: visibleText(host) }) : msg("agent.secret_card.no_host")}</span>
      </div>
      {alreadySaved && <p className="text-[0.75rem] text-muted-foreground">{msg("agent.secret_card.already_saved")}</p>}
      <Input
        type="password"
        dir="ltr"
        autoComplete="off"
        spellCheck={false}
        value={value}
        onChange={(event) => setValue(event.target.value)}
        aria-label={formatMsg("agent.secret_card.value_label", { name })}
        aria-invalid={failed || undefined}
        disabled={busy}
        className="font-mono"
      />
      <p className="text-[0.6875rem] text-muted-foreground">{msg("agent.secret_card.hint")}</p>
    </SecretCardFrame>
  );
}
