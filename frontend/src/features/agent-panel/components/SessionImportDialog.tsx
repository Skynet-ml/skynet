"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { providerName, useHostCliProviders } from "@/features/local-runtime";
import { useWait } from "@/shared/hooks/use-wait";
import { HOST_CLI_PROVIDERS, runCliLabel } from "@/shared/lib/cli-providers";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { EmptyState } from "@/shared/ui/empty-state";
import { ClockCounterClockwise, Trash } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { CheckboxIndicator } from "@/shared/ui/select-checkbox";
import { BusyLabel } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import {
  deleteCliSession,
  importCliSessions,
  listCliSessions,
  type CliSession,
} from "../lib/session-import-api";

// The chat list reads itself again on this event; use-conversation-store.ts listens for it.
const CONVERSATIONS_CHANGED_EVENT = "skynet:conversations-changed";
const ROW_CLASS = "flex items-center gap-3 px-2 py-2";

const sessionKey = (session: CliSession) =>
  `${session.provider}/${session.account}/${session.id}`;

type AcpList = { state: "loading" | "failed" | "ready"; sessions: CliSession[] };

/**
 * Pick sessions that the CLIs already have for a folder, and make chats from them. An ACP CLI
 * must start to list its sessions, so it does that only on a click on its name.
 *
 * Args:
 *   folder: The project folder's path.
 *   onClose: Called when the dialog closes, also after an import.
 */
export function SessionImportDialog({ folder, onClose }: { folder: string; onClose: () => void }) {
  const [sessions, setSessions] = React.useState<CliSession[] | null>(null);
  const [wholeFolderOnly, setWholeFolderOnly] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const [picked, setPicked] = React.useState<ReadonlySet<string>>(new Set());
  const [importing, setImporting] = React.useState(false);
  const [doomed, setDoomed] = React.useState<CliSession | null>(null);
  const [deleting, setDeleting] = React.useState(false);
  const loading = sessions === null && !failed;
  const wait = useWait({ key: "cli-sessions", active: loading, failed });
  const { providers } = useHostCliProviders();
  // "acp:cursor" is Cursor's CLI, which the app calls Grok Build everywhere.
  const acpClis = (providers ?? [])
    .filter((row) => row.kind === "acp" && row.installed && row.enabled)
    .map((row) => ({ id: row.id, name: row.id === "acp:cursor" ? "Grok Build" : providerName(row) }));
  const [acpLists, setAcpLists] = React.useState<Readonly<Record<string, AcpList>>>({});
  const acpRequests = React.useRef<AbortController | null>(null);
  React.useEffect(() => {
    const requests = new AbortController();
    acpRequests.current = requests;
    setAcpLists({});
    return () => requests.abort();
  }, [folder]);
  const shown = [...(sessions ?? []), ...Object.values(acpLists).flatMap((list) => list.sessions)];
  const cliName = (id: string) =>
    HOST_CLI_PROVIDERS[id] ?? acpClis.find((cli) => cli.id === id)?.name ?? runCliLabel(id);

  const listAcp = async (provider: string) => {
    const { signal } = acpRequests.current!;
    const keep = (list: AcpList) => {
      if (!signal.aborted) setAcpLists((current) => ({ ...current, [provider]: list }));
    };
    keep({ state: "loading", sessions: [] });
    try {
      keep({ state: "ready", sessions: (await listCliSessions(folder, signal, provider)).sessions });
    } catch {
      keep({ state: "failed", sessions: [] });
    }
  };

  React.useEffect(() => {
    const request = new AbortController();
    listCliSessions(folder, request.signal)
      .then((found) => {
        if (request.signal.aborted) return;
        setSessions(found.sessions);
        setWholeFolderOnly(found.wholeFolderOnly);
      })
      .catch(() => {
        if (!request.signal.aborted) setFailed(true);
      });
    return () => request.abort();
  }, [folder, attempt]);

  const toggle = (key: string) =>
    setPicked((current) => {
      const next = new Set(current);
      if (!next.delete(key)) next.add(key);
      return next;
    });

  const remove = async (session: CliSession) => {
    const key = sessionKey(session);
    setDeleting(true);
    try {
      await deleteCliSession(folder, session);
      setAcpLists((lists) => {
        const list = lists[session.provider];
        if (!list) return lists;
        const sessions = list.sessions.filter((each) => sessionKey(each) !== key);
        return { ...lists, [session.provider]: { ...list, sessions } };
      });
      setPicked((current) => new Set([...current].filter((each) => each !== key)));
      setDoomed(null);
    } catch {
      toast.error(msg("agent.session_import.delete_failed"));
    } finally {
      setDeleting(false);
    }
  };

  const submit = async () => {
    setImporting(true);
    try {
      const chats = await importCliSessions(
        folder,
        shown.filter((session) => picked.has(sessionKey(session))),
      );
      window.dispatchEvent(new window.CustomEvent(CONVERSATIONS_CHANGED_EVENT));
      toast.success(formatMsg("agent.session_import.done", { count: chats.length }));
      onClose();
    } catch {
      toast.error(msg("agent.session_import.failed"));
      setImporting(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !importing && onClose()}>
      <DialogContent className="w-[min(36rem,92vw)] max-w-[min(36rem,92vw)] sm:max-w-xl">
        <DialogTitleRow
          title={msg("agent.session_import.title")}
          description={msg("agent.session_import.description")}
        />
        <div className="relative max-h-[60vh] overflow-y-auto edge-fade-y">
          <WaitProgress wait={wait} label={msg("agent.session_import.loading")} floating />
          {loading && (
            <RowsSkeleton
              rows={4}
              label={msg("agent.session_import.loading")}
              rowClassName={ROW_CLASS}
              icon={20}
              meta
            />
          )}
          {failed && (
            <EmptyState
              icon={ClockCounterClockwise}
              variant="compact"
              title={msg("agent.session_import.load_failed")}
              action={{
                label: msg("connectors.retry"),
                onClick: () => {
                  setFailed(false);
                  setAttempt((count) => count + 1);
                },
              }}
            />
          )}
          {sessions && shown.length === 0 && (
            <EmptyState
              icon={ClockCounterClockwise}
              variant="compact"
              title={msg(
                wholeFolderOnly ? "agent.session_import.whole_folder" : "agent.session_import.empty",
              )}
            />
          )}
          {shown.map((session) => {
            const key = sessionKey(session);
            const checked = picked.has(key);
            return (
              <div key={key} className="flex items-center hover:bg-accent/60">
              <label className={`${ROW_CLASS} group min-w-0 flex-1 cursor-pointer`}>
                <input
                  type="checkbox"
                  className="peer sr-only"
                  checked={checked}
                  disabled={importing}
                  onChange={() => toggle(key)}
                />
                <CheckboxIndicator checked={checked} />
                <ProviderLogo slug={session.provider} size={18} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm" dir="auto">
                    {session.title || msg("agent.session_import.untitled")}
                  </span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {cliName(session.provider)} · {formatRelativeTime(session.updated_at)}
                    {/* An ACP CLI does not say how many messages a session has. */}
                    {session.message_count > 0 &&
                      ` · ${formatMsg("agent.session_import.messages", { count: session.message_count })}`}
                  </span>
                </span>
              </label>
              {session.can_delete && (
                <TooltipButton tooltip={msg("agent.session_import.delete")}>
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    disabled={importing}
                    aria-label={msg("agent.session_import.delete")}
                    className="me-2 text-muted-foreground hover:text-destructive"
                    onClick={() => setDoomed(session)}
                  >
                    <Trash className="size-3.5" aria-hidden="true" />
                  </Button>
                </TooltipButton>
              )}
              </div>
            );
          })}
        </div>
        {acpClis.length > 0 && (
          <div className="flex flex-col gap-1.5 text-xs text-muted-foreground">
            <div className="flex flex-wrap items-center gap-1.5">
              <span>{msg("agent.session_import.more")}</span>
              {acpClis
                .filter(({ id }) => acpLists[id]?.state !== "ready")
                .map(({ id, name }) => (
                  <Button
                    key={id}
                    variant="outline"
                    size="xs"
                    disabled={importing || acpLists[id]?.state === "loading"}
                    onClick={() => void listAcp(id)}
                  >
                    {/* The logo has its own name, "Cursor" for Grok Build, so only the text names the button. */}
                    <span aria-hidden="true" className="flex">
                      <ProviderLogo slug={id} size={14} />
                    </span>
                    <BusyLabel busy={acpLists[id]?.state === "loading"} name="cli-sessions-acp">
                      <span dir="auto">{name}</span>
                    </BusyLabel>
                  </Button>
                ))}
            </div>
            <div role="status">
              {acpClis.map(({ id, name }) => {
                const list = acpLists[id];
                if (list?.state === "failed")
                  return (
                    <p key={id} className="text-destructive">
                      {formatMsg("agent.session_import.failed_from", { name })}
                    </p>
                  );
                return list?.state === "ready" && !list.sessions.length ? (
                  <p key={id}>{formatMsg("agent.session_import.none_from", { name })}</p>
                ) : null;
              })}
            </div>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" disabled={importing} onClick={onClose}>
            {msg("connectors.mcp.cancel")}
          </Button>
          <Button disabled={picked.size === 0 || importing} onClick={() => void submit()}>
            <BusyLabel busy={importing} name="cli-session-import">
              {msg("agent.session_import.submit")}
            </BusyLabel>
          </Button>
        </DialogFooter>
        <ConfirmDialog
          open={doomed !== null}
          onOpenChange={(open) => !open && setDoomed(null)}
          variant="danger"
          title={msg("agent.session_import.delete_title")}
          description={
            doomed &&
            formatMsg("agent.session_import.delete_description", {
              title: doomed.title || msg("agent.session_import.untitled"),
              name: cliName(doomed.provider),
            })
          }
          confirmLabel={msg("agent.session_import.delete")}
          cancelLabel={msg("connectors.mcp.cancel")}
          pending={deleting}
          pendingName="cli-session-delete"
          onConfirm={() => doomed && void remove(doomed)}
        />
      </DialogContent>
    </Dialog>
  );
}
