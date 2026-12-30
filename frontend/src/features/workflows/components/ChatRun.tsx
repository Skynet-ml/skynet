"use client";

import { msg } from "@/shared/lib/messages";
import { EmptyState } from "@/shared/ui/empty-state";
import { FlowArrow, WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { useRunView } from "../hooks/use-run-view";
import { useRunOfChat, useWorkflowList } from "../hooks/use-workflows";
import { RowBones } from "./parts";
import { ChatWorkflow } from "./Workflows";
import { WorkflowsOff } from "./WorkflowsPage";

/** The workflow run that a chat belongs to, in the pane beside it. */
export function ChatRun({ chatId }: { chatId: string }) {
  const { list, load, turnOn, reload } = useWorkflowList();
  // A new run can take the chat in.
  const runIds = list?.runs.map(({ id }) => id).join();
  const chat = useRunOfChat(load === "ready" ? chatId : null, runIds);
  const view = useRunView(list, chat.run);
  const run = view.runs.find(({ id }) => id === chat.run);

  if (load === "off") return <WorkflowsOff turnOn={turnOn} />;
  const failed = load === "failed" || chat.load === "failed" || (chat.run && !run && view.load === "failed");
  if (failed) {
    return (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={msg("workflows.run_failed")}
        action={{
          label: msg("workflows.retry"),
          onClick: () => {
            if (load === "failed") reload();
            else if (chat.load === "failed") chat.retry();
            else view.actions.reloadRun(chat.run ?? "");
          },
        }}
      />
    );
  }
  if (chat.load === "ready" && !chat.run) {
    return <EmptyState variant="compact" icon={FlowArrow} title={msg("workflows.chat_none")} />;
  }
  if (!run) return <LoadingState name="chat-workflow" skeleton={<RowBones />} />;
  return (
    <ChatWorkflow
      run={run}
      questions={view.questions}
      detail={view.detail}
      load={view.load}
      actions={view.actions}
    />
  );
}
