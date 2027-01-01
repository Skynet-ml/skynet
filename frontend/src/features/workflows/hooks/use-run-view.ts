import { useRouter } from "next/navigation";
import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { WorkflowList } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import { toQuestion, toRun, toStep } from "../lib/engine";
import type { RunActions, WorkflowRunDetail } from "../types";
import { useRunDetail } from "./use-workflows";

/** The runs of the list with the full text of the open one, its questions, and what the user can do. */
export function useRunView(
  list: WorkflowList | null,
  openId: string | null,
  openRun: (runId: string) => void,
) {
  const router = useRouter();
  const row = list?.runs.find(({ id }) => id === openId);
  const asked = list?.questions.filter(({ runId }) => runId === openId).map(({ name }) => name);
  const { detail, load, read, retry } = useRunDetail(openId, JSON.stringify([row, asked]));

  const open = list?.questions ?? [];
  const answered = detail?.questions.filter(({ answer }) => answer) ?? [];
  // The list can still have a question that the newer detail shows as answered.
  const isAnswered = (runId: string, name: string) =>
    answered.some((question) => question.runId === runId && question.name === name);
  const questions = [
    ...open.filter(({ runId, name }) => !isAnswered(runId, name)),
    ...answered,
  ].map(toQuestion);
  const waits = (id: string) => questions.some(({ runId, answer }) => runId === id && !answer);

  const infos = [...(list?.runs ?? [])];
  // The list can leave out an old run that a chat still belongs to.
  if (detail && detail.run.id === openId && !row) infos.push(detail.run);
  const runs = infos.map((run) => {
    const full = detail?.run.id === run.id ? detail.run : undefined;
    return toRun({ ...run, result: full?.result ?? run.result }, waits(run.id));
  });

  const shown = React.useMemo<WorkflowRunDetail | null>(
    () =>
      detail && {
        steps: detail.steps.map(toStep),
        links: [...detail.links],
        // The list is newer than the detail, but it can leave out an old run.
        children: detail.children.map((child) => {
          const now = list?.runs.find(({ id }) => id === child.id) ?? child;
          return toRun(now, list?.questions.some(({ runId }) => runId === child.id) ?? false);
        }),
        parent: detail.parent ?? undefined,
      },
    [detail, list],
  );
  const act = (method: "resume" | "cancel") => (runId: string) =>
    void engineCall("workflows", method, runId).then(read, () =>
      toast.error(msg(`workflows.${method}_failed`)),
    );
  const actions: RunActions = {
    answer: async (runId, name, value, reason) => {
      await engineCall("workflows", "answer", runId, name, value, ...(reason ? [reason] : []));
      await read();
      return true;
    },
    resume: act("resume"),
    cancel: act("cancel"),
    openRun,
    openChat: (chatId) => router.push(chatHref(chatId)),
    reloadRun: retry,
  };
  return { runs, questions, detail: shown, load, actions };
}
