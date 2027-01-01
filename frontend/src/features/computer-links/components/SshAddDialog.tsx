"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { SshComputersState, SshHost } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { BusyLabel } from "@/shared/ui/spinner";
import type { SshComputers } from "../hooks/use-ssh-computers";
import { SshFailureText } from "./SshFailureText";

const CONSENT = ["install", "run", "access"] as const;
const EMPTY = { host: "", username: "", port: "" };

function HostSelect({ value, disabled, onChange }: { value: string; disabled: boolean; onChange: (host: string) => void }) {
  const [hosts, setHosts] = React.useState<readonly SshHost[] | "failed" | null>(null);
  React.useEffect(() => {
    let current = true;
    engineCall<readonly SshHost[]>("sshComputers", "hosts").then(
      (next) => current && setHosts(next),
      () => current && setHosts("failed"),
    );
    return () => {
      current = false;
    };
  }, []);
  if (hosts === null || hosts === "failed" || hosts.length === 0) {
    const state = hosts === null ? "loading" : hosts === "failed" ? "failed" : "empty";
    return (
      <p role="status" className="text-xs text-muted-foreground">
        {msg(`computer_links.ssh.hosts.${state}`)}
      </p>
    );
  }
  return (
    <Select value={hosts.some(({ alias }) => alias === value) ? value : ""} disabled={disabled} onValueChange={onChange}>
      <SelectTrigger aria-label={msg("computer_links.ssh.hosts")} className="w-full">
        <SelectValue placeholder={msg("computer_links.ssh.hosts")} />
      </SelectTrigger>
      <SelectContent>
        {hosts.map(({ alias }) => (
          <SelectItem key={alias} value={alias}>
            <bdi dir="ltr">{alias}</bdi>
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** Adds a computer by SSH. The person reads what happens there, and the button is the yes. */
export function SshAddDialog({
  ssh,
  adding,
  covered,
}: {
  ssh: SshComputers;
  adding: SshComputersState["adding"];
  /** The password question is open over this dialog. */
  covered: boolean;
}) {
  const [open, setOpen] = React.useState(false);
  const [form, setForm] = React.useState(EMPTY);
  const [sending, setSending] = React.useState(false);
  const [refused, setRefused] = React.useState<string | null>(null);
  const works = sending || (adding !== null && !adding.problem);
  const [before, setBefore] = React.useState(adding);
  if (before !== adding) {
    setBefore(adding);
    // The engine clears it when the computer is in the list.
    if (before && !adding) setOpen(false);
  }
  const port = form.port.trim() === "" ? undefined : Number(form.port);
  const change = (next: boolean) => {
    if (sending) return;
    setOpen(next);
    setRefused(null);
    if (next) setForm(EMPTY);
    else if (adding) void ssh.cancelAdd();
  };
  const connect = async () => {
    setSending(true);
    setRefused(null);
    const username = form.username.trim();
    setRefused(
      await ssh.add({
        host: form.host.trim(),
        ...(username ? { username } : {}),
        ...(port === undefined ? {} : { port }),
        agreed: true,
      }),
    );
    setSending(false);
  };
  const field = (key: keyof typeof EMPTY) => ({
    dir: "ltr" as const,
    autoComplete: "off",
    spellCheck: false,
    disabled: works,
    value: form[key],
    "aria-label": msg(`computer_links.ssh.${key}`),
    placeholder: msg(`computer_links.ssh.${key}`),
    onChange: (event: React.ChangeEvent<HTMLInputElement>) => setForm((now) => ({ ...now, [key]: event.target.value })),
  });
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => change(true)}>
        {msg("computer_links.ssh.add")}
      </Button>
      <ConfirmDialog
        open={(open || adding !== null) && !covered}
        onOpenChange={change}
        title={msg("computer_links.ssh.dialog.title")}
        description={msg("computer_links.ssh.dialog.description")}
        confirmLabel={
          <BusyLabel busy={works} name="ssh-connect">
            {msg(works ? "computer_links.ssh.status.connecting" : "computer_links.ssh.confirm")}
          </BusyLabel>
        }
        cancelLabel={works ? msg("computer_links.ssh.stop") : msg("computer_links.cancel")}
        confirmDisabled={works || !form.host.trim() || Number.isNaN(port)}
        onConfirm={() => void connect()}
      >
        <div className="flex min-w-0 flex-col gap-3">
          <HostSelect value={form.host} disabled={works} onChange={(host) => setForm({ ...EMPTY, host })} />
          <Input {...field("host")} />
          <div className="grid gap-2 sm:grid-cols-2">
            <Input {...field("username")} />
            <Input {...field("port")} inputMode="numeric" />
          </div>
          <div className="flex flex-col gap-1 text-xs text-muted-foreground">
            <p className="font-medium text-foreground">{msg("computer_links.ssh.consent.title")}</p>
            <ul className="flex list-disc flex-col gap-1 ps-4">
              {CONSENT.map((key) => (
                <li key={key}>{msg(`computer_links.ssh.consent.${key}`)}</li>
              ))}
            </ul>
          </div>
          {works && adding && (
            <p role="status" className="text-sm">
              {msg("computer_links.ssh.connecting", { host: adding.host })}
            </p>
          )}
          {refused && <InlineErrorRow message={refused} />}
          {!works && adding?.problem && <SshFailureText host={adding.host} failure={adding.problem} />}
        </div>
      </ConfirmDialog>
    </>
  );
}
