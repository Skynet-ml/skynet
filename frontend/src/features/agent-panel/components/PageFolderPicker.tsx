"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { answerFolder, folderQuestion, type FolderQuestion } from "@/shared/lib/page-folder-picker";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";

import { FolderBrowser } from "./FolderBrowser";

/** The dialog of `askPageFolder`. The app shell mounts it one time for a paired browser. */
export function PageFolderPicker() {
  const question = React.useSyncExternalStore(folderQuestion.subscribe, folderQuestion.get, () => null);
  const [taking, setTaking] = React.useState<FolderQuestion | null>(null);
  if (!question) return null;

  const pick = async (folder: string) => {
    setTaking(question);
    try {
      answerFolder(question, question.take ? await question.take(folder) : folder);
    } catch (error) {
      if (folderQuestion.get() !== question) return;
      toast.error(error instanceof EngineError ? error.message : msg("submit.v2.repo.folder.pick_failed"));
    } finally {
      setTaking((now) => (now === question ? null : now));
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && answerFolder(question, null)}>
      <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
        <DialogTitleRow title={msg("agent.workspace.folder_title")} />
        <FolderBrowser
          environmentId={null}
          disabled={taking === question}
          pickLabel={msg("agent.workspace.use_folder")}
          onPick={(folder) => void pick(folder)}
        />
      </DialogContent>
    </Dialog>
  );
}
