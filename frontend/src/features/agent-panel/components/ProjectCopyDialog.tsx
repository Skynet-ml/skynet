"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { LINKS_EVENT } from "@/features/computer-links/linked-chats";
import { engineCall, keepEngineWatch } from "@/features/local-engine";
import type {
  ProjectCopy,
  ProjectCopyAddress,
  ProjectCopyFailure,
  ProjectCopyFile,
  ProjectCopyTarget,
} from "@/features/local-engine/types";
import { formatBytes } from "@/shared/lib/formatters";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { EmptyState } from "@/shared/ui/empty-state";
import { Devices } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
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
import { ProgressBar } from "@/shared/ui/progress-bar";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { SearchInput } from "@/shared/ui/search-input";
import { CheckboxIndicator } from "@/shared/ui/select-checkbox";
import { BusyLabel } from "@/shared/ui/spinner";

import { cloneStateText } from "./CloneRepositoryDialog";
import { FolderBrowser } from "./FolderBrowser";
import { CHIP_CLASS } from "./workspace-chip-class";

/** The engine takes at most this many files. */
const MOST_FILES = 200;
const SEARCH_PAUSE_MS = 200;
const FILE_ROW_CLASS = "flex min-w-0 items-center gap-2.5 px-2.5 py-2";

interface Plan {
  readonly addresses: readonly ProjectCopyAddress[];
  readonly targets: readonly ProjectCopyTarget[];
}
interface Listed {
  readonly files: readonly ProjectCopyFile[];
  readonly truncated: boolean;
}

const call = <T,>(method: string, ...args: unknown[]) => engineCall<T>("projectCopies", method, ...args);
const keyOf = ({ environmentId, clone }: ProjectCopy) => JSON.stringify([environmentId, clone.id]);
const isMoving = ({ clone, files, linked, gone }: ProjectCopy) =>
  linked && !gone && (clone.phase === "running" || (clone.phase === "done" && (files === "waiting" || files === "copying")));

/** The project's own folder in a folder that the user chose on the other computer, which can be a Windows one. */
function folderIn(parent: string, proposed: string): string {
  const slash = /^[A-Za-z]:|^\\\\/.test(parent) ? "\\" : "/";
  return `${/[\\/]$/.test(parent) ? parent : parent + slash}${proposed.split(/[\\/]/).filter(Boolean).at(-1) ?? ""}`;
}

/** What a copy does now, in one short line. */
function copyStateText(copy: ProjectCopy): string {
  if (!copy.linked) return msg("agent.project_copy.state.link_ended");
  if (copy.gone) return msg("agent.project_copy.state.gone");
  if (copy.stopping) return msg("agent.project_copy.state.stopping");
  if (copy.clone.phase !== "done") return cloneStateText(copy.clone);
  if (copy.files === "waiting" || copy.files === "copying") return msg("agent.project_copy.state.files");
  if (copy.files === "failed") return msg("agent.project_copy.state.files_failed");
  return msg("agent.project_copy.state.done");
}

function failureReason({ reason }: ProjectCopyFailure): string {
  if (reason === "too_large") return msg("agent.project_copy.too_large");
  if (reason === "not_read") return msg("agent.project_copy.not_read");
  if (reason === "not_sent") return msg("agent.project_copy.not_sent");
  return msg("agent.project_copy.not_written");
}

/**
 * The copies of projects to linked computers: a chip while one runs, and the dialog that starts one.
 *
 * Args:
 *   folder: The project folder of the chat, or null.
 *   open: Show the dialog.
 *   onOpenChange: Called when the user opens the dialog from the chip, or closes it.
 */
export function ProjectCopies({
  folder,
  open,
  onOpenChange,
}: {
  folder: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [started, setStarted] = React.useState(false);
  const [copies, setCopies] = React.useState<readonly ProjectCopy[]>([]);
  const follow = open || started;
  React.useEffect(() => {
    if (!follow) return;
    // The stream starts again by itself. The dialog's own calls show each failure.
    return keepEngineWatch<readonly ProjectCopy[]>("projectCopies", "watch", [], setCopies, () => {});
  }, [follow]);

  // A new chat can start there as soon as the project is there.
  const arrived = copies.filter(({ clone }) => clone.phase === "done").length;
  React.useEffect(() => {
    if (arrived) window.dispatchEvent(new Event(LINKS_EVENT));
  }, [arrived]);

  const shown = copies.find(isMoving) ?? copies.at(-1);
  return (
    <>
      {started && !open && shown && (
        <button type="button" className={CHIP_CLASS} onClick={() => onOpenChange(true)}>
          <Devices className="size-3.5 shrink-0" aria-hidden="true" />
          <span className="truncate" role="status">
            {copyStateText(shown)}
          </span>
        </button>
      )}
      {open && folder && (
        <ProjectCopyDialog
          key={folder}
          folder={folder}
          copies={copies}
          arrived={arrived}
          onStarted={() => setStarted(true)}
          onClose={() => {
            // The user saw the end of these, so the chip has no more to say about them.
            if (copies.length && !copies.some(isMoving)) setStarted(false);
            onOpenChange(false);
          }}
        />
      )}
    </>
  );
}

function ProjectCopyDialog({
  folder,
  copies,
  arrived,
  onStarted,
  onClose,
}: {
  folder: string;
  copies: readonly ProjectCopy[];
  /** Changes when a project reached another computer, which is then no target. */
  arrived: number;
  onStarted: () => void;
  onClose: () => void;
}) {
  const id = React.useId();
  const [plan, setPlan] = React.useState<Plan | null>(null);
  const [planFailed, setPlanFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  // Undefined: no computer showed yet. Null: the computer left the list, and the user must choose the next one.
  const [computer, setComputer] = React.useState<string | null | undefined>(undefined);
  const [protocol, setProtocol] = React.useState<string | null>(null);
  // Null: the folder that the engine proposes.
  const [destination, setDestination] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState("");
  const [listed, setListed] = React.useState<Listed | null>(null);
  const [listFailed, setListFailed] = React.useState(false);
  // Null: the user did not change the choice yet.
  const [picked, setPicked] = React.useState<ReadonlySet<string> | null>(null);
  const [usual, setUsual] = React.useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = React.useState(false);
  const [startFailed, setStartFailed] = React.useState(false);

  React.useEffect(() => {
    let gone = false;
    call<Plan>("prepare", { folder }).then(
      (answer) => {
        if (gone) return;
        setPlan(answer);
        setComputer((now) => {
          if (now === undefined) return answer.targets[0]?.environmentId;
          return answer.targets.some(({ environmentId }) => environmentId === now) ? now : null;
        });
      },
      () => {
        if (!gone) setPlanFailed(true);
      },
    );
    return () => {
      gone = true;
    };
  }, [folder, attempt, arrived]);

  const search = query.trim();
  React.useEffect(() => {
    let gone = false;
    const timer = setTimeout(
      () => {
        call<Listed>("files", { folder, ...(search && { query: search }) }).then(
          (answer) => {
            if (gone) return;
            setListFailed(false);
            setListed(answer);
            if (search) return;
            const proposed = answer.files.filter((file) => file.usual && !file.tooLarge);
            setUsual(new Set(proposed.slice(0, MOST_FILES).map(({ path }) => path)));
          },
          () => {
            if (!gone) setListFailed(true);
          },
        );
      },
      search ? SEARCH_PAUSE_MS : 0,
    );
    return () => {
      gone = true;
      clearTimeout(timer);
    };
  }, [folder, search]);

  const targets = plan?.targets ?? [];
  const addresses = plan?.addresses ?? [];
  const target = targets.find(({ environmentId }) => environmentId === computer);
  const path = target ? (destination ?? target.destination) : "";
  const address = addresses.find((one) => one.protocol === protocol) ?? addresses[0];
  const chosen = picked ?? usual;
  const unlisted = [...chosen].filter((one) => listFailed || !listed?.files.some((file) => file.path === one));
  const toggle = (path: string) => {
    const next = new Set(chosen);
    if (!next.delete(path)) next.add(path);
    setPicked(next);
  };

  const mayStart = usePairedMay("POST /local/engine/v1/projectCopies/start");
  const start = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!target || !address) return;
    setBusy(true);
    setStartFailed(false);
    try {
      await call("start", {
        folder,
        environmentId: target.environmentId,
        protocol: address.protocol,
        destination: path.trim(),
        files: [...chosen],
      });
      onStarted();
    } catch {
      setStartFailed(true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="max-h-[90dvh] w-[min(36rem,92vw)] max-w-[min(36rem,92vw)] overflow-y-auto sm:max-w-xl">
        <DialogTitleRow
          title={msg("agent.project_copy.title")}
          description={msg("agent.project_copy.description")}
        />
        {copies.length > 0 && (
          <ul className="divide-y divide-border/60 border-y border-border/60">
            {copies.map((copy) => (
              <CopyRow key={keyOf(copy)} copy={copy} />
            ))}
          </ul>
        )}
        {!plan && !planFailed && (
          <RowsSkeleton rows={2} label={msg("agent.project_copy.loading")} rowClassName={FILE_ROW_CLASS} />
        )}
        {!plan && planFailed && (
          <EmptyState
            icon={Devices}
            variant="compact"
            title={msg("agent.project_copy.load_failed")}
            action={{
              label: msg("connectors.retry"),
              onClick: () => {
                setPlanFailed(false);
                setAttempt((count) => count + 1);
              },
            }}
          />
        )}
        {plan && (!address || targets.length === 0) && (
          <EmptyState
            icon={Devices}
            variant="compact"
            title={address ? msg("agent.project_copy.no_computer") : msg("agent.project_copy.no_address")}
            description={
              address ? msg("agent.project_copy.no_computer.hint") : msg("agent.project_copy.no_address.hint")
            }
          />
        )}
        {address && targets.length > 0 && (
          <form onSubmit={(event) => void start(event)} className="flex min-w-0 flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`${id}-computer`}>{msg("agent.project_copy.computer")}</Label>
              <Select
                value={target?.environmentId ?? ""}
                onValueChange={(next) => {
                  setComputer(next);
                  // The path was for the other computer.
                  setDestination(null);
                }}
              >
                <SelectTrigger id={`${id}-computer`} className="w-full" disabled={busy}>
                  <SelectValue placeholder={msg("agent.project_copy.computer.choose")} />
                </SelectTrigger>
                <SelectContent>
                  {targets.map(({ environmentId, name }) => (
                    <SelectItem key={environmentId} value={environmentId}>
                      <bdi>{name}</bdi>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`${id}-address`}>{msg("agent.project_copy.address")}</Label>
              <Select value={address.protocol} onValueChange={setProtocol}>
                <SelectTrigger
                  id={`${id}-address`}
                  className="w-full"
                  disabled={busy || addresses.length < 2}
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {addresses.map((one) => (
                    <SelectItem key={one.protocol} value={one.protocol}>
                      <bdi dir="ltr" className="break-all">
                        {one.url}
                      </bdi>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`${id}-destination`}>{msg("agent.project_copy.destination")}</Label>
              <Input
                id={`${id}-destination`}
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                disabled={busy || !target}
                value={path}
                onChange={(event) => setDestination(event.target.value)}
              />
              {target && (
                <FolderBrowser
                  key={target.environmentId}
                  environmentId={target.environmentId}
                  disabled={busy}
                  onPick={(folder) => setDestination(folderIn(folder, target.destination))}
                />
              )}
            </div>
            <fieldset className="flex min-w-0 flex-col gap-1.5" disabled={busy}>
              <legend className="mb-1.5 text-sm font-medium">{msg("agent.project_copy.files")}</legend>
              <p className="text-xs text-muted-foreground">{msg("agent.project_copy.files.hint")}</p>
              <SearchInput
                size="sm"
                value={query}
                aria-label={msg("agent.project_copy.search")}
                placeholder={msg("agent.project_copy.search")}
                onChange={(event) => setQuery(event.target.value)}
                onClear={() => setQuery("")}
              />
              {listFailed ? (
                <InlineErrorRow message={msg("agent.project_copy.files.failed")} />
              ) : !listed ? (
                <RowsSkeleton rows={2} label={msg("agent.project_copy.loading")} rowClassName={FILE_ROW_CLASS} />
              ) : listed.files.length === 0 ? (
                <p className="py-2 text-sm text-muted-foreground" role="status">
                  {msg("agent.project_copy.files.empty")}
                </p>
              ) : (
                <ul className="max-h-48 overflow-y-auto border border-border/60">
                  {listed.files.map((file) => {
                    const checked = chosen.has(file.path);
                    return (
                      <li key={file.path}>
                        <label
                          className={`${FILE_ROW_CLASS} group cursor-pointer hover:bg-accent/60 has-[:disabled]:cursor-default has-[:disabled]:opacity-60`}
                        >
                          <input
                            type="checkbox"
                            className="peer sr-only"
                            checked={checked}
                            disabled={file.tooLarge || (!checked && chosen.size >= MOST_FILES)}
                            onChange={() => toggle(file.path)}
                          />
                          <CheckboxIndicator checked={checked} />
                          <bdi dir="ltr" className="min-w-0 flex-1 truncate text-start text-sm" title={file.path}>
                            {file.path}
                          </bdi>
                          <span className="shrink-0 text-xs text-muted-foreground">
                            {file.tooLarge ? msg("agent.project_copy.too_large") : formatBytes(file.bytes)}
                          </span>
                        </label>
                      </li>
                    );
                  })}
                </ul>
              )}
              {listed?.truncated && !listFailed && (
                <p className="text-xs text-muted-foreground">{msg("agent.project_copy.files.more")}</p>
              )}
              {unlisted.length > 0 && (
                <>
                  <p className="text-xs text-muted-foreground">{msg("agent.project_copy.files.unlisted")}</p>
                  <ul className="max-h-48 overflow-y-auto border border-border/60">
                    {unlisted.map((one) => (
                      <li key={one}>
                        <label className={`${FILE_ROW_CLASS} group cursor-pointer hover:bg-accent/60`}>
                          <input type="checkbox" className="peer sr-only" checked onChange={() => toggle(one)} />
                          <CheckboxIndicator checked />
                          <bdi dir="ltr" className="min-w-0 flex-1 break-all text-start text-sm">
                            {one}
                          </bdi>
                        </label>
                      </li>
                    ))}
                  </ul>
                </>
              )}
              <p className="text-xs text-muted-foreground" role="status">
                {formatMsg("agent.project_copy.files.count", { count: chosen.size, most: MOST_FILES })}
              </p>
            </fieldset>
            {startFailed && <InlineErrorRow message={msg("agent.project_copy.start_failed")} />}
            <DialogFooter>
              <Button type="button" variant="ghost" onClick={onClose}>
                {msg("agent.clone.close")}
              </Button>
              <Button
                type="submit"
                // Without the list, the user does not see yet which files go.
                disabled={busy || !mayStart || (!listed && !listFailed) || !path.trim()}
              >
                <BusyLabel busy={busy} name="project-copy">
                  {msg("agent.project_copy.start")}
                </BusyLabel>
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** One copy: its state, and what the user can do with it. */
function CopyRow({ copy }: { copy: ProjectCopy }) {
  const [busy, setBusy] = React.useState(false);
  const act = async (method: "cancel" | "retry" | "dismiss") => {
    setBusy(true);
    try {
      await call(method, copy.environmentId, copy.clone.id);
    } catch {
      toast.error(msg("agent.clone.action_failed"));
    } finally {
      setBusy(false);
    }
  };
  const mayCancel = usePairedMay("POST /local/engine/v1/projectCopies/cancel");
  const mayRetry = usePairedMay("POST /local/engine/v1/projectCopies/retry");
  const mayDismiss = usePairedMay("POST /local/engine/v1/projectCopies/dismiss");
  const { clone } = copy;
  const running = copy.linked && clone.phase === "running";
  const moving = isMoving(copy);
  const canRetry =
    copy.linked &&
    !copy.gone &&
    (clone.phase === "failed" || clone.phase === "cancelled" || (clone.phase === "done" && copy.files === "failed"));
  return (
    <li className="flex min-w-0 flex-col gap-1.5 py-2.5">
      <div className="flex min-w-0 items-center gap-2">
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm" title={clone.folder}>
            <bdi dir="ltr">{clone.name}</bdi> · <bdi>{copy.computer}</bdi>
          </p>
          <p className="text-xs text-muted-foreground" role="status">
            {copyStateText(copy)}
          </p>
          {moving && !copy.stopping && copy.files !== "none" && (
            <p className="text-xs text-muted-foreground">{msg("agent.project_copy.keep_open")}</p>
          )}
        </div>
        {moving && !copy.stopping && (
          <Button size="xs" variant="ghost" disabled={busy || !mayCancel} onClick={() => void act("cancel")}>
            {msg("agent.clone.cancel")}
          </Button>
        )}
        {(!moving || copy.stopping) && (
          <Button size="xs" variant="ghost" disabled={busy || !mayDismiss} onClick={() => void act("dismiss")}>
            {msg("agent.clone.remove")}
          </Button>
        )}
        {canRetry && (
          <Button size="xs" variant="outline" disabled={busy || !mayRetry} onClick={() => void act("retry")}>
            {msg("agent.clone.retry")}
          </Button>
        )}
      </div>
      {running && !copy.stopping && clone.percent !== null && <ProgressBar value={clone.percent} size="sm" />}
      {copy.failures.length > 0 && (
        <ul className="max-h-32 overflow-y-auto text-xs text-muted-foreground">
          {copy.failures.map((failure) => (
            <li key={failure.path} className="break-words">
              <bdi dir="ltr">{failure.path}</bdi> · {failureReason(failure)}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
