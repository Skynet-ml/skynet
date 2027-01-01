"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { EmptyState } from "@/shared/ui/empty-state";
import { FlowArrow, WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { useRunView } from "../hooks/use-run-view";
import { useRunOfChat, useWorkflowList } from "../hooks/use-workflows";
import { CliWorkflows, useCliWorkflows } from "./CliWorkflows";
import { RowBones } from "./parts";
import { ChatWorkflow } from "./Workflows";
import { WorkflowsOff } from "./WorkflowsPage";

/**
 * The workflows that the CLI of a chat ran, and the run that the chat belongs to, in the pane beside it.
 * `shown` is false while that pane is closed.
 */
export function ChatRun({ chatId, shown = true }: { chatId: string; shown?: boolean }) {
  const cli = useCliWorkflows(chatId, shown);
  if (!cli.data?.length) return <RunOfChat chatId={chatId} />;
  return (
    <div className="flex h-full min-h-0 flex-col overflow-y-auto">
      <CliWorkflows chatId={chatId} workflows={cli.data} shown={shown} onChange={() => void cli.reload()} />
      <RunOfChat chatId={chatId} quiet />
    </div>
  );
}

/** `quiet`: the pane shows something else, so it needs no words about a run that is not there. */
function RunOfChat({ chatId, quiet = false }: { chatId: string; quiet?: boolean }) {
  const { list, load, turnOn, reload } = useWorkflowList();
  // A new run can take the chat in.
  const runIds = list?.runs.map(({ id }) => id).join();
  const chat = useRunOfChat(load === "ready" ? chatId : null, runIds);
  // The parent or a nested run that the user opened here.
  const [picked, setPicked] = React.useState<string | null>(null);
  const shown = picked ?? chat.run;
  const view = useRunView(list, shown, (id) => setPicked(id === chat.run ? null : id));
  const run = view.runs.find(({ id }) => id === shown);

  if (load === "off") return quiet ? null : <WorkflowsOff turnOn={turnOn} />;
  const failed = load === "failed" || chat.load === "failed" || (shown && !run && view.load === "failed");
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
            else view.actions.reloadRun(shown ?? "");
          },
        }}
      />
    );
  }
  if (chat.load === "ready" && !shown) {
    if (quiet) return null;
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
      onBack={picked ? () => setPicked(null) : undefined}
    />
  );
}
