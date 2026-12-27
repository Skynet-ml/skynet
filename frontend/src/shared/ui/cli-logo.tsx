"use client";

import { msg, type MessageKey } from "@/shared/lib/messages";
import type { CliProvider } from "@/shared/lib/cli-providers";
import { ProviderLogo } from "@/shared/ui/provider-logo";

const LOGO_SLUGS: Record<CliProvider, string> = {
  codex: "codex-cli",
  claude: "claude-code",
  antigravity: "antigravity",
};

/**
 * The brand mark of a coding-agent CLI: Claude Code, Codex or Antigravity, not
 * the lab of a model it runs.
 */
export function CliLogo({ cli, size = 16 }: { cli: CliProvider; size?: number }) {
  return (
    <span aria-hidden="true" dir="ltr" className="inline-flex shrink-0">
      <ProviderLogo slug={LOGO_SLUGS[cli]} size={size} />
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
