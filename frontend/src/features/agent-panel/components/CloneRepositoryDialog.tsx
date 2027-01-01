"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, EngineError, openFolder } from "@/features/local-engine";
import type {
  CloneSettings,
  CloneSource,
  RepositoryClone,
  SourceControlHost,
} from "@/features/local-engine/types";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { PathPickerButton } from "@/shared/ui/path-picker-button";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Switch } from "@/shared/ui/primitives/switch";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { BusyLabel } from "@/shared/ui/spinner";

/** The user gives a full address, not a name on a code host. */
const ADDRESS = "url";

type Found = Pick<CloneSource, "url" | "service" | "repository">;
type Failure = "lookup" | "start" | "settings";

const call = <T,>(method: string, ...args: unknown[]) => engineCall<T>("projects", method, ...args);

const failureText = (failure: Failure) =>
  failure === "lookup"
    ? msg("agent.clone.lookup_failed")
    : failure === "start"
      ? msg("agent.clone.start_failed")
      : msg("agent.clone.settings_failed");

/** What a clone does now, in one short line. */
export function cloneStateText(clone: RepositoryClone): string {
  if (clone.phase === "done") return msg("agent.clone.state.done");
  if (clone.phase === "failed") return msg("agent.clone.state.failed");
  if (clone.phase === "cancelled") return msg("agent.clone.state.cancelled");
  if (clone.stalled) return msg("agent.clone.state.stalled");
  const stage = {
    connecting: "agent.clone.state.connecting",
    counting: "agent.clone.state.counting",
    receiving: "agent.clone.state.receiving",
    resolving: "agent.clone.state.resolving",
    checkout: "agent.clone.state.checkout",
  } as const;
  const text = msg(stage[clone.stage]);
  return clone.percent === null
    ? text
    : formatMsg("agent.clone.state.percent", { stage: text, percent: Math.round(clone.percent) });
}

/**
 * Clone a repository into a new folder, and follow the clones that run.
 *
 * Args:
 *   clones: The clones that the engine knows now.
 *   onStarted: Called with the id of a clone that this dialog started.
 *   onOpenFolder: The user wants to work in the folder of a finished clone.
 *   onClose: Called when the dialog closes. A clone goes on after it.
 */
export function CloneRepositoryDialog({
  clones,
  onStarted,
  onOpenFolder,
  onClose,
}: {
  clones: readonly RepositoryClone[];
  onStarted: (id: string) => void;
  onOpenFolder: (path: string) => void;
  onClose: () => void;
}) {
  const id = React.useId();
  const [hosts, setHosts] = React.useState<readonly SourceControlHost[]>([]);
  const [settings, setSettings] = React.useState<CloneSettings>({ folder: null, byOwner: false });
  const [source, setSource] = React.useState(ADDRESS);
  const [text, setText] = React.useState("");
  const [folder, setFolder] = React.useState("");
  const [found, setFound] = React.useState<Found | null>(null);
  // Null: the engine makes the name from the address.
  const [name, setName] = React.useState<string | null>(null);
  const [target, setTarget] = React.useState("");
  /** The folder is not open to the chats, so nothing can be cloned into it. */
  const [notPicked, setNotPicked] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<Failure | null>(null);

  React.useEffect(() => {
    let gone = false;
    call<CloneSettings>("cloneSettings").then(
      (saved) => {
        if (gone) return;
        setSettings(saved);
        setFolder((now) => now || (saved.folder ?? ""));
      },
      () => {
        if (!gone) setFailure("settings");
      },
    );
    engineCall<{ hosts: readonly SourceControlHost[] }>("sourceControl", "discover").then(
      (answer) => {
        if (!gone) setHosts(answer.hosts.filter((host) => host.available));
      },
      // Without the list, a full address still works.
      () => {},
    );
    return () => {
      gone = true;
    };
  }, []);

  const parent = folder.trim();
  React.useEffect(() => {
    setNotPicked(false);
    if (!found || !parent) return setTarget("");
    let gone = false;
    call<string>("cloneFolder", { folder: parent, ...found, ...(name?.trim() && { name: name.trim() }) }).then(
      (path) => {
        if (!gone) setTarget(path);
      },
      (error: unknown) => {
        if (gone) return;
        setTarget("");
        setNotPicked(error instanceof EngineError && error.code === "local.folder_not_picked");
      },
    );
    return () => {
      gone = true;
    };
  }, [found, parent, name, settings.byOwner]);

  const change = (apply: () => void) => {
    apply();
    setFound(null);
    setName(null);
    setFailure(null);
  };

  const find = async () => {
    const repository = text.trim();
    if (source === ADDRESS) return setFound({ url: repository });
    setBusy(true);
    try {
      const answer = await call<{ name: string; url: string }>("lookupRepository", {
        service: source,
        repository,
      });
      setFound({ url: answer.url, service: source, repository: answer.name });
    } catch {
      setFailure("lookup");
    } finally {
      setBusy(false);
    }
  };

  const start = async () => {
    if (!found) return;
    setBusy(true);
    try {
      const started = await call<{ id: string }>("clone", {
        folder: parent,
        ...found,
        ...(name?.trim() && { name: name.trim() }),
      });
      onStarted(started.id);
      change(() => setText(""));
    } catch {
      setFailure("start");
    } finally {
      setBusy(false);
    }
  };

  const mayClone = usePairedMay("POST /local/engine/v1/projects/clone");
  const mayChange = usePairedMay("POST /local/engine/v1/projects/changeCloneSettings");
  const saveByOwner = async (byOwner: boolean) => {
    setFailure(null);
    try {
      setSettings(await call<CloneSettings>("changeCloneSettings", { byOwner }));
    } catch {
      setFailure("settings");
    }
  };

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    setFailure(null);
    void (found ? start() : find());
  };

  const sources = [
    { kind: ADDRESS, label: msg("agent.clone.source.address") },
    ...hosts.map(({ kind, label }) => ({ kind, label })),
  ];
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
        <DialogTitleRow
          title={msg("agent.clone.title")}
          description={msg("agent.clone.description")}
        />
        {clones.length > 0 && (
          <ul className="divide-y divide-border/60 border-y border-border/60">
            {clones.map((clone) => (
              <CloneRow key={clone.id} clone={clone} onOpenFolder={onOpenFolder} />
            ))}
          </ul>
        )}
        <form onSubmit={submit} className="flex min-w-0 flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-repository`}>{msg("agent.clone.repository")}</Label>
            <div className="flex min-w-0 gap-2">
              {hosts.length > 0 && (
                <Select value={source} onValueChange={(next) => change(() => setSource(next))}>
                  <SelectTrigger
                    aria-label={msg("agent.clone.source")}
                    disabled={busy}
                    widthFor={sources.map(({ label }) => label)}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {sources.map(({ kind, label }) => (
                      <SelectItem key={kind} value={kind}>
                        {label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
              <Input
                id={`${id}-repository`}
                dir="ltr"
                autoFocus
                autoComplete="off"
                spellCheck={false}
                disabled={busy}
                value={text}
                placeholder={
                  source === ADDRESS ? "https://example.com/owner/repository.git" : "owner/repository"
                }
                onChange={(event) => change(() => setText(event.target.value))}
              />
            </div>
          </div>
          {found && (
            <>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`${id}-folder`}>{msg("agent.clone.folder")}</Label>
                <div className="flex min-w-0 items-center gap-1">
                  <Input
                    id={`${id}-folder`}
                    dir="ltr"
                    autoComplete="off"
                    spellCheck={false}
                    disabled={busy}
                    value={folder}
                    onChange={(event) => setFolder(event.target.value)}
                  />
                  <PathPickerButton kind="folder" disabled={busy} take={openFolder} value={folder} onPick={setFolder} />
                </div>
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`${id}-name`}>{msg("agent.clone.name")}</Label>
                <Input
                  id={`${id}-name`}
                  dir="ltr"
                  autoComplete="off"
                  spellCheck={false}
                  disabled={busy}
                  value={name ?? ""}
                  placeholder={target.startsWith(parent) ? target.slice(parent.length).replace(/^\/+/, "") : ""}
                  onChange={(event) => setName(event.target.value || null)}
                />
              </div>
              <div className="flex items-center justify-between gap-3">
                <Label htmlFor={`${id}-by-owner`}>{msg("agent.clone.by_owner")}</Label>
                <Switch
                  id={`${id}-by-owner`}
                  checked={settings.byOwner}
                  disabled={busy || !mayChange}
                  onCheckedChange={(next) => void saveByOwner(next)}
                />
              </div>
              {target && (
                <p className="min-w-0 text-xs text-muted-foreground">
                  {msg("agent.clone.target")}{" "}
                  <bdi dir="ltr" className="break-all">
                    {target}
                  </bdi>
                </p>
              )}
            </>
          )}
          {notPicked && <InlineErrorRow message={msg("project_repositories.not_picked")} />}
          {failure && <InlineErrorRow message={failureText(failure)} />}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={onClose}>
              {msg("agent.clone.close")}
            </Button>
            <Button type="submit" disabled={busy || !mayClone || !text.trim() || (found !== null && !target)}>
              <BusyLabel busy={busy} name="clone-repository">
                {found ? msg("agent.clone.start") : msg("agent.clone.next")}
              </BusyLabel>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** One clone: its state, and what the user can do with it. */
function CloneRow({
  clone,
  onOpenFolder,
}: {
  clone: RepositoryClone;
  onOpenFolder: (path: string) => void;
}) {
  const [busy, setBusy] = React.useState(false);
  const act = async (method: "cancelClone" | "retryClone" | "removeClone") => {
    setBusy(true);
    try {
      await call(method, clone.id);
    } catch {
      toast.error(msg("agent.clone.action_failed"));
    } finally {
      setBusy(false);
    }
  };
  const mayCancel = usePairedMay("POST /local/engine/v1/projects/cancelClone");
  const mayRetry = usePairedMay("POST /local/engine/v1/projects/retryClone");
  const mayRemove = usePairedMay("POST /local/engine/v1/projects/removeClone");
  const ended = clone.phase === "failed" || clone.phase === "cancelled";
  return (
    <li className="flex min-w-0 flex-col gap-1.5 py-2.5">
      <div className="flex min-w-0 items-center gap-2">
        <div className="min-w-0 flex-1">
          <bdi dir="ltr" className="block truncate text-start text-sm" title={clone.folder}>
            {clone.name}
          </bdi>
          <p className="text-xs text-muted-foreground" role="status">
            {cloneStateText(clone)}
          </p>
        </div>
        {clone.phase === "running" && (
          <Button size="xs" variant="ghost" disabled={busy || !mayCancel} onClick={() => void act("cancelClone")}>
            {msg("agent.clone.cancel")}
          </Button>
        )}
        {ended && (
          <>
            <Button size="xs" variant="ghost" disabled={busy || !mayRemove} onClick={() => void act("removeClone")}>
              {msg("agent.clone.remove")}
            </Button>
            <Button size="xs" variant="outline" disabled={busy || !mayRetry} onClick={() => void act("retryClone")}>
              {msg("agent.clone.retry")}
            </Button>
          </>
        )}
        {clone.phase === "done" && (
          <Button size="xs" variant="outline" onClick={() => onOpenFolder(clone.folder)}>
            {msg("agent.clone.open")}
          </Button>
        )}
      </div>
      {clone.phase === "running" && clone.percent !== null && (
        <ProgressBar value={clone.percent} size="sm" />
      )}
    </li>
  );
}
