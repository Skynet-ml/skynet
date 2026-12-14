"use client";

import { MagicWand } from "@/shared/ui/icons";
import { CliLogo } from "@/shared/ui/cli-logo";
import type { CliProvider } from "@/features/billing";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { CLI_PROVIDERS, isCliProvider } from "../lib/subscription-model";

const CLI_LABEL_KEYS: Record<CliProvider, MessageKey> = {
  codex: "subscription.cli.codex",
  claude: "subscription.cli.claude",
  antigravity: "subscription.cli.antigravity",
};

export function cliLabel(cli: CliProvider): string {
  return msg(CLI_LABEL_KEYS[cli]);
}

// Radix Select cannot hold an empty value, so "no pick" and "off" have their own.
const HOST_CLI_DEFAULT = "default";
const HOST_CLI_OFF = "off";

/** The proposer's host CLI menu: the agent engine's default, off, then each supported CLI. */
export function hostCliChoices(): Array<{ value: string; label: string }> {
  return [
    { value: HOST_CLI_DEFAULT, label: msg("host_agent.cli.default") },
    { value: HOST_CLI_OFF, label: msg("host_agent.cli.off") },
    ...CLI_PROVIDERS.map((cli) => ({ value: cli, label: cliLabel(cli) })),
  ];
}

/**
 * One host CLI menu row. Each CLI shows its own brand mark. The default
 * follows the agent engine, which can be OpenRouter, so it shows the app's
 * default-choice wand instead.
 */
export function HostCliChoice({ value, label }: { value: string; label: string }) {
  if (value === HOST_CLI_OFF) return <>{label}</>;
  return (
    <span className="flex items-center gap-2">
      {isCliProvider(value) ? (
        <CliLogo cli={value} size={16} />
      ) : (
        <MagicWand className="size-4" aria-hidden="true" />
      )}
      <span>{label}</span>
    </span>
  );
}

/**
 * The host CLI menu's value. An explicit null is off; no pick, or a saved CLI
 * the app no longer offers, follows the agent engine.
 */
export function hostCliValue(saved: string | null | undefined): string {
  if (isCliProvider(saved)) return saved;
  return saved === null ? HOST_CLI_OFF : HOST_CLI_DEFAULT;
}
