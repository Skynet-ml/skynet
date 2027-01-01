"use client";

import { useSearchParams } from "next/navigation";
import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { WorkflowsApi } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { EmptyState } from "@/shared/ui/empty-state";
import { FlowArrow } from "@/shared/ui/icons";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { useRunView } from "../hooks/use-run-view";
import { useWorkflowFiles, useWorkflowList } from "../hooks/use-workflows";
import type { FileActions, OpenItem, WorkflowFile } from "../types";
import { Workflows } from "./Workflows";

type Change = Awaited<ReturnType<WorkflowsApi["saveFile"]>>;

/** Workflows do nothing until the user turns them on. */
export function WorkflowsOff({ turnOn }: { turnOn: () => Promise<void> }) {
  const [busy, setBusy] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/workflows/enabled");
  return (
    <EmptyState
      variant="compact"
      icon={FlowArrow}
      title={msg("workflows.off")}
      description={msg("workflows.empty_files_more")}
      action={
        may
          ? {
              label: msg("workflows.turn_on"),
              loading: busy,
              onClick: () => {
                setBusy(true);
                void turnOn()
                  .catch(() => toast.error(msg("workflows.turn_on_failed")))
                  .finally(() => setBusy(false));
              },
            }
          : undefined
      }
    />
  );
}

/** The workflows of this Mac: their runs, questions and files. `?run=<id>` opens a run. */
export function WorkflowsPage() {
  const { list, load, turnOn, turnOff, reload } = useWorkflowList();
  const files = useWorkflowFiles(load === "ready", list?.filesRevision);
  const linked = useSearchParams().get("run");
  const [open, setOpen] = React.useState<OpenItem | null>(linked ? { kind: "run", id: linked } : null);
  const [seen, setSeen] = React.useState(linked);
  if (linked !== seen) {
    setSeen(linked);
    if (linked) setOpen({ kind: "run", id: linked });
  }
  const view = useRunView(list, open?.kind === "run" ? open.id : null, (id) =>
    setOpen({ kind: "run", id }),
  );
  const [refused, setRefused] = React.useState<Pick<WorkflowFile, "name" | "problems"> | null>(null);

  if (load === "off") return <WorkflowsOff turnOn={turnOn} />;

  const names = files.files?.files.map(({ name }) => name) ?? [];
  const actions: FileActions = {
    saveFile: async (name, source) => {
      setRefused(null);
      // Two files cannot define one workflow, so a new file gives its own name to the one in it.
      const text = names.includes(name)
        ? source
        : source.replace('"my-workflow"', JSON.stringify(name.replace(/\.\w+$/, "")));
      const { saved, problems } = await engineCall<Change>("workflows", "saveFile", name, text);
      if (saved) await files.read();
      else setRefused({ name, problems: toProblems(problems) });
      return saved;
    },
    startRun: async (name, input) => {
      const id = await engineCall<string>("workflows", "start", name, ...(input ? [input] : []));
      setOpen({ kind: "run", id });
    },
    turnOff,
    deleteFile: (name) =>
      void engineCall<Change>("workflows", "deleteFile", name).then(
        ({ saved }) => {
          if (saved) return files.read();
          toast.error(msg("workflows.delete_refused", { file: name }));
        },
        () => toast.error(msg("workflows.delete_failed", { file: name })),
      ),
  };

  return (
    <Workflows
      runs={view.runs}
      questions={view.questions}
      files={(files.files?.files ?? []).map((file) => ({
        ...file,
        workflows: file.workflows.map((name) => ({
          name,
          triggers: [...(list?.workflows.find((each) => each.name === name)?.triggers ?? [])],
        })),
        problems: toProblems(file.problems),
      }))}
      refused={refused}
      directory={files.files?.directory ?? ""}
      template={files.files?.template ?? ""}
      load={load === "ready" ? files.load : load}
      onReload={load === "failed" ? reload : files.retry}
      open={open}
      onOpen={setOpen}
      detail={view.detail}
      detailLoad={view.load}
      actions={{ ...view.actions, ...actions }}
    />
  );
}

const toProblems = (problems: Change["problems"]) =>
  problems.map(({ message, line }) => ({ message, line: line ?? undefined }));
