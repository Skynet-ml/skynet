"use client";

import * as React from "react";

import type { ComputerKind, SshComputer } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { Desktop } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsRow } from "@/shared/ui/settings-row";
import type { SshComputers as Ssh } from "../hooks/use-ssh-computers";
import { ComputerRow } from "./ComputerRow";
import { SshAddDialog } from "./SshAddDialog";
import { SshFailureText } from "./SshFailureText";
import { SshPromptDialog } from "./SshPromptDialog";
import { WslAdd } from "./WslAdd";

const address = ({ host, username, port }: SshComputer) =>
  `${username === null ? "" : `${username}@`}${host}${port === null ? "" : `:${port}`}`;

const statusText = ({ status }: SshComputer) =>
  status === "connected" ? msg("phone_access.connected") : msg(`computer_links.ssh.status.${status}`);

/** The computers that Skynet reaches by SSH, the Linux systems in WSL, and the ways to add one. */
export function SshComputers({
  ssh,
  refused,
  looks,
  onRemove,
  actions,
}: {
  ssh: Ssh;
  /** The organization allows no links: only the way to end one stays. */
  refused: boolean;
  looks: Readonly<Record<string, { kind?: ComputerKind; name?: string } | undefined>>;
  onRemove: (computer: SshComputer) => void;
  /** What else the person can do with a connected computer. */
  actions: (computer: SshComputer) => React.ReactNode;
}) {
  const { state, failed, retry, reconnect } = ssh;
  return (
    <>
      {(!refused || (state?.computers.length ?? 0) > 0) && (
        <SettingsRow icon={Desktop} label={msg("computer_links.ssh.title")} description={msg("computer_links.ssh.hint")}>
          {state && !refused && (
            <SshAddDialog ssh={ssh} adding={state.adding?.wsl ? null : state.adding} covered={state.prompt !== null} />
          )}
        </SettingsRow>
      )}
      {state && !refused && <WslAdd ssh={ssh} adding={state.adding?.wsl ? state.adding : null} />}
      {failed && (
        <InlineErrorRow
          message={msg("computer_links.load_failed")}
          action={<RetryIconButton label={msg("notifications.retry")} onClick={retry} />}
        />
      )}
      {state && state.computers.length > 0 && (
        <RowList className="ps-7">
          {state.computers.map((computer) => {
            const name = looks[computer.environmentId]?.name ?? computer.name;
            return (
              <React.Fragment key={computer.environmentId}>
                <ComputerRow
                  name={name}
                  kind={looks[computer.environmentId]?.kind}
                  detail={
                    <>
                      {statusText(computer)} · <bdi dir="ltr">{address(computer)}</bdi>
                    </>
                  }
                  onRemove={() => onRemove({ ...computer, name })}
                >
                  {computer.status === "connected" && actions(computer)}
                  {!refused && (computer.status === "offline" || computer.status === "needs_password") && (
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-label={msg("computer_links.ssh.reconnect_aria", { name })}
                      onClick={() => void reconnect(computer.environmentId)}
                    >
                      {msg("computer_links.ssh.reconnect")}
                    </Button>
                  )}
                </ComputerRow>
                {computer.status === "offline" && computer.problem && (
                  <SshFailureText host={computer.host} failure={computer.problem} />
                )}
              </React.Fragment>
            );
          })}
        </RowList>
      )}
      <SshPromptDialog ssh={ssh} prompt={state?.prompt ?? null} />
    </>
  );
}
