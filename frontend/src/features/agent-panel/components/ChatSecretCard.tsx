"use client";

import * as React from "react";

import { answerChatSecret } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ArrowSquareOut } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";

import { visibleText } from "../lib/exact-value";
import type { PendingApprovalPayload } from "../lib/types";
import { SecretCardFrame } from "./SecretRequestCard";

export interface SecretField {
  name: string;
  label: string;
  placeholder?: string;
  /** False shows what the user types, e.g. a user name. */
  secret?: boolean;
  optional?: boolean;
}

interface ChatSecretCardProps {
  payload: PendingApprovalPayload;
  onResolve: (approved: boolean) => void | Promise<void>;
  className?: string;
}

/** The host of the page where the user gets the secret, or null when the address is not a web page. */
export function pageHost(url: string): string | null {
  try {
    const { protocol, host } = new URL(url);
    return protocol === "https:" || protocol === "http:" ? host : null;
  } catch {
    return null;
  }
}

/** The inputs for the values. One value for the whole card needs no label of its own: the title names it. */
export function SecretFields({
  fields,
  labelled,
  values,
  onChange,
  invalid,
  disabled,
}: {
  fields: readonly SecretField[];
  labelled: boolean;
  values: Readonly<Record<string, string>>;
  onChange: (name: string, value: string) => void;
  invalid: boolean;
  disabled: boolean;
}) {
  const id = React.useId();
  return fields.map((field) => {
    const text = visibleText(field.label);
    return (
      <div key={field.name} className="flex flex-col gap-1">
        {labelled && (
          <label htmlFor={`${id}-${field.name}`} className="text-[0.75rem] text-foreground">
            {field.optional ? formatMsg("agent.secret_card.optional", { label: text }) : text}
          </label>
        )}
        <Input
          id={`${id}-${field.name}`}
          type={field.secret === false ? "text" : "password"}
          dir="ltr"
          autoComplete="off"
          spellCheck={false}
          value={values[field.name] ?? ""}
          onChange={(event) => onChange(field.name, event.target.value)}
          placeholder={visibleText(field.placeholder ?? "")}
          aria-label={labelled ? undefined : text}
          aria-invalid={invalid || undefined}
          disabled={disabled}
          className="font-mono"
        />
      </div>
    );
  });
}

/**
 * The card for the `request_secret` call of a CLI chat on this Mac, after T3 Code. The values go from here to
 * the Mac's backend, and the approval is a plain yes, so the chat never holds a value.
 */
export function ChatSecretCard({ payload, onResolve, className }: ChatSecretCardProps) {
  const args = payload.arguments;
  const label = visibleText(String(args.label ?? ""));
  const url = String(args.url ?? "");
  const host = pageHost(url);
  const asked = Array.isArray(args.fields) ? (args.fields as SecretField[]) : [];
  const fields: SecretField[] = asked.length
    ? asked
    : [{ name: "value", label, placeholder: String(args.placeholder ?? "") }];
  const [values, setValues] = React.useState<Record<string, string>>({});
  const [busy, setBusy] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  // The backend takes the values once. When only the approval failed, Save sends the approval again.
  const [kept, setKept] = React.useState(false);

  const resolve = async (approved: boolean) => {
    setBusy(true);
    try {
      await onResolve(approved);
    } finally {
      setBusy(false);
    }
  };

  const complete = kept || fields.every((field) => field.optional || values[field.name]);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!complete) return;
    if (!kept) {
      setBusy(true);
      setFailed(false);
      try {
        await answerChatSecret(
          payload.id,
          Object.fromEntries(fields.map((field) => [field.name, values[field.name] ?? ""])),
        );
      } catch {
        setFailed(true);
        setBusy(false);
        return;
      }
      setKept(true);
      setValues({});
    }
    await resolve(true);
  };

  return (
    <SecretCardFrame
      title={formatMsg("agent.secret_card.asks_for", { label })}
      purpose={String(args.reason ?? "")}
      busy={busy}
      canSave={complete}
      onComputer={msg("agent.secret_card.on_computer")}
      saveLabel={msg("agent.tool.request_secret.confirm")}
      failed={failed}
      onSave={save}
      onSkip={() => resolve(false)}
      className={className}
    >
      {host && (
        <Button size="sm" variant="outline" asChild className="self-start">
          <a href={url} target="_blank" rel="noopener noreferrer">
            <ArrowSquareOut aria-hidden className="size-3.5 rtl:-scale-x-100" />
            {formatMsg("agent.secret_card.get_it", { host })}
          </a>
        </Button>
      )}
      <SecretFields
        fields={fields}
        labelled={asked.length > 0}
        values={values}
        onChange={(name, value) => setValues((old) => ({ ...old, [name]: value }))}
        invalid={failed}
        disabled={busy || kept}
      />
      {args.delivery === "file" ? (
        <p role="note" className="text-[0.75rem] text-foreground">
          {msg("agent.secret_card.file_warning")}
        </p>
      ) : (
        <p className="text-[0.6875rem] text-muted-foreground">{msg("agent.secret_card.reference_hint")}</p>
      )}
    </SecretCardFrame>
  );
}
