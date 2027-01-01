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

const ACCOUNT_PROBLEMS = {
  no_account: "computer_links.account.problem.no_account",
  wrong_code: "computer_links.account.problem.wrong_code",
  code_ended: "computer_links.account.problem.code_ended",
  more_steps: "computer_links.account.problem.more_steps",
  email_sign_in: "computer_links.account.problem.email_sign_in",
  other_account: "computer_links.account.problem.other_account",
  computer_offline: "computer_links.account.problem.offline",
  unreachable: "computer_links.account.problem.offline",
  code_refused: "computer_links.account.problem.refused",
  signed_out: "t3_connect.error.signed_out",
  service: "t3_connect.error.service",
} as const;

/** Why a computer of the account was not connected. No code is in play, so some reasons need other words. */
export const accountProblemText = (reason: unknown): string =>
  typeof reason === "string" && Object.hasOwn(ACCOUNT_PROBLEMS, reason)
    ? msg(ACCOUNT_PROBLEMS[reason as keyof typeof ACCOUNT_PROBLEMS])
    : problemText(reason);

/** Why a link was not made, and what helps. */
export const problemText = (reason: unknown): string =>
  msg(`computer_links.problem.${PROBLEMS.includes(reason) ? (reason as LinkProblem) : "unknown"}`);
