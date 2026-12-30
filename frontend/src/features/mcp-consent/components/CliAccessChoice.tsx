"use client";

import * as React from "react";

import { CHAT_MODE_DESCRIPTION, CHAT_MODE_LABEL, type ChatMode } from "@/shared/lib/chat-mode";
import { msg } from "@/shared/lib/messages";

export type CliAccess = "read" | "control";

function Choice({
  name,
  label,
  description,
  checked,
  disabled,
  onSelect,
}: {
  name: string;
  label: string;
  description: string;
  checked: boolean;
  disabled: boolean;
  onSelect: () => void;
}) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5 py-1 has-disabled:cursor-default">
      <input
        type="radio"
        name={name}
        checked={checked}
        disabled={disabled}
        onChange={onSelect}
        className="mt-0.5 size-4 shrink-0 accent-primary-fill outline-none focus-visible:ring-2 focus-visible:ring-ring"
      />
      <span className="min-w-0">
        <span className="block font-medium text-foreground">{label}</span>
        <span className="block text-xs text-muted-foreground">{description}</span>
      </span>
    </label>
  );
}

/** What the agent may do with the user's chats: read them, or control them up to a permission mode. */
export function CliAccessChoice({
  access,
  onAccessChange,
  modes,
  mode,
  onModeChange,
  disabled,
}: {
  access: CliAccess;
  onAccessChange: (access: CliAccess) => void;
  modes: ChatMode[];
  mode: ChatMode;
  onModeChange: (mode: ChatMode) => void;
  disabled: boolean;
}) {
  const id = React.useId();
  return (
    <div className="flex flex-col gap-3">
      <fieldset>
        <legend className="sr-only">{msg("mcp_consent.row_access")}</legend>
        <Choice
          name={`${id}-access`}
          label={msg("mcp_consent.access.read")}
          description={msg("mcp_consent.scope.chats_read")}
          checked={access === "read"}
          disabled={disabled}
          onSelect={() => onAccessChange("read")}
        />
        <Choice
          name={`${id}-access`}
          label={msg("mcp_consent.access.control")}
          description={msg("mcp_consent.scope.chats_control")}
          checked={access === "control"}
          disabled={disabled}
          onSelect={() => onAccessChange("control")}
        />
      </fieldset>
      {access === "control" && (
        <fieldset className="border-t border-border/60 pt-3">
          <legend className="sr-only">{msg("mcp_consent.max_mode")}</legend>
          <p className="pb-1 font-medium" aria-hidden="true">
            {msg("mcp_consent.max_mode")}
          </p>
          {modes.map((option) => (
            <Choice
              key={option}
              name={`${id}-mode`}
              label={CHAT_MODE_LABEL[option]()}
              description={CHAT_MODE_DESCRIPTION[option]()}
              checked={mode === option}
              disabled={disabled}
              onSelect={() => onModeChange(option)}
            />
          ))}
        </fieldset>
      )}
    </div>
  );
}
