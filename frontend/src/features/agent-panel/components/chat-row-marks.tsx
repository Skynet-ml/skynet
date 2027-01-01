import { useBranchPull } from "@/features/local-engine/chats";
import type { ChatPull } from "@/features/local-engine/types";
import { providerOfEngineAccount } from "@/features/local-runtime";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { formatMsg } from "@/shared/lib/messages";
import type { ChatRowValues } from "@/shared/ui/chat-row-details";
import { Target, Terminal, TreeStructure } from "@/shared/ui/icons";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { pullMark, StateIcon } from "@/shared/ui/pull-state";

import { chatPullLabel } from "../lib/chat-pull-label";
import type { ConversationSummary } from "../lib/conversation-api";

/** A small mark with one name for the pointer and for a screen reader. */
function Mark({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className="inline-flex max-w-[40%] shrink-0 items-center gap-1 text-[0.75rem] text-muted-foreground"
    >
      {children}
    </span>
  );
}

function PullMark({ pull }: { pull: ChatPull }) {
  return (
    <span title={chatPullLabel(pull)} className="inline-flex shrink-0">
      <StateIcon pull={pullMark(pull.state)} label={chatPullLabel(pull)} className="size-3.5" />
    </span>
  );
}

/** The mark of a chat whose branch has a pull request that the chat does not link to. */
function BranchPullMark({ chatId, url }: { chatId: string; url: string }) {
  const pull = useBranchPull(chatId, url);
  return pull && <PullMark pull={{ ...pull, others: 0, layers: null }} />;
}

/** What the engine's list says about a chat, as marks for its row. A chat without a fact has no mark for it. */
export function chatRowMarks({
  id,
  runningTerminals,
  runningSubagents,
  issues,
  account,
  earlierAccounts = [],
  pull,
  branchPull,
}: ConversationSummary): Pick<ChatRowValues, "terminals" | "subagents" | "issues" | "agent" | "pull"> {
  const provider = account && providerOfEngineAccount(account);
  // Two accounts of one CLI have the same logo and name, so the row shows that CLI once.
  const earlier = [...new Set(earlierAccounts.map(providerOfEngineAccount))].filter(
    (each) => each !== provider,
  );
  return {
    terminals: runningTerminals ? (
      <Mark label={formatMsg("sidebar.chats.terminals", { count: runningTerminals })}>
        <Terminal className="size-3.5 shrink-0" aria-hidden="true" />
        {runningTerminals > 1 && runningTerminals}
      </Mark>
    ) : null,
    subagents: runningSubagents ? (
      <Mark label={formatMsg("sidebar.chats.subagents", { count: runningSubagents })}>
        <TreeStructure className="size-3.5 shrink-0" aria-hidden="true" />
        {runningSubagents}
      </Mark>
    ) : null,
    issues: issues?.length ? (
      <Mark
        label={formatMsg("sidebar.chats.issues", {
          count: issues.length,
          issues: issues.map(({ key, title }) => `${key} ${title}`).join(", "),
        })}
      >
        <Target className="size-3.5 shrink-0" aria-hidden="true" />
        <span dir="ltr" className="min-w-0 truncate">
          {issues[0]!.key}
        </span>
        {issues.length > 1 && <span dir="ltr">+{issues.length - 1}</span>}
      </Mark>
    ) : null,
    agent: provider ? (
      <Mark
        label={
          earlier.length
            ? formatMsg("sidebar.chats.agent_before", {
                name: runCliLabel(provider),
                before: earlier.map(runCliLabel).join(", "),
              })
            : formatMsg("sidebar.chats.agent", { name: runCliLabel(provider) })
        }
      >
        {earlier.map((each) => (
          <span key={each} className="inline-flex shrink-0 opacity-40 grayscale">
            <ProviderLogo slug={each} size={12} />
          </span>
        ))}
        <ProviderLogo slug={provider} size={14} />
      </Mark>
    ) : null,
    pull: pull ? (
      <PullMark pull={pull} />
    ) : branchPull ? (
      <BranchPullMark chatId={id} url={branchPull} />
    ) : null,
  };
}
