import type { LinkAccess, LinkProblem } from "@/features/local-engine/types";
import { CHAT_MODE_LABEL } from "@/shared/lib/chat-mode";
import { msg } from "@/shared/lib/messages";

/** The most that a computer or an app may do, in the words of the permission modes. */
export function accessLabel(access: LinkAccess): string {
  switch (access) {
    case "read-only":
      return msg("settings.mcp.apps.access.read");
    case "approval-required":
      return CHAT_MODE_LABEL.supervised();
    case "auto-accept-edits":
      return CHAT_MODE_LABEL.auto_accept_edits();
    case "auto":
      return CHAT_MODE_LABEL.auto();
    case "full-access":
      return CHAT_MODE_LABEL.full_access();
  }
}

const PROBLEMS: readonly unknown[] = [
  "not_a_code",
  "unreachable",
  "code_refused",
  "old_app",
  "self",
  "disabled",
] satisfies LinkProblem[];

/** Why a link was not made, and what helps. */
export const problemText = (reason: unknown): string =>
  msg(`computer_links.problem.${PROBLEMS.includes(reason) ? (reason as LinkProblem) : "unknown"}`);
