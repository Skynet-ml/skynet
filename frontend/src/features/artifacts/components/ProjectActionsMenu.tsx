"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { BusyLabel } from "@/shared/ui/spinner";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  CheckCircle,
  GearSix,
  ListChecks,
  Package,
  PencilSimple,
  Play,
  Terminal,
  Trash,
  Wrench,
} from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import {
  deleteAction,
  listActions,
  saveAction,
  trustCommand,
  type ProjectAction,
  type ProjectFolders,
} from "../lib/project-actions";
import { runInTerminal } from "../tabs/terminal-tab";

const ICONS = {
  play: Play,
  test: CheckCircle,
  lint: ListChecks,
  configure: Wrench,
  build: Package,
  debug: Terminal,
};

function ActionItem({ action, onRun }: { action: ProjectAction; onRun: (action: ProjectAction) => void }) {
  const Icon = ICONS[action.icon];
  return (
    <DropdownMenuItem disabled={!action.runnable} onSelect={() => onRun(action)}>
      <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="min-w-0 flex-1">
        <bdi className="block truncate">{action.name}</bdi>
        <span dir="ltr" className="block truncate text-start font-mono text-xs text-muted-foreground">
          {action.command}
        </span>
        {!action.runnable && (
          <span className="block text-xs text-muted-foreground">{msg("project_actions.not_runnable")}</span>
        )}
      </span>
    </DropdownMenuItem>
  );
}

/** Add, change and delete the actions that the user saved for the project. */
function EditDialog({
  folders,
  saved,
  onChange,
  onClose,
}: {
  folders: ProjectFolders;
  saved: ProjectAction[];
  onChange: (actions: ProjectAction[]) => void;
  onClose: () => void;
}) {
  const id = React.useId();
  const [editing, setEditing] = React.useState<string | null>(null);
  const [name, setName] = React.useState("");
  const [command, setCommand] = React.useState("");
  const [removing, setRemoving] = React.useState<ProjectAction | null>(null);
  const [busy, setBusy] = React.useState(false);

  const fill = (action: ProjectAction | null) => {
    setEditing(action?.id ?? null);
    setName(action?.name ?? "");
    setCommand(action?.command ?? "");
  };
  const change = async (request: Promise<ProjectAction[]>) => {
    setBusy(true);
    try {
      onChange(await request);
      fill(null);
    } catch {
      toast.error(msg("project_actions.save_failed"));
    } finally {
      setBusy(false);
      setRemoving(null);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{msg("project_actions.edit_title")}</DialogTitle>
          <DialogDescription>{msg("project_actions.edit_description")}</DialogDescription>
        </DialogHeader>
        {saved.length > 0 && (
          <ul className="max-h-60 divide-y divide-border overflow-y-auto border border-border">
            {saved.map((action) => (
              <li key={action.id} className="flex items-center gap-1 px-3 py-2">
                <span className="min-w-0 flex-1 text-sm">
                  <bdi className="block truncate">{action.name}</bdi>
                  <span dir="ltr" className="block truncate text-start font-mono text-xs text-muted-foreground">
                    {action.command}
                  </span>
                </span>
                <TooltipButton tooltip={msg("project_actions.edit")}>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    disabled={busy}
                    aria-label={formatMsg("project_actions.edit_named", { name: action.name })}
                    onClick={() => fill(action)}
                  >
                    <PencilSimple aria-hidden="true" />
                  </Button>
                </TooltipButton>
                <TooltipButton tooltip={msg("project_actions.delete")}>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    disabled={busy}
                    aria-label={formatMsg("project_actions.delete_named", { name: action.name })}
                    onClick={() => setRemoving(action)}
                  >
                    <Trash aria-hidden="true" />
                  </Button>
                </TooltipButton>
              </li>
            ))}
          </ul>
        )}
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            void change(saveAction(folders, { id: editing, name, command }));
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-name`}>{msg("project_actions.name")}</Label>
            <Input
              id={`${id}-name`}
              dir="auto"
              value={name}
              maxLength={80}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-command`}>{msg("project_actions.command")}</Label>
            <Input
              id={`${id}-command`}
              dir="ltr"
              className="font-mono"
              value={command}
              maxLength={4000}
              spellCheck={false}
              autoCapitalize="off"
              autoCorrect="off"
              onChange={(event) => setCommand(event.target.value)}
            />
          </div>
          <DialogFooter>
            {editing && (
              <Button type="button" variant="outline" disabled={busy} onClick={() => fill(null)}>
                {msg("project_actions.cancel")}
              </Button>
            )}
            <Button type="submit" disabled={busy || !name.trim() || !command.trim()}>
              <BusyLabel busy={busy} name="project-action-save">
                {msg(editing ? "project_actions.save" : "project_actions.add")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </form>
        <ConfirmDialog
          open={removing !== null}
          onOpenChange={(open) => !open && setRemoving(null)}
          title={formatMsg("project_actions.delete_title", { name: removing?.name ?? "" })}
          description={msg("project_actions.delete_description")}
          confirmLabel={msg("project_actions.delete")}
          cancelLabel={msg("project_actions.cancel")}
          variant="danger"
          pending={busy}
          pendingName="project-action-delete"
          onConfirm={() => removing?.id && void change(deleteAction(folders, removing.id))}
        />
      </DialogContent>
    </Dialog>
  );
}

function Menu({ chat, project, folder }: ProjectFolders & { chat: string }) {
  const folders = { project, folder };
  const [actions, setActions] = React.useState<ProjectAction[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [editing, setEditing] = React.useState(false);
  const [asking, setAsking] = React.useState<ProjectAction | null>(null);
  const [trusting, setTrusting] = React.useState(false);

  const load = () => {
    // The file can change between two openings, so an old list never stays.
    setActions(null);
    setFailed(false);
    listActions(folders).then(setActions, () => setFailed(true));
  };
  const run = (action: ProjectAction) => {
    if (action.line) void runInTerminal(chat, action.line);
    else setAsking(action);
  };
  const trustAndRun = async (command: string) => {
    setTrusting(true);
    try {
      const next = await trustCommand(folders, command);
      setActions(next);
      // Only the text that the user saw runs, also when the file changed in between.
      const line = next.find((action) => action.command === command)?.line;
      if (line) void runInTerminal(chat, line);
      else toast.error(msg("project_actions.changed"));
    } catch {
      toast.error(msg("project_actions.save_failed"));
    } finally {
      setTrusting(false);
      setAsking(null);
    }
  };

  const saved = actions?.filter((action) => action.source === "saved") ?? [];
  const repo = actions?.filter((action) => action.source === "repo") ?? [];
  return (
    <>
      <DropdownMenu onOpenChange={(open) => open && load()}>
        <TooltipButton tooltip={msg("project_actions.title")}>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              aria-label={msg("project_actions.title")}
              className="flex size-7 items-center justify-center rounded-soft text-muted-foreground transition-colors duration-150 hover:bg-accent hover:text-foreground"
            >
              <Play className="size-4" aria-hidden="true" />
            </button>
          </DropdownMenuTrigger>
        </TooltipButton>
        <DropdownMenuContent align="end" className="w-80">
          {failed ? (
            <p role="alert" className="px-2.5 py-2 text-sm text-muted-foreground">
              {msg("project_actions.load_failed")}
            </p>
          ) : actions === null ? (
            <LoadingState name="project-actions" className="py-4" />
          ) : (
            <>
              {actions.length === 0 && (
                <p className="px-2.5 py-2 text-sm text-muted-foreground">{msg("project_actions.empty")}</p>
              )}
              {saved.map((action) => (
                <ActionItem key={action.id} action={action} onRun={run} />
              ))}
              {repo.length > 0 && (
                <>
                  <DropdownMenuLabel>{msg("project_actions.from_file")}</DropdownMenuLabel>
                  {repo.map((action, index) => (
                    <ActionItem key={index} action={action} onRun={run} />
                  ))}
                </>
              )}
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => setEditing(true)}>
                <GearSix className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                {msg("project_actions.edit_title")}
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {editing && (
        <EditDialog folders={folders} saved={saved} onChange={setActions} onClose={() => setEditing(false)} />
      )}
      {/* "danger" puts the first focus on Cancel, so a held Enter key cannot trust a command. */}
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(open) => !open && setAsking(null)}
        title={formatMsg("project_actions.trust_title", { name: asking?.name ?? "" })}
        description={msg("project_actions.trust_description")}
        confirmLabel={msg("project_actions.trust_confirm")}
        cancelLabel={msg("project_actions.cancel")}
        variant="danger"
        pending={trusting}
        pendingName="project-action-trust"
        onConfirm={() => asking && void trustAndRun(asking.command)}
      >
        <pre
          dir="ltr"
          className="max-h-60 overflow-auto whitespace-pre-wrap break-all border border-border bg-muted px-3 py-2 text-start font-mono text-xs"
        >
          {asking?.command}
        </pre>
      </ConfirmDialog>
    </>
  );
}

/**
 * The project's commands as a menu of buttons, as T3 Code has them. A click runs one in the
 * chat's Terminal tab; nothing runs without a click. A command from the repository's `t3.json`
 * first shows its full text and asks for trust, once for each text.
 *
 * `folder` is where the chat works: the project folder or a worktree of it. The menu shows only
 * in the Mac app, for a saved chat with a folder on this Mac.
 */
export function ProjectActionsMenu({
  chat,
  project,
  folder,
}: {
  chat: string | null;
  project: string | null | undefined;
  folder: string | null | undefined;
}) {
  if (!isLocalMode() || !chat || !project || !folder) return null;
  // The key closes an open question when the user goes to another chat or folder.
  return <Menu key={JSON.stringify([chat, project, folder])} chat={chat} project={project} folder={folder} />;
}
