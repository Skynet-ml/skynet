"use client";

import { ClaudeCode } from "@lobehub/icons";
import type { CliProvider } from "@/shared/lib/cli-providers";
import { HarnessLogo } from "@/shared/ui/harness-logo";

/**
 * The brand mark of a subscription CLI: Claude Code, Codex or Antigravity, not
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
