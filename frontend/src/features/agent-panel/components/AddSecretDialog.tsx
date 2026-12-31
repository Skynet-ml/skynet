"use client";

import * as React from "react";

import { isReference, SecretPlace } from "@/features/local-engine/secret-place";
import type { SecretReference } from "@/features/local-engine/types";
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
  /** Adds a secret that stays in its source. Only a chat of the engine can read one. False: it did not work. */
  onAddReference?: (name: string, place: SecretReference) => Promise<boolean>;
}

/** What `/secret` opens: a value with a name. It becomes a chip above the message, as a pasted key does. */
export function AddSecretDialog({ open, onOpenChange, takenNames, onAdd, onAddReference }: AddSecretDialogProps) {
  const [value, setValue] = React.useState("");
  // Null until the user types a name, so the name of `NAME=value` can fill it.
  const [typedName, setTypedName] = React.useState<string | null>(null);
  const [place, setPlace] = React.useState<SecretReference | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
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
  const ready = Boolean((place ? isReference(place) : found.value) && name && !problem && !busy);
  const close = (next: boolean) => {
    if (!next) {
      setValue("");
      setTypedName(null);
      setPlace(null);
      setFailed(false);
    }
    onOpenChange(next);
  };
  const add = async () => {
    if (!ready) return;
    if (place && onAddReference) {
      setBusy(true);
      setFailed(false);
      const added = await onAddReference(name, place);
      setBusy(false);
      if (added) close(false);
      else setFailed(true);
      return;
    }
    onAdd({ name, value: found.value, text: found.value });
    close(false);
  };
  const valueInput = (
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
  );
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={close}
      title={msg("agent.add_secret.title")}
      description={msg("agent.pasted_secret.note")}
      confirmLabel={msg("agent.composer.add")}
      cancelLabel={msg("settings.keys.cancel")}
      confirmDisabled={!ready}
      pending={busy}
      pendingName="add-secret"
      onConfirm={() => void add()}
    >
      <form
        autoComplete="off"
        className="flex flex-col gap-1 text-xs"
        onSubmit={(event) => {
          event.preventDefault();
          // The composer can be inside a form, and a portal's events also reach it.
          event.stopPropagation();
          void add();
        }}
      >
        <label htmlFor={`${id}-value`}>{msg("agent.add_secret.value")}</label>
        {onAddReference ? (
          <SecretPlace value={place} onChange={setPlace} disabled={busy}>
            {valueInput}
          </SecretPlace>
        ) : (
          valueInput
        )}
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
        {failed && (
          <p role="alert" className="text-destructive">
            {msg("secret_sources.unreadable")}
          </p>
        )}
        {/* Enter submits a form with two fields only when it has a submit button. */}
        <button type="submit" hidden disabled={!ready} />
      </form>
    </ConfirmDialog>
  );
}
