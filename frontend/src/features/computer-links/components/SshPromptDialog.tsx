"use client";

import * as React from "react";

import type { SshComputersState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Input } from "@/shared/ui/primitives/input";
import type { SshComputers } from "../hooks/use-ssh-computers";

type Prompt = NonNullable<SshComputersState["prompt"]>;

function Question({ ssh, prompt }: { ssh: SshComputers; prompt: Prompt }) {
  const [secret, setSecret] = React.useState("");
  const [sending, setSending] = React.useState(false);
  const [over, setOver] = React.useState(false);
  const label = msg("computer_links.ssh.prompt.label");
  const problem = over ? msg("computer_links.ssh.prompt.over") : prompt.attempt > 1 ? msg("computer_links.ssh.prompt.again") : null;
  const send = async () => {
    setSending(true);
    setOver(!(await ssh.answer(prompt.id, secret)));
    setSecret("");
    setSending(false);
  };
  return (
    <ConfirmDialog
      open
      onOpenChange={(next) => !next && void ssh.dismissPrompt(prompt.id)}
      title={msg("computer_links.ssh.prompt.title")}
      description={msg("computer_links.ssh.prompt.description", {
        destination: prompt.username === null || prompt.destination.includes("@") ? prompt.destination : `${prompt.username}@${prompt.destination}`,
      })}
      confirmLabel={msg("computer_links.ssh.prompt.confirm")}
      cancelLabel={msg("computer_links.cancel")}
      confirmDisabled={!secret}
      pending={sending}
      pendingName="ssh-sign-in"
      onConfirm={() => void send()}
    >
      <form
        className="flex min-w-0 flex-col gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (secret && !sending) void send();
        }}
      >
        <Input
          type="password"
          autoComplete="off"
          dir="ltr"
          autoFocus
          value={secret}
          disabled={sending}
          onChange={(event) => setSecret(event.target.value)}
          aria-label={label}
          placeholder={label}
        />
        {problem && <InlineErrorRow message={problem} />}
      </form>
    </ConfirmDialog>
  );
}

/** Asks for the password that `ssh` waits for. Each question starts empty. */
export function SshPromptDialog({ ssh, prompt }: { ssh: SshComputers; prompt: Prompt | null }) {
  return prompt && <Question key={prompt.id} ssh={ssh} prompt={prompt} />;
}
