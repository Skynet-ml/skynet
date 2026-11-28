"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { deleteSavedSecret, listSavedSecrets, saveSecret, type SavedSecret } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Key, PencilSimple, Plus, Trash } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";

import {
  cleanSecretHost,
  isSecretHost,
  SECRET_NAME,
  secretNameFromSearch,
  withoutSecretParam,
} from "../lib/secret-prefill";

/**
 * Settings → Secrets: the secrets saved on the account, by name, with a form
 * to save or replace one (SKY-641). A remote MCP `request_secret` link fills
 * in the name. A saved value never comes back from the server, so the list
 * shows names and approved hosts only. A run sends a secret only to its
 * approved hosts, and the server enforces them.
 */
export function SavedSecretsSection() {
  const [secrets, setSecrets] = React.useState<SavedSecret[] | null>(null);
  const [loadFailed, setLoadFailed] = React.useState(false);
  const [name, setName] = React.useState("");
  const [value, setValue] = React.useState("");
  const [host, setHost] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [notice, setNotice] = React.useState<"save_failed" | "delete_failed" | null>(null);
  // The saved secret that the form replaces; its value never comes back, so the user types a new one.
  const [editing, setEditing] = React.useState<SavedSecret | null>(null);
  // The form shows only after "Add secret", an edit, or a request_secret link.
  const [formOpen, setFormOpen] = React.useState(false);
  const sectionRef = React.useRef<HTMLElement>(null);
  const valueRef = React.useRef<HTMLInputElement>(null);

  const load = React.useCallback(() => {
    listSavedSecrets()
      .then((res) => {
        setSecrets(res.secrets);
        setLoadFailed(false);
      })
      .catch(() => setLoadFailed(true));
  }, []);

  React.useEffect(() => {
    load();
    const prefill = secretNameFromSearch(window.location.search);
    if (!prefill) return;
    setName(prefill);
    setFormOpen(true);
    window.history.replaceState(window.history.state, "", withoutSecretParam(window.location.href));
    sectionRef.current?.scrollIntoView({ block: "center" });
  }, [load]);

  // The value field mounts with the form, so focus it once the form opens.
  React.useEffect(() => {
    if (formOpen) valueRef.current?.focus();
  }, [formOpen, editing]);

  const validName = SECRET_NAME.test(name);
  const cleanHost = cleanSecretHost(host);
  // The host is optional (SKY-994): a secret with no host reaches a run only
  // as an environment variable.
  const validHost = cleanHost === "" || isSecretHost(cleanHost);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!validName || !value || !validHost) return;
    setBusy(true);
    setNotice(null);
    // Saving again keeps the hosts already approved for the name and adds this one.
    // An edit replaces the host it showed in the form.
    const approved = (secrets?.find((secret) => secret.name === name)?.allowed_hosts ?? []).filter(
      (approvedHost) => editing?.name !== name || approvedHost !== editing.allowed_hosts[0],
    );
    try {
      await saveSecret(name, value, cleanHost ? [...new Set([...approved, cleanHost])] : approved);
      clearForm();
      toast.success(msg("settings.secrets.saved"));
      load();
    } catch {
      // The server's error text stays out of the page; it may name the input.
      setNotice("save_failed");
    } finally {
      setBusy(false);
    }
  };

  const clearForm = () => {
    setNotice(null);
    setValue("");
    setName("");
    setHost("");
    setEditing(null);
    setFormOpen(false);
  };

  const edit = (secret: SavedSecret) => {
    setNotice(null);
    setEditing(secret);
    setName(secret.name);
    setHost(secret.allowed_hosts[0] ?? "");
    setValue("");
    setFormOpen(true);
  };

  const add = () => {
    setNotice(null);
    setEditing(null);
    setName("");
    setHost("");
    setValue("");
    setFormOpen(true);
  };

  const remove = async (secret: SavedSecret) => {
    setNotice(null);
    try {
      await deleteSavedSecret(secret.id);
      load();
    } catch {
      setNotice("delete_failed");
    }
  };

  return (
    <section ref={sectionRef} data-setup="saved-secrets" className="flex flex-col gap-2.5">
      <h4 className="flex items-center gap-1.5 text-[0.6875rem] font-semibold uppercase tracking-widest text-muted-foreground">
        <Key className="size-3.5 shrink-0" aria-hidden="true" />
        {msg("settings.secrets.title")}
      </h4>
      <p className="text-xs text-muted-foreground">{msg("settings.secrets.subtitle")}</p>

      {loadFailed ? (
        <p className="text-sm text-muted-foreground">{msg("settings.secrets.load_failed")}</p>
      ) : secrets && secrets.length === 0 ? (
        <p className="text-sm text-muted-foreground">{msg("settings.secrets.empty")}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
          {(secrets ?? []).map((secret) => (
            <li key={secret.id} className="flex items-center justify-between gap-3 px-3 py-2">
              <div className="flex min-w-0 flex-col">
                <code dir="ltr" className="truncate font-mono text-sm">
                  {secret.name}
                </code>
                <span className="text-xs text-muted-foreground">
                  {secret.allowed_hosts?.length ? (
                    <bdi dir="ltr">{secret.allowed_hosts.join(", ")}</bdi>
                  ) : (
                    msg("settings.secrets.no_host")
                  )}
                </span>
              </div>
              <div className="flex shrink-0 items-center">
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  onClick={() => edit(secret)}
                  aria-label={formatMsg("settings.secrets.edit_aria", { name: secret.name })}
                  aria-pressed={editing?.id === secret.id}
                >
                  <PencilSimple aria-hidden="true" />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  onClick={() => remove(secret)}
                  aria-label={formatMsg("settings.secrets.delete_aria", { name: secret.name })}
                >
                  <Trash aria-hidden="true" />
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {notice && (
        <p role="status" className="text-xs text-destructive">
          {msg(`settings.secrets.${notice}`)}
        </p>
      )}

      {!formOpen && (
        <Button type="button" variant="outline" onClick={add} className="w-full">
          <Plus aria-hidden="true" />
          {msg("settings.secrets.add")}
        </Button>
      )}

      {formOpen && (
        <form
          onSubmit={save}
          autoComplete="off"
          className="flex flex-col gap-2 rounded-lg border border-border/50 p-3"
        >
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="flex flex-col gap-1">
              <Label htmlFor="saved-secret-name">{msg("settings.secrets.name_label")}</Label>
              <Input
                id="saved-secret-name"
                dir="ltr"
                spellCheck={false}
                value={name}
                onChange={(event) => setName(event.target.value)}
                aria-invalid={(name !== "" && !validName) || undefined}
                placeholder="MAPS_KEY"
                className="font-mono"
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="saved-secret-value">{msg("settings.secrets.value_label")}</Label>
              <Input
                id="saved-secret-value"
                ref={valueRef}
                type="password"
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                value={value}
                onChange={(event) => setValue(event.target.value)}
                className="font-mono"
              />
            </div>
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="saved-secret-host">{msg("settings.secrets.host_label")}</Label>
            <Input
              id="saved-secret-host"
              dir="ltr"
              spellCheck={false}
              value={host}
              onChange={(event) => setHost(event.target.value)}
              aria-invalid={(host !== "" && !validHost) || undefined}
              aria-describedby="saved-secret-host-hint"
              placeholder="maps.googleapis.com"
              className="font-mono"
            />
            <p id="saved-secret-host-hint" className="text-xs text-muted-foreground">
              {msg("settings.secrets.host_hint")}
            </p>
          </div>
          {name !== "" && !validName && (
            <p className="text-xs text-destructive">
              {msg("submit.blackbox.repo.validation.secret_name")}
            </p>
          )}
          <Button type="submit" disabled={busy || !validName || !value || !validHost} className="w-full">
            {msg("settings.secrets.save")}
          </Button>
          <Button type="button" variant="ghost" onClick={clearForm} className="w-full">
            {msg(editing ? "settings.secrets.cancel_edit" : "settings.secrets.cancel")}
          </Button>
        </form>
      )}
    </section>
  );
}
