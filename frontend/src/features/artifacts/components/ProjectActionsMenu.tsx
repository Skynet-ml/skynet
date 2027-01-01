"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  ActionKeysField,
  actionCommand,
  appBindings,
  commandName,
  keysOfAction,
  saveActionKeys,
  useBindings,
} from "@/features/keybindings";
import { useEngineOn } from "@/features/devices";
import { useIsMac } from "@/shared/hooks/use-is-mac";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { openAddress } from "@/shared/lib/in-app-links";
import { actionsOf, isActionCommand, isKeyCommand, keyLabels, sameKeys } from "@/shared/lib/key-rules";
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
import { Switch } from "@/shared/ui/primitives/switch";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import {
  BadAddressError,
  deleteAction,
  listActions,
  opensOf,
  resetActions,
  saveAction,
  trustCommand,
  type ActionFields,
  type ActionList,
  type ProjectAction,
  type ProjectFolders,
} from "../lib/project-actions";
import { runAction } from "../tabs/terminal-tab";
import { EngineActions } from "./EngineActions";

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
  const mayRun = usePairedMay("POST /local/project-actions/trust");
  const mac = useIsMac();
  const bindings = useBindings();
  const keys = action.id && keysOfAction(bindings, action.id);
  return (
    <DropdownMenuItem disabled={!action.runnable || !mayRun} onSelect={() => onRun(action)}>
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
      {keys && (
        <span dir="ltr" className="shrink-0 text-xs text-muted-foreground">
          {keyLabels(keys, mac).join(" ")}
        </span>
      )}
    </DropdownMenuItem>
  );
}

const EMPTY: ActionFields = {
  name: "",
  command: "",
  preview: "",
  open_preview: false,
  stop_on_settle: false,
  everywhere: false,
};

/** Add, change and delete the actions that the user saved for the project. */
function EditDialog({
  folders,
  saved,
  own,
  onChange,
  onClose,
}: {
  folders: ProjectFolders;
  saved: ProjectAction[];
  own: boolean;
  onChange: (list: ActionList) => void;
  onClose: () => void;
}) {
  const id = React.useId();
  const [editing, setEditing] = React.useState<string | null>(null);
  const [fields, setFields] = React.useState(EMPTY);
  const [badAddress, setBadAddress] = React.useState(false);
  const bindings = useBindings();
  const [keys, setKeys] = React.useState<string | null>(null);
  // Only the chat engine can stop a terminal when the chat is done.
  const canStop = useEngineOn();
  const [removing, setRemoving] = React.useState<ProjectAction | null>(null);
  const [removeEverywhere, setRemoveEverywhere] = React.useState(false);
  const [resetting, setResetting] = React.useState(false);
  const [busy, setBusy] = React.useState(false);

  const set = (change: Partial<ActionFields>) => setFields((now) => ({ ...now, ...change }));
  const fill = (action: ProjectAction | null) => {
    setEditing(action?.id ?? null);
    setKeys(action?.id ? keysOfAction(bindings, action.id) : null);
    setBadAddress(false);
    setFields(
      action
        ? {
            name: action.name,
            command: action.command,
            preview: action.preview ?? "",
            open_preview: action.open_preview,
            stop_on_settle: action.stop_on_settle,
            everywhere: action.everywhere ?? false,
          }
        : EMPTY,
    );
  };
  /** The command or the action of this project that already uses these keys, or null. */
  const takenBy = (next: string): string | null => {
    for (const rule of bindings ? appBindings(bindings) : []) {
      if (!isKeyCommand(rule.command) || !sameKeys(rule, { key: next })) continue;
      if (!isActionCommand(rule.command)) return commandName(rule.command);
      const owner = saved.find(({ id }) => id && id !== editing && actionCommand(id) === rule.command);
      if (owner) return owner.name;
    }
    return null;
  };
  const save = async () => {
    const list = await saveAction(folders, { id: editing, ...fields });
    const added = list.actions.findLast(({ id, source }) => source === "saved" && !saved.some((old) => old.id === id));
    const saveId = editing ?? added?.id;
    if (bindings && saveId) {
      try {
        await saveActionKeys(saveId, keys);
      } catch (error) {
        // The action is there now, so the next try must not add a second one.
        onChange(list);
        setEditing(saveId);
        throw error;
      }
    }
    return list;
  };
  const remove = async ({ id: action, everywhere }: ProjectAction) => {
    const list = await deleteAction(folders, action!, removeEverywhere);
    // The other projects still use an action that only this project hides.
    if (bindings && (removeEverywhere || !everywhere)) await saveActionKeys(action!, null).catch(() => undefined);
    return list;
  };
  const change = async (request: Promise<ActionList>) => {
    setBusy(true);
    try {
      onChange(await request);
      fill(null);
    } catch (error) {
      if (error instanceof BadAddressError) setBadAddress(true);
      else toast.error(msg("project_actions.save_failed"));
    } finally {
      setBusy(false);
      setRemoving(null);
      setResetting(false);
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
                  {action.everywhere && (
                    <span className="block text-xs text-muted-foreground">{msg("project_actions.everywhere")}</span>
                  )}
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
                    onClick={() => {
                      setRemoveEverywhere(false);
                      setRemoving(action);
                    }}
                  >
                    <Trash aria-hidden="true" />
                  </Button>
                </TooltipButton>
              </li>
            ))}
          </ul>
        )}
        {own && (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="min-w-0 flex-1 basis-48 text-xs text-muted-foreground">{msg("project_actions.own_list")}</p>
            <Button variant="outline" size="sm" disabled={busy} onClick={() => setResetting(true)}>
              {msg("project_actions.reset")}
            </Button>
          </div>
        )}
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            void change(save());
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-name`}>{msg("project_actions.name")}</Label>
            <Input
              id={`${id}-name`}
              dir="auto"
              value={fields.name}
              maxLength={80}
              onChange={(event) => set({ name: event.target.value })}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-command`}>{msg("project_actions.command")}</Label>
            <Input
              id={`${id}-command`}
              dir="ltr"
              className="font-mono"
              value={fields.command}
              maxLength={4000}
              spellCheck={false}
              autoCapitalize="off"
              autoCorrect="off"
              onChange={(event) => set({ command: event.target.value })}
            />
          </div>
          {bindings && (
            <div className="space-y-1.5">
              <Label htmlFor={`${id}-keys`}>{msg("project_actions.shortcut")}</Label>
              <ActionKeysField id={`${id}-keys`} keys={keys} takenBy={takenBy} onChange={setKeys} />
            </div>
          )}
          <div className="space-y-1.5">
            <Label htmlFor={`${id}-preview`}>{msg("project_actions.preview")}</Label>
            <Input
              id={`${id}-preview`}
              dir="ltr"
              className="font-mono"
              value={fields.preview}
              maxLength={2000}
              placeholder="http://localhost:3000"
              spellCheck={false}
              autoCapitalize="off"
              autoCorrect="off"
              aria-invalid={badAddress}
              aria-describedby={badAddress ? `${id}-preview-error` : undefined}
              onChange={(event) => {
                setBadAddress(false);
                set({ preview: event.target.value });
              }}
            />
            {badAddress && (
              <p id={`${id}-preview-error`} role="alert" className="text-xs text-destructive">
                {msg("project_actions.preview_invalid")}
              </p>
            )}
          </div>
          <div className="flex items-center justify-between gap-3">
            <Label htmlFor={`${id}-open`}>{msg("project_actions.preview_open")}</Label>
            <Switch
              id={`${id}-open`}
              checked={fields.open_preview && fields.preview.trim() !== ""}
              disabled={!fields.preview.trim()}
              onCheckedChange={(on) => set({ open_preview: on })}
            />
          </div>
          {canStop && (
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor={`${id}-stop`}>{msg("project_actions.stop_on_done")}</Label>
              <Switch
                id={`${id}-stop`}
                checked={fields.stop_on_settle}
                onCheckedChange={(on) => set({ stop_on_settle: on })}
              />
            </div>
          )}
          <div className="flex items-center justify-between gap-3">
            <Label htmlFor={`${id}-everywhere`}>{msg("project_actions.everywhere")}</Label>
            <Switch
              id={`${id}-everywhere`}
              checked={fields.everywhere}
              onCheckedChange={(on) => set({ everywhere: on })}
            />
          </div>
          <DialogFooter>
            {editing && (
              <Button type="button" variant="outline" disabled={busy} onClick={() => fill(null)}>
                {msg("project_actions.cancel")}
              </Button>
            )}
            <Button type="submit" disabled={busy || !fields.name.trim() || !fields.command.trim()}>
              <BusyLabel busy={busy} name="project-action-save">
                {msg(editing ? "project_actions.save" : "project_actions.add")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </form>
        {canStop && (
          <>
            <EngineActions project={folders.project} kind="settle" />
            <EngineActions project={folders.project} kind="setup" />
          </>
        )}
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
          onConfirm={() => removing?.id && void change(remove(removing))}
        >
          {removing?.everywhere && (
            <div className="flex items-center justify-between gap-3">
              <Label htmlFor={`${id}-remove-everywhere`}>{msg("project_actions.delete_everywhere")}</Label>
              <Switch
                id={`${id}-remove-everywhere`}
                checked={removeEverywhere}
                disabled={busy}
                onCheckedChange={setRemoveEverywhere}
              />
            </div>
          )}
        </ConfirmDialog>
        <ConfirmDialog
          open={resetting}
          onOpenChange={(open) => !open && setResetting(false)}
          title={msg("project_actions.reset_title")}
          description={msg("project_actions.reset_description")}
          confirmLabel={msg("project_actions.reset_confirm")}
          cancelLabel={msg("project_actions.cancel")}
          variant="danger"
          pending={busy}
          pendingName="project-action-reset"
          onConfirm={() => void change(resetActions(folders))}
        />
      </DialogContent>
    </Dialog>
  );
}

function Menu({ chat, project, folder, children }: ProjectFolders & { chat: string; children?: React.ReactNode }) {
  const folders = { project, folder };
  const mayRun = usePairedMay("POST /local/project-actions/trust");
  const maySave = usePairedMay("POST /local/project-actions/save");
  const [list, setList] = React.useState<ActionList | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [editing, setEditing] = React.useState(false);
  const [asking, setAsking] = React.useState<ProjectAction | null>(null);
  const [trusting, setTrusting] = React.useState(false);
  const mounted = React.useRef(false);
  // The shortcuts of the actions here, as the last list has them. A shortcut can be of another project's action.
  const known = React.useRef<ReadonlySet<string> | null>(null);
  const bindings = useBindings();
  const hasKeys = bindings?.bindings.some(({ command }) => isActionCommand(command)) ?? false;

  const remember = (next: ActionList) => {
    known.current = new Set(next.actions.flatMap(({ id }) => (id ? [actionCommand(id)] : [])));
    return next;
  };
  const readList = () => listActions(folders).then(remember);
  const keep = (next: ActionList) => setList(remember(next));
  const load = () => {
    // The file can change between two openings, so an old list never stays.
    setList(null);
    setFailed(false);
    readList().then(setList, () => setFailed(true));
  };
  const start = async (action: ProjectAction, line: string) => {
    const typed = await runAction(chat, line, action.stop_on_settle);
    const address = opensOf(action);
    if (typed && address) openAddress(address);
  };
  const run = (action: ProjectAction) => {
    if (action.line) void start(action, action.line);
    else setAsking(action);
  };
  const pressed = React.useEffectEvent((event: KeyboardEvent) => {
    if (!mayRun || event.defaultPrevented || event.isComposing) return;
    const commands = actionsOf(event);
    if (commands.length === 0 || document.querySelector('[role$="dialog"][data-state="open"]')) return;
    if (known.current && !commands.some((command) => known.current?.has(command))) {
      // Another window can add the action, so the next press knows it.
      if (!event.repeat) readList().catch(() => {});
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    if (event.repeat) return;
    // The list of now: another window can change an action or delete it.
    readList().then(
      ({ actions }) => {
        // The user can go to another chat while the list loads.
        if (!mounted.current) return;
        const action = actions.find(({ id }) => id && commands.includes(actionCommand(id)));
        if (action?.runnable) run(action);
        else if (action) toast.error(msg("project_actions.not_runnable"));
      },
      () => toast.error(msg("project_actions.load_failed")),
    );
  });
  React.useEffect(() => {
    mounted.current = true;
    const listener = (event: KeyboardEvent) => pressed(event);
    // Capture: the terminal and the editor have their own use for some of these keys.
    window.addEventListener("keydown", listener, true);
    return () => {
      mounted.current = false;
      window.removeEventListener("keydown", listener, true);
    };
  }, []);
  const learn = React.useEffectEvent(() => void readList().catch(() => {}));
  React.useEffect(() => {
    if (hasKeys) learn();
  }, [hasKeys]);
  const trustAndRun = async (seen: ProjectAction) => {
    setTrusting(true);
    try {
      const next = await trustCommand(folders, seen);
      keep(next);
      // Only the text and the address that the user saw run, also when the file changed in between.
      const action = next.actions.find((one) => one.command === seen.command && opensOf(one) === opensOf(seen));
      if (action?.line) void start(action, action.line);
      else toast.error(msg("project_actions.changed"));
    } catch {
      toast.error(msg("project_actions.save_failed"));
    } finally {
      setTrusting(false);
      setAsking(null);
    }
  };

  const actions = list?.actions ?? null;
  const saved = actions?.filter((action) => action.source === "saved") ?? [];
  const repo = actions?.filter((action) => action.source === "repo") ?? [];
  return (
    <>
      <DropdownMenu onOpenChange={(open) => open && load()}>
        {children ? (
          <DropdownMenuTrigger asChild>{children}</DropdownMenuTrigger>
        ) : (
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
        )}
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
              <DropdownMenuItem disabled={!maySave} onSelect={() => setEditing(true)}>
                <GearSix className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                {msg("project_actions.edit_title")}
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {editing && (
        <EditDialog
          folders={folders}
          saved={saved}
          own={list?.own ?? false}
          onChange={keep}
          onClose={() => setEditing(false)}
        />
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
        onConfirm={() => asking && void trustAndRun(asking)}
      >
        <pre
          dir="ltr"
          className="max-h-60 overflow-auto whitespace-pre-wrap break-all border border-border bg-muted px-3 py-2 text-start font-mono text-xs"
        >
          {asking?.command}
        </pre>
        {asking && opensOf(asking) && (
          <div className="mt-3 space-y-1.5 text-xs">
            <p>{msg("project_actions.preview_open")}</p>
            <p dir="ltr" className="max-h-24 overflow-auto break-all text-start font-mono">
              {opensOf(asking)}
            </p>
          </div>
        )}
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
 * in the Mac app, for a saved chat with a folder on this Mac. `children` is the button that opens
 * it, a small icon button by default.
 */
export function ProjectActionsMenu({
  chat,
  project,
  folder,
  children,
}: {
  chat: string | null;
  project: string | null | undefined;
  folder: string | null | undefined;
  children?: React.ReactNode;
}) {
  if (!isLocalMode() || !chat || !project || !folder) return null;
  // The key closes an open question when the user goes to another chat or folder.
  return (
    <Menu key={JSON.stringify([chat, project, folder])} chat={chat} project={project} folder={folder}>
      {children}
    </Menu>
  );
}
