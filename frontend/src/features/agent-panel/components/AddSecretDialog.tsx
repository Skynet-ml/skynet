"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { isSecretName, secretFromInput, type PastedSecret } from "@/shared/lib/pasted-secrets";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Input } from "@/shared/ui/primitives/input";

// T3 takes no longer secret.
const MAX_LENGTH = 4096;

interface AddSecretDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The names of the secrets that already wait above the message. */
  takenNames: readonly string[];
  onAdd: (secret: PastedSecret) => void;
}

/** What `/secret` opens: a value with a name. It becomes a chip above the message, as a pasted key does. */
export function AddSecretDialog({ open, onOpenChange, takenNames, onAdd }: AddSecretDialogProps) {
  const [value, setValue] = React.useState("");
  // Null until the user types a name, so the name of `NAME=value` can fill it.
  const [typedName, setTypedName] = React.useState<string | null>(null);
  const id = React.useId();
  const found = secretFromInput(value);
  const name = (typedName ?? found.name ?? "").trim();
  const problem = !name
    ? null
    : takenNames.includes(name)
      ? msg("agent.add_secret.name_taken")
      : isSecretName(name)
        ? null
        : msg("agent.add_secret.name_invalid");
  const ready = Boolean(found.value && name && !problem);
  const close = (next: boolean) => {
    if (!next) {
      setValue("");
      setTypedName(null);
    }
    onOpenChange(next);
  };
  const add = () => {
    if (!ready) return;
    onAdd({ name, value: found.value, text: found.value });
    close(false);
  };
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={close}
      title={msg("agent.add_secret.title")}
      description={msg("agent.pasted_secret.note")}
      confirmLabel={msg("agent.composer.add")}
      cancelLabel={msg("settings.keys.cancel")}
      confirmDisabled={!ready}
      onConfirm={add}
    >
      <form
        autoComplete="off"
        className="flex flex-col gap-1 text-xs"
        onSubmit={(event) => {
          event.preventDefault();
          // The composer can be inside a form, and a portal's events also reach it.
          event.stopPropagation();
          add();
        }}
      >
        <label htmlFor={`${id}-value`}>{msg("agent.add_secret.value")}</label>
        <Input
          id={`${id}-value`}
          type="password"
          dir="ltr"
          autoFocus
          autoComplete="off"
          spellCheck={false}
          maxLength={MAX_LENGTH}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          className="font-mono"
        />
        <label htmlFor={`${id}-name`} className="mt-2">
          {msg("agent.pasted_secret.name")}
        </label>
        <Input
          id={`${id}-name`}
          dir="ltr"
          autoComplete="off"
          spellCheck={false}
          placeholder="API_KEY"
          value={typedName ?? found.name ?? ""}
          onChange={(event) => setTypedName(event.target.value)}
          aria-invalid={problem ? true : undefined}
          aria-describedby={problem ? `${id}-problem` : undefined}
          className="font-mono"
        />
        {problem && (
          <p id={`${id}-problem`} role="alert" className="text-destructive">
            {problem}
          </p>
        )}
        {/* Enter submits a form with two fields only when it has a submit button. */}
        <button type="submit" hidden disabled={!ready} />
      </form>
    </ConfirmDialog>
  );
}
