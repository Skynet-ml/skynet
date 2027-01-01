"use client";

import { msg, type MessageKey } from "@/shared/lib/messages";
import type { CliProvider, UsageCli } from "@/shared/lib/cli-providers";
import { ProviderLogo } from "@/shared/ui/provider-logo";

const LOGO_SLUGS: Record<UsageCli, string> = {
  codex: "codex-cli",
  claude: "claude-code",
  antigravity: "antigravity",
  droid: "acp:factory-droid",
};

/**
 * The brand mark of a coding-agent CLI: Claude Code, Codex or Antigravity, not
 * the lab of a model it runs.
 */
export function CliLogo({ cli, size = 16 }: { cli: UsageCli; size?: number }) {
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

export function cliLabel(cli: UsageCli): string {
  // A brand name, so it is the same in every language.
  return cli === "droid" ? "Factory Droid" : msg(CLI_LABEL_KEYS[cli]);
}
