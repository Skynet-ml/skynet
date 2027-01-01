"use client";

import * as React from "react";

import { EngineError, engineCall } from "@/features/local-engine";
import type { SshComputersState, WslDistro } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Desktop } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { BusyLabel } from "@/shared/ui/spinner";
import type { SshComputers } from "../hooks/use-ssh-computers";
import { SshFailureText } from "./SshFailureText";

const CONSENT = ["install", "run", "access"] as const;

/** Adds a Linux system of this Windows computer. It shows nothing on a computer without WSL. */
export function WslAdd({ ssh, adding }: { ssh: SshComputers; adding: SshComputersState["adding"] }) {
  const [distros, setDistros] = React.useState<readonly WslDistro[] | "failed" | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  const [open, setOpen] = React.useState(false);
  const [picked, setPicked] = React.useState<string | null>(null);
  const [sending, setSending] = React.useState(false);
  const [refused, setRefused] = React.useState<string | null>(null);
  React.useEffect(() => {
    let current = true;
    engineCall<readonly WslDistro[] | null>("sshComputers", "distros").then(
      (next) => current && setDistros(next),
      // Any other error says nothing about WSL, and the rest of the page shows it.
      (error) => current && error instanceof EngineError && error.code === "refused" && setDistros("failed"),
    );
    return () => {
      current = false;
    };
  }, [attempt]);
  const [before, setBefore] = React.useState(adding);
  if (before !== adding) {
    setBefore(adding);
    // The engine clears it when the Linux system is in the list.
    if (before && !adding) setOpen(false);
  }
  if (distros === null) return null;
  if (distros === "failed")
    return (
      <InlineErrorRow
        message={msg("computer_links.wsl.load_failed")}
        action={<RetryIconButton label={msg("notifications.retry")} onClick={() => setAttempt((count) => count + 1)} />}
      />
    );
  const works = sending || (adding !== null && !adding.problem);
  const distro = adding?.host ?? picked ?? (distros.find(({ isDefault }) => isDefault) ?? distros[0])?.name;
  const change = (next: boolean) => {
    if (sending) return;
    setOpen(next);
    setRefused(null);
    if (!next && adding) void ssh.cancelAdd();
  };
  const connect = async () => {
    if (!distro) return;
    setSending(true);
    setRefused(null);
    setRefused(await ssh.addWsl(distro));
    setSending(false);
  };
  return (
    <>
      <SettingsRow
        icon={Desktop}
        label={msg("computer_links.wsl.title")}
        description={msg(distro ? "computer_links.wsl.hint" : "computer_links.wsl.empty")}
      >
        {distro && (
          <Button size="sm" variant="outline" onClick={() => change(true)}>
            {msg("computer_links.wsl.add")}
          </Button>
        )}
      </SettingsRow>
      <ConfirmDialog
        open={open || adding !== null}
        onOpenChange={change}
        title={msg("computer_links.wsl.dialog.title")}
        description={msg("computer_links.wsl.dialog.description")}
        confirmLabel={
          <BusyLabel busy={works} name="wsl-connect">
            {msg(works ? "computer_links.ssh.status.connecting" : "computer_links.ssh.confirm")}
          </BusyLabel>
        }
        cancelLabel={works ? msg("computer_links.ssh.stop") : msg("computer_links.cancel")}
        confirmDisabled={works || !distro}
        onConfirm={() => void connect()}
      >
        <div className="flex min-w-0 flex-col gap-3">
          <Select value={distro} disabled={works} onValueChange={setPicked}>
            <SelectTrigger aria-label={msg("computer_links.wsl.distro")} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {distros.map(({ name, isDefault }) => (
                <SelectItem key={name} value={name}>
                  <bdi>{isDefault ? msg("computer_links.wsl.distro.default", { name }) : name}</bdi>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <div className="flex flex-col gap-1 text-xs text-muted-foreground">
            <p className="font-medium text-foreground">{msg("computer_links.wsl.consent.title")}</p>
            <ul className="flex list-disc flex-col gap-1 ps-4">
              {CONSENT.map((key) => (
                <li key={key}>{msg(`computer_links.wsl.consent.${key}`)}</li>
              ))}
            </ul>
          </div>
          {works && adding && (
            <p role="status" className="text-sm">
              {msg("computer_links.wsl.connecting", { host: adding.host })}
            </p>
          )}
          {refused && <InlineErrorRow message={refused} />}
          {!works && adding?.problem && <SshFailureText host={adding.host} failure={adding.problem} />}
        </div>
      </ConfirmDialog>
    </>
  );
}
