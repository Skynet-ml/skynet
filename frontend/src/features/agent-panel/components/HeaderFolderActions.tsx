"use client";

/** The header's controls for the folder of an engine chat: its Git actions, and the move to another project. */

import * as React from "react";
import { toast } from "react-toastify";

import { useOwnFolderPicker } from "@/features/computer-links/wsl-folders";
import { engineCall, keepEngineWatch } from "@/features/local-engine";
import { noteEngineChat } from "@/features/local-engine/chats";
import {
  EngineGitCard,
  engineMsg,
  gitSteps,
  hasWork,
  type QuickGitStep,
  type RepositoryGitStatus,
} from "@/features/local-engine/files";
import type { ChatSnapshot } from "@/features/local-engine/types";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CaretDown, Folder, FolderDashed, FolderOpen, GitBranch } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { BusyLabel } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { workspaceKey, workspaceShortName, type ChatWorkspace } from "../lib/chat-workspace";
import type { ConversationSummary } from "../lib/conversation-api";

/**
 * A button that runs the next Git step of the chat's folder, and one that opens the same card as the Details panel.
 *
 * The caller keys it with the chat, so another chat starts empty.
 */
export function HeaderGitActions({ chatId, onOpenPull }: { chatId: string; onOpenPull: (url: string) => boolean }) {
  const [repositories, setRepositories] = React.useState<readonly RepositoryGitStatus[]>([]);
  React.useEffect(
    () =>
      keepEngineWatch<readonly RepositoryGitStatus[]>("git", "watchRepositories", [chatId], setRepositories, (error) => {
        // A lost connection comes back. After another error, old steps must not stay.
        if (error.code !== "disconnected") setRepositories([]);
      }),
    [chatId],
  );
  const [shown, setShown] = React.useState(false);
  const [quick, setQuick] = React.useState<QuickGitStep | null>(null);
  const [busy, setBusy] = React.useState(false);
  const onRun = React.useCallback((state: "working" | "failed" | "done" | null) => {
    setBusy(state === "working");
    if (state === "failed") setShown(true);
  }, []);
  const mayGit = usePairedMay("POST /local/engine/v1/git/run");
  if (!repositories.length) return null;
  const open = repositories.filter(({ status }) => hasWork(status));
  const next = repositories.length === 1 ? repositories[0] : open.length === 1 ? open[0] : null;
  // Without a branch the commit belongs to nothing, so the card must say it first.
  const step = next && (next.status.branch || !next.status.isRepository) ? gitSteps(next.status)[0] : undefined;
  return (
    <Popover
      open={shown}
      onOpenChange={(open) => {
        setShown(open);
        if (open) setQuick(null);
      }}
    >
      <div className="flex items-center">
        {next && step && (
          <Button
            variant="ghost"
            size="xs"
            disabled={busy || !mayGit}
            className="text-muted-foreground hover:text-foreground"
            onClick={() => {
              setQuick({ path: next.path, step });
              setShown(true);
            }}
          >
            <GitBranch className="size-3.5" aria-hidden="true" />
            <BusyLabel busy={busy} name="header-git">
              {engineMsg(`local_engine.git.${step}`)}
            </BusyLabel>
          </Button>
        )}
        <PopoverTrigger asChild>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={engineMsg("local_engine.git.more")}
            className="text-muted-foreground hover:text-foreground data-[state=open]:bg-accent/60 data-[state=open]:text-foreground"
          >
            {step ? (
              <CaretDown className="size-3" aria-hidden="true" />
            ) : (
              <GitBranch className="size-3.5" aria-hidden="true" />
            )}
          </Button>
        </PopoverTrigger>
      </div>
      {/* A closed card stays while its action works, so a second one cannot start and a failure still shows. */}
      <PopoverContent
        align="end"
        forceMount={busy || undefined}
        className={cn("w-96 py-2", busy && "data-[state=closed]:hidden")}
      >
        <EngineGitCard chatId={chatId} quick={quick} onRun={onRun} onOpenPull={onOpenPull} />
      </PopoverContent>
    </Popover>
  );
}

/**
 * The menu that moves a chat to another project, to another folder in its project, or out of all projects.
 * The files stay where they are.
 *
 * Args:
 *   chatId: The engine's chat.
 *   current: The chat's project now.
 *   chats: The loaded chats; their folders are the projects to choose from.
 *   busy: True while the agent works; the engine then refuses the move.
 *   onMoved: Saves the new project in the chat's row.
 */
export function MoveProjectMenu({
  chatId,
  current,
  chats,
  busy,
  onMoved,
}: {
  chatId: string;
  current: ChatWorkspace | null;
  chats: readonly ConversationSummary[];
  busy: boolean;
  onMoved: (chatId: string, workspace: ChatWorkspace) => void;
}) {
  const mayMove = usePairedMay("POST /local/engine/v1/threads/moveToProject");
  const [moving, setMoving] = React.useState(false);
  const pickOwnFolder = useOwnFolderPicker(JSON.stringify([chatId, current]));
  const projects = new Map<string, ChatWorkspace>();
  for (const { workspace } of [...chats].sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt)))
    if (workspace?.provider === "local" && workspace.path && !projects.has(workspaceKey(workspace)))
      projects.set(workspaceKey(workspace), { provider: "local", repository: null, path: workspace.path });
  if (current) projects.delete(workspaceKey(current));

  /** The engine alone knows the folder of a chat without a project or outside its project's folder. */
  const run = async (
    method: "moveToProject" | "moveToFolder" | "leaveProject",
    project: ChatWorkspace | null,
    folder?: string | null,
  ) => {
    setMoving(true);
    try {
      await engineCall("threads", method, chatId, ...(folder ? [folder] : []));
      if (project) onMoved(chatId, project);
      toast.success(msg("agent.move_project.done"));
      const { chat } = await engineCall<ChatSnapshot>("threads", "get", chatId);
      noteEngineChat(chat);
    } catch {
      toast.error(msg("agent.move_project.failed"));
    } finally {
      setMoving(false);
    }
  };
  const move = (workspace: ChatWorkspace) => run("moveToProject", workspace, workspace.path);
  const pick = async (then: (path: string) => Promise<void>) => {
    try {
      const path = await pickOwnFolder("agent.workspace.linux_new_chat");
      if (path) await then(path);
    } catch {
      toast.error(msg("submit.v2.repo.folder.pick_failed"));
    }
  };
  return (
    <DropdownMenu>
      <TooltipButton tooltip={msg("agent.move_project.label")}>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="icon-xs"
            disabled={busy || moving || !mayMove}
            aria-label={msg("agent.move_project.label")}
            className="text-muted-foreground hover:text-foreground"
          >
            <Folder className="size-3.5" aria-hidden="true" />
          </Button>
        </DropdownMenuTrigger>
      </TooltipButton>
      <DropdownMenuContent align="end" className="max-h-80 w-64">
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
          {msg("agent.move_project.hint")}
        </DropdownMenuLabel>
        {[...projects].map(([key, workspace]) => (
          <DropdownMenuItem key={key} title={`\u200e${workspace.path}`} onSelect={() => void move(workspace)}>
            <Folder aria-hidden="true" />
            <bdi className="min-w-0 truncate">{workspaceShortName(workspace)}</bdi>
          </DropdownMenuItem>
        ))}
        {projects.size > 0 && <DropdownMenuSeparator />}
        <DropdownMenuItem onSelect={() => void pick((path) => move({ provider: "local", repository: null, path }))}>
          <FolderOpen aria-hidden="true" />
          {msg("agent.workspace.choose_folder")}
        </DropdownMenuItem>
        {current && (
          <>
            <DropdownMenuItem onSelect={() => void pick((path) => run("moveToFolder", null, path))}>
              <FolderOpen aria-hidden="true" />
              {msg("agent.move_project.other_folder")}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => void run("leaveProject", null)}>
              <FolderDashed aria-hidden="true" />
              {msg("agent.workspace.none")}
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
