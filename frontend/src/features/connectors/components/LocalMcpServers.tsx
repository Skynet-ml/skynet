"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  addLocalMcpServer,
  connectLocalMcpServer,
  deleteLocalMcpServer,
  listLocalMcpServers,
  logoutLocalMcpServer,
  updateLocalMcpServer,
  type LocalMcpServer,
  type LocalMcpServerInput,
  type McpToolApproval,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import {
  ArrowsClockwise,
  Desktop,
  DownloadSimple,
  Plus,
  SignOut,
  Trash,
  Wrench,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
// The bare package, not shared/ui/skeleton: the root layout already loads the bone
// styles and theme, and the stylesheet import would break the node tests that load this file.
import Skeleton from "react-loading-skeleton";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Segmented } from "@/shared/ui/segmented";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { CONNECTORS_CHANGED_EVENT } from "../hooks/use-connectors";
import { ENV_NAME_RE, NAME_RE, isValidLocalUrl } from "../lib/mcp-servers";
import { shownCommand, shownUrl } from "../lib/shown-command";
import { McpImportForm } from "./McpImportForm";
import { McpToolList, ToolsReveal } from "./McpToolApprovals";

const TOAST_OPTIONS = { position: "top-center" } as const;

// Claude Code desktop retries a reconnect after 2, 5, 15, 30 and 60 seconds.
export const RETRY_DELAYS_MS = [2000, 5000, 15000, 30000, 60000] as const;
// A sign-in can end at any moment, so the list is read again at a short, fixed interval.
export const SIGN_IN_POLL_MS = 2000;

// The backend runs a tool with no saved mode as "prompt".
const DEFAULT_MODE: McpToolApproval = "prompt";
// The probe error of a server that did not start or answer. Only this failure
// retries by itself: a sign-in error would open the browser again on each retry.
const TRANSPORT_FAILURE = "mcp_connection.tools_unavailable";

type StatusKind = "connected" | "needs_auth" | "failed" | "disabled" | "pending";

const STATUS_DOT: Record<StatusKind, string> = {
  connected: "var(--status-success)",
  needs_auth: "var(--status-paused)",
  failed: "var(--status-failed)",
  disabled: "var(--status-cancelled)",
  pending: "var(--status-pending)",
};

/** The badge of a row; a disabled server shows "Off" whatever its last state. */
function statusKind(server: LocalMcpServer): StatusKind {
  if (!server.enabled) return "disabled";
  if (server.status === "connected" || server.status === "needs_auth" || server.status === "failed")
    return server.status;
  return "pending";
}

/** True while the backend waits for the browser sign-in of this server. */
function signingIn(server: LocalMcpServer): boolean {
  return server.status === "needs_auth" && !!server.authorization_url;
}

/** The non-empty lines of a text field. */
function lines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.replace(/\r$/, ""))
    .filter((line) => line.trim() !== "");
}

/** The tools of one connected server, each with how a run may call it. */
function LocalToolApprovals({
  server,
  onChange,
}: {
  server: LocalMcpServer;
  onChange: (server: LocalMcpServer) => void;
}) {
  const [saving, setSaving] = React.useState(false);
  const tools = server.tools ?? [];

  const setMode = async (tool: string, mode: McpToolApproval) => {
    const before = server.tool_approvals;
    if ((before[tool] ?? DEFAULT_MODE) === mode) return;
    const approvals = { ...before, [tool]: mode };
    // The PATCH replaces the whole map, so one change saves at a time and none is lost.
    setSaving(true);
    onChange({ ...server, tool_approvals: approvals });
    try {
      const saved = await updateLocalMcpServer(server.name, { tool_approvals: approvals });
      // An edit makes the backend forget the probe; a mode change does not change the tools.
      onChange({ ...server, tool_approvals: saved.tool_approvals });
    } catch (err) {
      onChange({ ...server, tool_approvals: before });
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setSaving(false);
    }
  };

  if (tools.length === 0) {
    return (
      <p className="mt-2 border-t border-border/50 pt-2 text-xs text-muted-foreground">
        {msg("connectors.mcp.tools_empty")}
      </p>
    );
  }
  return (
    <McpToolList
      label={formatMsg("connectors.mcp.tools", { name: server.name })}
      tools={tools.map((name) => ({
        name,
        approval: server.tool_approvals[name] ?? DEFAULT_MODE,
      }))}
      onModeChange={(tool, mode) => void setMode(tool, mode)}
      disabled={saving}
    />
  );
}

const SERVERS_KEY = "connectors:local-servers";

/** The server list while it loads: bones in the shape of a server row. */
function LocalServersSkeleton() {
  const rows = useSkeletonRows(SERVERS_KEY, 56, 2);
  return (
    <div role="status">
      <span className="sr-only">{msg("share.loading")}</span>
      <ul aria-hidden="true" className="flex flex-col gap-2.5">
        {Array.from({ length: rows }, (_, row) => (
          <li
            key={row}
            className="flex items-center gap-3 rounded-lg border border-border/50 px-3 py-2.5"
          >
            <div className="flex min-w-0 flex-1 flex-col gap-0.5">
              <Skeleton width="30%" height={14} containerClassName="flex h-5 items-center" />
              <Skeleton width="60%" height={12} containerClassName="flex h-4 items-center" />
            </div>
            <Skeleton width={32} height={18} borderRadius={9} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/** One local server: name, status, command or URL, last error and its actions. */
function LocalServerRow({
  server,
  busy,
  onConnect,
  onChange,
  onRemoved,
}: {
  server: LocalMcpServer;
  busy: boolean;
  onConnect: () => void;
  onChange: (server: LocalMcpServer) => void;
  onRemoved: () => void;
}) {
  const [toolsOpen, setToolsOpen] = React.useState(false);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [working, setWorking] = React.useState(false);
  const kind = statusKind(server);
  const connected = server.enabled && server.status === "connected";
  const errorText =
    server.enabled && server.error
      ? (knownErrorCodeMessage(server.error, { name: server.name }) ??
        msg("connectors.toast.failed"))
      : null;
  const target =
    server.type === "stdio"
      ? shownCommand(server.command ?? "", server.args)
      : shownUrl(server.url ?? "");

  const run = async (action: () => Promise<void>) => {
    setWorking(true);
    try {
      await action();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setWorking(false);
    }
  };
  // The PATCH makes the backend forget the probe, so a server turned on connects again.
  const toggle = (enabled: boolean) =>
    run(async () => {
      onChange(await updateLocalMcpServer(server.name, { enabled }));
      if (enabled) onConnect();
    });
  const signOut = () => run(async () => onChange(await logoutLocalMcpServer(server.name)));
  const remove = () =>
    run(async () => {
      await deleteLocalMcpServer(server.name);
      setConfirmOpen(false);
      onRemoved();
    });

  return (
    <li
      data-local-mcp-server={server.name}
      className="rounded-lg border border-border/50 px-3 py-2.5"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <span dir="ltr" className="text-sm font-medium text-foreground">
              {server.name}
            </span>
            <span className="inline-flex shrink-0 items-center gap-1 text-[0.6875rem] text-muted-foreground">
              <span
                aria-hidden="true"
                className="size-2 rounded-full"
                style={{ backgroundColor: STATUS_DOT[kind] }}
              />
              {msg(`connectors.mcp.status.${kind}`)}
            </span>
          </span>
          <span
            dir="ltr"
            className="min-w-0 whitespace-pre-wrap break-all text-start font-mono text-xs text-muted-foreground"
          >
            {target.text}
          </span>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          {server.enabled && !connected && (
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={onConnect}
              disabled={busy}
              className="text-muted-foreground hover:text-foreground"
              aria-label={formatMsg("connectors.mcp.reconnect", { name: server.name })}
            >
              {busy ? <Spinner /> : <ArrowsClockwise className="size-4" />}
            </Button>
          )}
          {connected && (
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={() => setToolsOpen((open) => !open)}
              aria-expanded={toolsOpen}
              className={cn(
                "text-muted-foreground hover:text-foreground",
                toolsOpen && "text-foreground",
              )}
              aria-label={formatMsg("connectors.mcp.tools", { name: server.name })}
            >
              <Wrench className="size-4" />
            </Button>
          )}
          {server.type === "http" && (
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={() => void signOut()}
              disabled={working}
              className="text-muted-foreground hover:text-foreground"
              aria-label={formatMsg("connectors.local_mcp.sign_out", { name: server.name })}
            >
              <SignOut className="size-4 rtl:-scale-x-100" />
            </Button>
          )}
          <Switch
            checked={server.enabled}
            disabled={working}
            onCheckedChange={(enabled) => void toggle(enabled)}
            aria-label={formatMsg("connectors.mcp.enabled", { name: server.name })}
            className="mx-1"
          />
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => setConfirmOpen(true)}
            className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
            aria-label={formatMsg("connectors.local_mcp.remove", { name: server.name })}
          >
            <Trash className="size-4" />
          </Button>
        </div>
      </div>
      {errorText && (
        <p role="alert" className="mt-1.5 text-xs text-destructive">
          {errorText}
        </p>
      )}
      <ToolsReveal show={toolsOpen && connected}>
        <LocalToolApprovals server={server} onChange={onChange} />
      </ToolsReveal>
      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        variant="danger"
        title={formatMsg("connectors.local_mcp.remove_title", { name: server.name })}
        description={msg("connectors.local_mcp.remove_body")}
        cancelLabel={msg("connectors.mcp.cancel")}
        confirmLabel={msg("connectors.local_mcp.remove_button")}
        onConfirm={() => void remove()}
        pending={working}
      />
    </li>
  );
}

/** The form for a new local server: a stdio command with arguments and variable names, or a URL. */
function AddLocalServerForm({
  busy,
  taken,
  onSubmit,
  onCancel,
}: {
  busy: boolean;
  taken: readonly string[];
  onSubmit: (body: LocalMcpServerInput) => void;
  onCancel: () => void;
}) {
  const [kind, setKind] = React.useState<"stdio" | "http">("stdio");
  const [name, setName] = React.useState("");
  const [command, setCommand] = React.useState("");
  const [args, setArgs] = React.useState("");
  const [env, setEnv] = React.useState("");
  const [url, setUrl] = React.useState("");
  const [touched, setTouched] = React.useState(false);
  const trimmedName = name.trim();
  const envNames = lines(env).map((line) => line.trim());
  const errors = {
    name: !NAME_RE.test(trimmedName)
      ? msg("connectors.mcp.name_invalid")
      : taken.includes(trimmedName)
        ? msg("connectors.local_mcp.name_taken")
        : null,
    command:
      kind === "stdio" && !command.trim() ? msg("connectors.local_mcp.command_invalid") : null,
    env:
      kind === "stdio" && !envNames.every((line) => ENV_NAME_RE.test(line))
        ? msg("connectors.local_mcp.env_invalid")
        : null,
    url:
      kind === "http" && !isValidLocalUrl(url.trim())
        ? msg("connectors.local_mcp.url_invalid")
        : null,
  };
  const shown = (error: string | null) => (touched ? error : null);

  const submit = () => {
    setTouched(true);
    if (Object.values(errors).some(Boolean)) return;
    onSubmit(
      kind === "stdio"
        ? {
            name: trimmedName,
            type: "stdio",
            command: command.trim(),
            args: lines(args),
            env: envNames,
          }
        : { name: trimmedName, type: "http", url: url.trim() },
    );
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") onCancel();
    if (e.key === "Enter" && !(e.target instanceof HTMLTextAreaElement)) submit();
  };

  const fieldError = (id: string, error: string | null) =>
    error && (
      <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
        {error}
      </p>
    );
  const invalid = (id: string, error: string | null) => ({
    "aria-invalid": error ? true : undefined,
    "aria-describedby": error ? `${id}-error` : undefined,
  });

  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-border/50 px-3 py-2.5">
      <Segmented
        size="sm"
        value={kind}
        onChange={setKind}
        options={[
          { value: "stdio", label: msg("connectors.local_mcp.type.stdio") },
          { value: "http", label: msg("connectors.local_mcp.type.http") },
        ]}
        label={msg("connectors.local_mcp.type")}
        className="w-56"
      />
      <div className="flex flex-col gap-1">
        <Label htmlFor="local-mcp-name" className="text-xs">
          {msg("connectors.mcp.field.name")}
        </Label>
        <Input
          id="local-mcp-name"
          dir="ltr"
          autoFocus
          autoComplete="off"
          spellCheck={false}
          placeholder={msg("connectors.mcp.field.name_placeholder")}
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={onKeyDown}
          {...invalid("local-mcp-name", shown(errors.name))}
          className={TOUCH_FIELD_SM}
        />
        {fieldError("local-mcp-name", shown(errors.name))}
      </div>
      {kind === "stdio" ? (
        <>
          <div className="flex flex-col gap-1">
            <Label htmlFor="local-mcp-command" className="text-xs">
              {msg("connectors.local_mcp.type.stdio")}
            </Label>
            <Input
              id="local-mcp-command"
              dir="ltr"
              autoComplete="off"
              spellCheck={false}
              placeholder="npx"
              value={command}
              onChange={(e) => setCommand(e.target.value)}
              onKeyDown={onKeyDown}
              {...invalid("local-mcp-command", shown(errors.command))}
              className={cn(TOUCH_FIELD_SM, "font-mono")}
            />
            {fieldError("local-mcp-command", shown(errors.command))}
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="local-mcp-args" className="text-xs">
              {msg("connectors.local_mcp.field.args")}
            </Label>
            <Textarea
              id="local-mcp-args"
              dir="ltr"
              rows={2}
              autoComplete="off"
              spellCheck={false}
              value={args}
              onChange={(e) => setArgs(e.target.value)}
              onKeyDown={onKeyDown}
              className="font-mono"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="local-mcp-env" className="text-xs">
              {msg("connectors.local_mcp.field.env")}
            </Label>
            <Textarea
              id="local-mcp-env"
              dir="ltr"
              rows={2}
              autoComplete="off"
              spellCheck={false}
              placeholder="API_KEY"
              value={env}
              onChange={(e) => setEnv(e.target.value)}
              onKeyDown={onKeyDown}
              {...invalid("local-mcp-env", shown(errors.env))}
              className="font-mono"
            />
            <p className="text-xs text-muted-foreground">{msg("connectors.local_mcp.env_hint")}</p>
            {fieldError("local-mcp-env", shown(errors.env))}
          </div>
        </>
      ) : (
        <div className="flex flex-col gap-1">
          <Label htmlFor="local-mcp-url" className="text-xs">
            {msg("connectors.mcp.field.url")}
          </Label>
          <Input
            id="local-mcp-url"
            dir="ltr"
            type="url"
            autoComplete="off"
            spellCheck={false}
            placeholder="http://localhost:3000/mcp"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            onKeyDown={onKeyDown}
            {...invalid("local-mcp-url", shown(errors.url))}
            className={TOUCH_FIELD_SM}
          />
          {fieldError("local-mcp-url", shown(errors.url))}
        </div>
      )}
      <KeyFormActions
        submitLabel={msg("connectors.local_mcp.add_button")}
        submitIcon={<Plus className="size-4" aria-hidden="true" />}
        busy={busy}
        disabled={busy}
        onSubmit={submit}
        onCancel={onCancel}
      />
    </div>
  );
}

/**
 * Settings → Connectors, Mac app only: the MCP servers that this Mac runs
 * itself, below the account connectors. The backend opens a server's sign-in
 * in the system browser; this list reads the result.
 */
export function LocalMcpServers() {
  const local = isLocalMode();
  const [servers, setServers] = React.useState<LocalMcpServer[]>([]);
  const [loading, setLoading] = React.useState(local);
  const [error, setError] = React.useState(false);
  const [adding, setAdding] = React.useState(false);
  const [importing, setImporting] = React.useState(false);
  const [busy, setBusy] = React.useState<ReadonlySet<string>>(new Set());
  const [submitting, setSubmitting] = React.useState(false);
  const timers = React.useRef(new Map<string, ReturnType<typeof setTimeout>>());
  // Each follow of a row gets a new number; a request that returns under an old
  // number, or after unmount, starts nothing.
  const follows = React.useRef(new Map<string, number>());
  const followSeq = React.useRef(0);
  const mounted = React.useRef(false);

  const replace = React.useCallback((name: string, next: LocalMcpServer | null) => {
    setServers((list) =>
      next === null
        ? list.filter((s) => s.name !== name)
        : list.some((s) => s.name === name)
          ? list.map((s) => (s.name === name ? next : s))
          : [...list, next],
    );
  }, []);

  const stopFollow = React.useCallback((name: string) => {
    clearTimeout(timers.current.get(name));
    timers.current.delete(name);
    followSeq.current += 1;
    follows.current.set(name, followSeq.current);
  }, []);

  // During a sign-in, read the list until the backend ends it (it has its own
  // timeout). After a server did not answer, retry the connect a fixed number
  // of times, but never after a sign-in.
  const follow = React.useCallback(
    (first: LocalMcpServer) => {
      const run = (server: LocalMcpServer, step: number, signedIn: boolean) => {
        stopFollow(server.name);
        if (!mounted.current) return;
        const id = follows.current.get(server.name);
        const waiting = signingIn(server);
        const retry =
          !signedIn &&
          server.status === "failed" &&
          server.error === TRANSPORT_FAILURE &&
          step < RETRY_DELAYS_MS.length;
        if (!waiting && !retry) return;
        const delay = waiting ? SIGN_IN_POLL_MS : RETRY_DELAYS_MS[step];
        const timer = setTimeout(async () => {
          timers.current.delete(server.name);
          const current = () => mounted.current && follows.current.get(server.name) === id;
          try {
            let next: LocalMcpServer | undefined;
            if (waiting) {
              const { servers: list } = await listLocalMcpServers();
              if (!current()) return;
              // Other rows may have changed since the read started; touch only this one.
              next = list.find((s) => s.name === server.name);
              replace(server.name, next ?? null);
            } else {
              next = await connectLocalMcpServer(server.name);
              if (!current()) return;
              replace(server.name, next);
            }
            if (next) run(next, step + 1, signedIn || waiting);
          } catch {
            // The row keeps its last state; the user can reconnect by hand.
          }
        }, delay);
        timers.current.set(server.name, timer);
      };
      run(first, 0, false);
    },
    [replace, stopFollow],
  );

  React.useEffect(() => {
    mounted.current = true;
    const pending = timers.current;
    return () => {
      mounted.current = false;
      for (const timer of pending.values()) clearTimeout(timer);
      pending.clear();
    };
  }, []);

  const load = React.useCallback(async () => {
    setLoading(true);
    setError(false);
    try {
      const list = (await listLocalMcpServers()).servers;
      setServers(list);
      // A sign-in can outlive this page; follow it again after a remount.
      for (const server of list) if (signingIn(server)) follow(server);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }, [follow]);

  React.useEffect(() => {
    if (!local) return;
    void load();
    const reload = () => void load();
    window.addEventListener(CONNECTORS_CHANGED_EVENT, reload);
    return () => window.removeEventListener(CONNECTORS_CHANGED_EVENT, reload);
  }, [local, load]);

  const markBusy = (name: string, on: boolean) =>
    setBusy((names) => {
      const next = new Set(names);
      if (on) next.add(name);
      else next.delete(name);
      return next;
    });

  const connect = async (name: string) => {
    stopFollow(name);
    markBusy(name, true);
    try {
      const next = await connectLocalMcpServer(name);
      replace(name, next);
      follow(next);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      markBusy(name, false);
    }
  };

  const add = async (body: LocalMcpServerInput) => {
    setSubmitting(true);
    try {
      replace(body.name, await addLocalMcpServer(body));
      setAdding(false);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
      return;
    } finally {
      setSubmitting(false);
    }
    await connect(body.name);
  };

  useRememberedCount(SERVERS_KEY, local && !loading && !error ? servers.length : null);

  if (!local) return null;

  return (
    <section className="flex flex-col gap-2.5">
      {loading && servers.length === 0 ? (
        <LocalServersSkeleton />
      ) : error && servers.length === 0 ? (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p className="text-sm text-muted-foreground">{msg("connectors.local_mcp.error")}</p>
          <RetryIconButton label={msg("connectors.retry")} onClick={() => void load()} />
        </div>
      ) : servers.length === 0 ? (
        adding || importing ? null : (
          <EmptyState
            icon={Desktop}
            iconWrap="tile"
            title={msg("connectors.local_mcp.empty")}
            description={msg("connectors.local_mcp.empty_description")}
            action={{
              label: msg("connectors.local_mcp.add"),
              onClick: () => setAdding(true),
              icon: Plus,
            }}
          />
        )
      ) : (
        <ul className="flex flex-col gap-2.5">
          {servers.map((server) => (
            <LocalServerRow
              key={server.name}
              server={server}
              busy={busy.has(server.name)}
              onConnect={() => void connect(server.name)}
              onChange={(next) => {
                stopFollow(server.name);
                replace(server.name, next);
              }}
              onRemoved={() => {
                stopFollow(server.name);
                replace(server.name, null);
              }}
            />
          ))}
        </ul>
      )}

      {(servers.length > 0 || (!loading && !error)) &&
        (adding ? (
          <AddLocalServerForm
            busy={submitting}
            taken={servers.map((server) => server.name)}
            onSubmit={(body) => void add(body)}
            onCancel={() => setAdding(false)}
          />
        ) : servers.length === 0 ? null : (
          // Matches the Secrets section's add button.
          <Button
            type="button"
            variant="outline"
            onClick={() => setAdding(true)}
            className="w-full"
          >
            <Plus aria-hidden="true" />
            {msg("connectors.local_mcp.add")}
          </Button>
        ))}

      {importing ? (
        <McpImportForm onClose={() => setImporting(false)} />
      ) : (
        !adding &&
        !loading && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setImporting(true)}
            className="self-center"
          >
            <DownloadSimple className="size-4" aria-hidden="true" />
            {msg("connectors.import.open")}
          </Button>
        )
      )}
    </section>
  );
}
