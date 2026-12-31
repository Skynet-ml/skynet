/** The accounts of a chat's CLI as the model menu shows them: the rows, and the line under them. */
import { runCliLabel } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import type { ModelMenuAccounts } from "@/shared/ui/agent/composer-model-menu";
import { cliAccountName } from "../hooks/use-cli-accounts";
import type { ChatAccount, CliAccounts } from "./cli-accounts";
import { accountColor } from "./engine-accounts";
import { accountContinues } from "./engine-models";

/** The rows, with a mark on each other account that goes on with the chat's session. */
export function chatAccountRows(
  provider: string,
  data: CliAccounts | null,
  account: ChatAccount | null,
): ModelMenuAccounts["rows"] {
  const present = data?.chat[provider];
  return (account?.rows ?? []).map((row, _, all) => ({
    ...row,
    name: cliAccountName(row, all),
    color: accountColor(provider, row.id),
    continues: Boolean(present && row.id !== present && accountContinues(provider, present, row.id)),
  }));
}

/** What a switch does, or why the user must choose. Null when there is nothing to say. */
export function chatAccountNote(
  provider: string,
  data: CliAccounts | null,
  account: ChatAccount | null,
): string | null {
  if (!account) return msg("cli_accounts.load_failed");
  if (account.unreadable) return msg("cli_accounts.menu.unreadable");
  if (!account.current) return msg("cli_accounts.menu.removed");
  if (!account.switches) return null;
  const present = data?.chat[provider];
  return msg(
    present && accountContinues(provider, present, account.current.id)
      ? "cli_accounts.menu.switch_continues"
      : "cli_accounts.menu.switch",
    { cli: runCliLabel(provider), name: cliAccountName(account.current, account.rows) },
  );
}
