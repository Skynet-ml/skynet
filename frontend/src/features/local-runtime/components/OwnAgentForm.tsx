"use client";

/* The form that adds an ACP agent which the user runs with their own command. */

import * as React from "react";
import { toast } from "react-toastify";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { Disclosure } from "@/shared/ui/disclosure";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { BusyLabel } from "@/shared/ui/spinner";
import type { useHostCliProviders } from "../hooks/use-host-cli-providers";
import { FieldError } from "./CliSettingsFields";
import { announceChange } from "./ProviderSetup";

const COMMAND_FIELD = {
  dir: "ltr" as const,
  autoComplete: "off",
  autoCapitalize: "none",
  spellCheck: false,
  className: "font-mono",
};

export function OwnAgentForm({
  addOwn,
  onAdded,
}: {
  addOwn: ReturnType<typeof useHostCliProviders>["addOwn"];
  onAdded: (id: string) => void;
}) {
  const id = React.useId();
  const [open, setOpen] = React.useState(false);
  const [name, setName] = React.useState("");
  const [command, setCommand] = React.useState("");
  const [args, setArgs] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await addOwn({
        name: name.trim(),
        command: command.trim(),
        // Each line is one argument as it is: no shell splits it or reads its quotes.
        args: args.split("\n").filter((line) => line.trim()),
      });
      if ("refused" in result) {
        setError(
          msg(
            result.refused === "local_command"
              ? "local_providers.own.error.command"
              : "local_providers.own.error.agent",
          ),
        );
        return;
      }
      toast.success(formatMsg("local_providers.wizard.added", { name: name.trim() }));
      setName("");
      setCommand("");
      setArgs("");
      setOpen(false);
      announceChange();
      onAdded(result.id);
    } catch (failure) {
      setError(userErrorMessage(failure, msg("local_providers.wizard.save_failed")));
    } finally {
      setBusy(false);
    }
  };
  const described = {
    "aria-invalid": error !== null || undefined,
    "aria-describedby": error ? `${id}-error` : undefined,
  };

  return (
    <Disclosure
      id={`${id}-form`}
      label={msg("local_providers.own.title")}
      open={open}
      onOpenChange={setOpen}
    >
      <form
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy && name.trim() && command.trim()) void submit();
        }}
      >
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-name`}>{msg("local_providers.own.name")}</Label>
          <Input
            {...described}
            id={`${id}-name`}
            dir="auto"
            autoComplete="off"
            maxLength={80}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-command`}>{msg("local_providers.own.command")}</Label>
          <Input
            {...COMMAND_FIELD}
            {...described}
            id={`${id}-command`}
            value={command}
            onChange={(event) => setCommand(event.target.value)}
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-args`}>{msg("local_providers.own.args")}</Label>
          <Textarea
            {...COMMAND_FIELD}
            {...described}
            id={`${id}-args`}
            rows={2}
            value={args}
            onChange={(event) => setArgs(event.target.value)}
          />
        </div>
        <FieldError id={`${id}-error`}>{error}</FieldError>
        <Button
          type="submit"
          size="sm"
          className="self-end"
          disabled={busy || !name.trim() || !command.trim()}
        >
          <BusyLabel busy={busy} name="own-agent-add">
            {msg("local_providers.wizard.add")}
          </BusyLabel>
        </Button>
      </form>
    </Disclosure>
  );
}
