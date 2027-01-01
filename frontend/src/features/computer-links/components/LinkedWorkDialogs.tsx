"use client";

import * as React from "react";

import { MovedChatDialog } from "@/features/machine-handoff/moved-chat";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Bone } from "@/shared/ui/skeleton";

// Settings must not load the chat panel and the setup until the person opens one of these.
const LinkedSchedules = React.lazy(() => import("@/features/agent-panel/linked-schedules"));
const ProjectImport = React.lazy(() => import("@/features/experience/project-import"));

interface Props {
  environmentId: string;
  name: string;
  onClose: () => void;
}

/** The scheduled tasks of a linked computer. They run there, and the computer answers live. */
export function LinkedSchedulesDialog({ environmentId, name, onClose }: Props) {
  const [chat, setChat] = React.useState<string | null>(null);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-xl">
        <DialogTitleRow
          title={msg("computer_links.schedules.title", { name })}
          description={msg("computer_links.schedules.description")}
        />
        <div className="max-h-[60vh] overflow-y-auto edge-fade-y">
          <React.Suspense fallback={<Bone className="h-5 w-40" />}>
            <LinkedSchedules environmentId={environmentId} name={name} onOpenChat={setChat} />
          </React.Suspense>
        </div>
        {chat && (
          <MovedChatDialog
            key={chat}
            chatId={chat}
            machine={name}
            open
            onOpenChange={(next) => !next && setChat(null)}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

/** Imports the old CLI sessions of a linked computer. The new chats are on that computer. */
export function LinkedImportDialog({ environmentId, name, onClose }: Props) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-xl">
        <DialogTitleRow
          title={msg("computer_links.import.title", { name })}
          description={msg("computer_links.import.description")}
        />
        <React.Suspense fallback={<Bone className="h-5 w-40" />}>
          <ProjectImport environmentId={environmentId} />
        </React.Suspense>
      </DialogContent>
    </Dialog>
  );
}
