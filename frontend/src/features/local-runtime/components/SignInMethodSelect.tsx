"use client";

/* The "Sign-in method" dropdown over the sign-in terminal, for a CLI with more than one way to sign in. */

import * as React from "react";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

/** The names Skynet translates, by method id; an agent's own method shows its name as sent. */
const METHOD_NAMES: Readonly<Record<string, MessageKey>> = {
  "claude-subscription": "cli_settings.signInMethod.claude_subscription",
  "anthropic-console": "cli_settings.signInMethod.anthropic_console",
  sso: "cli_settings.signInMethod.sso",
  chatgpt: "cli_settings.signInMethod.chatgpt",
  "chatgpt-device-code": "cli_settings.signInMethod.chatgpt_device_code",
  "api-key": "cli_settings.signInMethod.api_key",
  github: "cli_settings.signInMethod.github",
  enterprise: "cli_settings.signInMethod.enterprise",
  "oauth-personal": "cli_settings.signInType.oauth_personal",
  "oauth-business": "cli_settings.signInType.oauth_business",
  "gemini-api-key": "cli_settings.signInType.gemini_api_key",
  "agent-platform": "cli_settings.signInType.agent_platform",
};

/** Skynet's own first row for an agent that sends its methods: the agent picks. */
const PROVIDER_DEFAULT = "provider-default";

export function SignInMethodSelect({
  value,
  methods,
  translated = true,
  error,
  onChange,
}: {
  value: string;
  methods: ReadonlyArray<{ id: string; name?: string; description?: string | null }>;
  /** False for an agent whose method ids are its own, so an equal id does not take Skynet's name. */
  translated?: boolean;
  error?: string | null;
  onChange: (id: string) => void;
}) {
  const id = React.useId();
  return (
    <div className="flex flex-col gap-1.5">
      {/* Not a <label>: a click on its full-width line would open the menu. */}
      <span id={`${id}-label`} className="text-sm font-medium">
        {msg("cli_settings.signInMethod.title")}
      </span>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger
          size="sm"
          aria-labelledby={`${id}-label`}
          aria-describedby={error ? `${id}-error` : undefined}
          className={cn(TOUCH_FIELD_SM, "w-full min-w-0")}
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {methods.map((method) => {
            const key =
              method.id === PROVIDER_DEFAULT
                ? "cli_settings.signInMethod.provider_default"
                : translated
                  ? METHOD_NAMES[method.id]
                  : undefined;
            return (
              <SelectItem key={method.id} value={method.id}>
                <span className="flex min-w-0 items-baseline gap-2">
                  <span className="shrink-0" dir="auto">
                    {key ? msg(key) : (method.name ?? method.id)}
                  </span>
                  {method.description && (
                    <span className="truncate text-xs font-normal text-muted-foreground" dir="auto">
                      {method.description}
                    </span>
                  )}
                </span>
              </SelectItem>
            );
          })}
        </SelectContent>
      </Select>
      {error && (
        <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
