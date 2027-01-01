"use client";

import * as React from "react";

import { providerOfEngineAccount } from "@/features/local-runtime";
import { formatReset } from "@/features/local-usage";
import { useLocale } from "@/shared/providers/locale-provider";
import { cliModelName, runCliLabel } from "@/shared/lib/cli-providers";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Gauge, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import type { NewChatFallback } from "../hooks/use-new-chat-model";

const DISMISSED_KEY = "skynet:fallback-model-dismissed";

function dismissedWindow(): string | null {
  try {
    return localStorage.getItem(DISMISSED_KEY);
  } catch {
    return null;
  }
}

/** Above the message box of a new chat: the default model has no usage left, so the chat starts with the fallback model. */
export function FallbackModelNote({
  fallback,
  models,
  onUse,
  className,
}: {
  fallback: NewChatFallback;
  models: ReadonlyArray<{ value: string; label: string }>;
  onUse: (model: string) => void;
  className?: string;
}) {
  const { locale } = useLocale();
  const [dismissed, setDismissed] = React.useState(dismissedWindow);
  // A closed note stays closed until the account runs out again.
  const usage = `${fallback.account}:${fallback.resetsAt ?? ""}`;
  if (dismissed === usage) return null;
  const nameOf = (value: string) => {
    const row = models.find((each) => each.value === value);
    return row && cliModelName(value, row.label);
  };
  const usual = fallback.usual && nameOf(fallback.usual);
  const cli = runCliLabel(providerOfEngineAccount(fallback.account));
  const time = fallback.resetsAt && formatReset(fallback.resetsAt, locale);
  const dismiss = () => {
    setDismissed(usage);
    try {
      localStorage.setItem(DISMISSED_KEY, usage);
    } catch {
      // The note then stays closed only on this page.
    }
  };
  return (
    <div className={className}>
      <div role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
        <Gauge className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="min-w-0 flex-1">
          {formatMsg("agent.fallback_model.using", { model: nameOf(fallback.model) ?? "" })}{" "}
          {time
            ? formatMsg("agent.fallback_model.used_up_until", { cli, time })
            : formatMsg("agent.fallback_model.used_up", { cli })}
        </span>
        {usual && (
          <Button type="button" variant="outline" size="xs" onClick={() => onUse(fallback.usual!)}>
            {formatMsg("agent.fallback_model.use", { model: usual })}
          </Button>
        )}
        <Button type="button" variant="ghost" size="icon-xs" aria-label={msg("shared.dismiss")} onClick={dismiss}>
          <X aria-hidden="true" />
        </Button>
      </div>
    </div>
  );
}
