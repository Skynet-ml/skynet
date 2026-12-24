"use client";

import ClaudeCode from "@lobehub/icons/es/ClaudeCode";
import { msg, type MessageKey } from "@/shared/lib/messages";
import type { CliProvider } from "@/shared/lib/cli-providers";
import { HarnessLogo } from "@/shared/ui/harness-logo";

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
