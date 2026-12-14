"use client";

import { ClaudeCode } from "@lobehub/icons";
import { msg, type MessageKey } from "@/shared/lib/messages";
import {
  CLI_PROVIDERS,
  HOST_CLI_DEFAULT,
  HOST_CLI_OFF,
  isCliProvider,
  type CliProvider,
} from "@/shared/lib/cli-providers";
import { HarnessLogo } from "@/shared/ui/harness-logo";
import { MagicWand } from "@/shared/ui/icons";

/**
 * The brand mark of a coding-agent CLI: Claude Code, Codex or Antigravity, not
 * the lab of a model it runs. `dir="ltr"` keeps the mark upright under RTL.
 */
export function CliLogo({ cli, size = 16 }: { cli: CliProvider; size?: number }) {
  // Select and segment rules resize every bare <svg>; an inline size opts the brand glyph out.
  const glyph = { className: "text-inherit", style: { width: size, height: size } };
  return (
    <span aria-hidden="true" dir="ltr" className="inline-flex shrink-0">
      {cli === "claude" ? (
        <ClaudeCode.Avatar size={size} iconClassName={glyph.className} iconStyle={glyph.style} />
      ) : (
        <HarnessLogo harness={cli === "antigravity" ? "antigravity_sdk" : "codex"} size={size} />
      )}
    </span>
  );
}

const CLI_LABEL_KEYS: Record<CliProvider, MessageKey> = {
  codex: "subscription.cli.codex",
  claude: "subscription.cli.claude",
  antigravity: "subscription.cli.antigravity",
};

export function cliLabel(cli: CliProvider): string {
  return msg(CLI_LABEL_KEYS[cli]);
}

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
