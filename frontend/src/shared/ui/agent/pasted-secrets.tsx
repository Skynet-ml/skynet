"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { storePastedSecret } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { isSecretName, secretReference, type PastedSecret } from "@/shared/lib/pasted-secrets";
import { CaretDown, Eye, EyeSlash, Key } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { BusyLabel } from "@/shared/ui/spinner";

interface SecretDetailsProps {
  secret: PastedSecret;
  otherNames: string[];
  onRename: (name: string) => void;
  onRemove: () => void;
  onPlain: () => void;
}

function SecretDetails({ secret, otherNames, onRename, onRemove, onPlain }: SecretDetailsProps) {
  const [name, setName] = React.useState(secret.name);
  const [shown, setShown] = React.useState(false);
  const [asking, setAsking] = React.useState(false);
  const trimmed = name.trim();
  const canRename =
    trimmed !== secret.name && isSecretName(trimmed) && !otherNames.includes(trimmed);
  if (asking)
    return (
      <div className="flex flex-col gap-2 text-xs">
        <p>{msg("agent.pasted_secret.plain_confirm")}</p>
        <div className="flex flex-wrap justify-end gap-1">
          <Button size="xs" variant="ghost" onClick={() => setAsking(false)}>
            {msg("settings.keys.cancel")}
          </Button>
          <Button size="xs" variant="destructive" onClick={onPlain}>
            {msg("agent.pasted_secret.plain")}
          </Button>
        </div>
      </div>
    );
  const toggle = msg(shown ? "agent.pasted_secret.hide" : "agent.pasted_secret.show");
  return (
    <div className="flex flex-col gap-2 text-xs">
      <form
        className="flex items-center gap-1"
        onSubmit={(event) => {
          event.preventDefault();
          // The composer can be inside a form, and a portal's events also reach it.
          event.stopPropagation();
          if (canRename) onRename(trimmed);
        }}
      >
        <Input
          dir="ltr"
          autoComplete="off"
          spellCheck={false}
          aria-label={msg("agent.pasted_secret.name")}
          value={name}
          onChange={(event) => setName(event.target.value)}
          className="h-7 font-mono text-xs"
        />
        {trimmed !== secret.name && (
          <Button type="submit" size="xs" disabled={!canRename}>
            {msg("agent.pasted_secret.rename")}
          </Button>
        )}
      </form>
      <div className="flex items-center justify-between gap-2">
        <code dir="ltr" className="break-all">
          {shown ? secret.value : `•••• •••• ${secret.value.slice(-4)}`}
        </code>
        <Button
          size="icon-xs"
          variant="ghost"
          aria-label={toggle}
          onClick={() => setShown(!shown)}
        >
          {shown ? <EyeSlash aria-hidden /> : <Eye aria-hidden />}
        </Button>
      </div>
      <p className="text-muted-foreground">{msg("agent.pasted_secret.note")}</p>
      <div className="flex flex-wrap justify-between gap-1">
        <Button size="xs" variant="ghost" onClick={onRemove}>
          {msg("agent.pasted_secret.remove")}
        </Button>
        <Button size="xs" variant="outline" onClick={() => setAsking(true)}>
          {msg("agent.pasted_secret.plain")}
        </Button>
      </div>
    </div>
  );
}

interface PastedSecretsProps {
  /** The keys that wait for the user. Keep them in memory only, never in a saved draft. */
  secrets: PastedSecret[];
  onChange: (update: (secrets: PastedSecret[]) => PastedSecret[]) => void;
  /** Add text to the draft: the reference to a saved key, or the pasted line. */
  onInsert: (text: string) => void;
  /** Saves a key in a private file. Without it, this computer's backend does, but not for a paired browser. */
  onStore?: (value: string) => Promise<{ file: string }>;
}

/** The API keys that the user pasted, as chips above the draft. Saving one puts only its path in the draft. */
export function PastedSecrets({ secrets, onChange, onInsert, onStore }: PastedSecretsProps) {
  const paired = usePairedBrowser();
  const store = onStore ?? (paired ? null : storePastedSecret);
  const [saving, setSaving] = React.useState(false);
  if (!secrets.length) return null;
  const drop = (name: string) => onChange((all) => all.filter((secret) => secret.name !== name));
  const save = async () => {
    if (!store) return;
    setSaving(true);
    try {
      for (const { name, value } of secrets) {
        const { file } = await store(value);
        onInsert(secretReference(name, file));
        drop(name);
      }
    } catch {
      toast.error(msg("agent.pasted_secret.save_failed"));
    } finally {
      setSaving(false);
    }
  };
  return (
    <div className="flex flex-wrap items-center gap-1.5 px-3 pt-3">
      {secrets.map((secret) => (
        <Popover key={secret.name}>
          <PopoverTrigger asChild>
            <Button size="xs" variant="outline" disabled={saving}>
              <Key aria-hidden />
              <span dir="ltr" className="max-w-56 truncate">
                {secret.name}
              </span>
              <CaretDown aria-hidden />
            </Button>
          </PopoverTrigger>
          <PopoverContent side="top" align="start" className="w-72 p-3" aria-label={secret.name}>
            <SecretDetails
              secret={secret}
              otherNames={secrets.filter((other) => other !== secret).map((other) => other.name)}
              onRename={(name) =>
                onChange((all) =>
                  all.map((other) => (other.name === secret.name ? { ...other, name } : other)),
                )
              }
              onRemove={() => drop(secret.name)}
              onPlain={() => {
                onInsert(secret.text);
                drop(secret.name);
              }}
            />
          </PopoverContent>
        </Popover>
      ))}
      {store && (
        <Button size="xs" disabled={saving} aria-busy={saving || undefined} onClick={() => void save()}>
          <BusyLabel busy={saving} name="pasted-secrets">
            {msg(secrets.length === 1 ? "agent.pasted_secret.save_one" : "agent.pasted_secret.save_all")}
          </BusyLabel>
        </Button>
      )}
    </div>
  );
}
