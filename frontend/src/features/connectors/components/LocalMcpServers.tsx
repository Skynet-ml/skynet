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
  type PluginServer,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { CloudArrowUp, Plus, SignOut, Trash, Wrench } from "@/shared/ui/icons";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { PathPickerButton } from "@/shared/ui/path-picker-button";
import { CliLogos } from "@/shared/ui/provider-logo";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { RemovableRow } from "@/shared/ui/list-motion";
import type { McpFailure } from "@/features/local-engine";
import { CONNECTORS_CHANGED_EVENT } from "../hooks/use-connectors";
import { ENV_NAME_RE, isSignInError, NAME_RE } from "../lib/mcp-servers";
import { shownApproval, shownCommand, shownUrl } from "../lib/shown-command";
import { AgentServerSwitch } from "./AgentServerSwitch";
import { McpToolList, ToolsReveal } from "./McpToolApprovals";
import { ConnectAction, RowAction, TOOLS_ACTION_CLASS } from "./RowAction";
import { ServerLogo } from "./ServerLogo";

const TOAST_OPTIONS = { position: "top-center" } as const;

// Claude Code desktop retries a reconnect after 2, 5, 15, 30 and 60 seconds.
export const RETRY_DELAYS_MS = [2000, 5000, 15000, 30000, 60000] as const;
// A sign-in can end at any moment, so the list is read again at a short, fixed interval.
export const SIGN_IN_POLL_MS = 2000;

// The backend runs a tool with no saved mode as "prompt".
export const DEFAULT_MODE: McpToolApproval = "prompt";
// The probe error of a server that did not start or answer. Only this failure
// retries by itself: a sign-in error would open the browser again on each retry.
const TRANSPORT_FAILURE = "mcp_connection.tools_unavailable";

// The logo of each CLI that the backend imports servers from, by the name it gives.
const SOURCE_SLUGS: Record<string, string> = {
  "Claude Code": "claude-code",
  Codex: "codex-cli",
  Copilot: "copilot",
  Kiro: "kiro",
  Antigravity: "antigravity",
  OpenCode: "opencode",
};

// The engine's name for each of those CLIs that reports a server that did not start.
const FAILURE_SOURCES: Record<string, string> = {
  claudeAgent: "Claude Code",
  codex: "Codex",
  githubCopilot: "Copilot",
};

/** The failure of the CLI's own copy of this server, which Skynet's status does not show. */
export function cliFailure(
  server: LocalMcpServer,
  failures: readonly McpFailure[] | null,
): McpFailure | undefined {
  return failures?.find(
    (failure) =>
      FAILURE_SOURCES[failure.driver] === server.source &&
      failure.server === (server.cli_name ?? server.name),
  );
}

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

/** The error line of a row. The badge already asks for the sign-in, so the line does not repeat it. */
function rowError(server: LocalMcpServer, name: string): string | null {
  if (!server.enabled || !server.error) return null;
  if (server.status === "needs_auth" && isSignInError(server.error)) return null;
  return knownErrorCodeMessage(server.error, { name }) ?? msg("connectors.toast.failed");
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

/** One local server: name, status, command or URL, last error and its actions. */
export function LocalServerRow({
  server,
  busy,
  failure,
  cliSigningIn = false,
  locked = false,
  onConnect,
  onCliSignIn,
  onMove,
  onChange,
  onRemoved,
}: {
  server: LocalMcpServer;
  busy: boolean;
  /** The CLI that this server came from could not start its own copy. */
  failure?: McpFailure;
  cliSigningIn?: boolean;
  /** The organization manages the servers: the row only shows its state and its tools. */
  locked?: boolean;
  onCliSignIn?: (failure: McpFailure) => Promise<void>;
  onConnect: () => void;
  /** Move the server to the account; absent for one that only this Mac can use. */
  onMove?: () => void;
  onChange: (server: LocalMcpServer) => void;
  onRemoved: () => void;
}) {
  const [toolsOpen, setToolsOpen] = React.useState(false);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [working, setWorking] = React.useState(false);
  const kind = statusKind(server);
  const connected = server.enabled && server.status === "connected";
  const errorText = rowError(server, server.name);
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
    <RemovableRow
      rowId={`mac:${server.name}`}
      data-local-mcp-server={server.name}
      className="rounded-lg border border-border/50 px-3 py-2.5"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <ServerLogo
            name={server.name}
            version={`${server.command ?? ""} ${server.args.join(" ")} ${server.url ?? ""} ${connected}`}
          />
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span dir="ltr" className="text-sm font-medium text-foreground">
                {server.name}
              </span>
              {server.source && (
                <CliLogos
                  of={[{ slug: SOURCE_SLUGS[server.source] ?? server.source, cli: server.source }]}
                />
              )}
              <span className="inline-flex shrink-0 items-center gap-1 text-[0.6875rem] text-muted-foreground">
                <span
                  aria-hidden="true"
                  className="size-2"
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
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          {server.enabled && !connected && (
            <ConnectAction name={server.name} busy={busy} onClick={onConnect} />
          )}
          {connected && failure?.signIn && onCliSignIn && (
            <ConnectAction
              name={server.name}
              busy={cliSigningIn}
              onClick={() => void run(() => onCliSignIn(failure))}
            />
          )}
          {connected && (
            <RowAction
              label={formatMsg("connectors.mcp.tools", { name: server.name })}
              onClick={() => setToolsOpen((open) => !open)}
              aria-expanded={toolsOpen}
              className={cn(TOOLS_ACTION_CLASS, toolsOpen && "text-foreground")}
            >
              <Wrench className={cn("size-4", toolsOpen && "-rotate-45")} />
            </RowAction>
          )}
          {onMove && !locked && (
            <RowAction
              label={formatMsg("connectors.local_mcp.move", { name: server.name })}
              onClick={onMove}
              disabled={busy}
            >
              <CloudArrowUp className="size-4 group-hover/btn:-translate-y-0.5 group-active/btn:scale-75" />
            </RowAction>
          )}
          {server.type === "http" && (
            <RowAction
              label={formatMsg("connectors.local_mcp.sign_out", { name: server.name })}
              onClick={() => void signOut()}
              disabled={working}
            >
              <SignOut className="size-4 group-hover/btn:translate-x-0.5 rtl:-scale-x-100 rtl:group-hover/btn:-translate-x-0.5" />
            </RowAction>
          )}
          <Switch
            checked={server.enabled}
            disabled={working || busy || locked}
            onCheckedChange={(on) => void toggle(on)}
            aria-label={formatMsg("connectors.mcp.enabled", { name: server.name })}
            className="mx-1"
          />
          {!locked && (
            <RowAction
              label={formatMsg("connectors.local_mcp.remove", { name: server.name })}
              onClick={() => setConfirmOpen(true)}
              className="hover:bg-destructive/10 hover:text-destructive"
            >
              <Trash className="size-4 group-hover/btn:-rotate-12" />
            </RowAction>
          )}
        </div>
      </div>
      {errorText && (
        <p role="alert" className="mt-1.5 text-xs text-destructive">
          {errorText}
        </p>
      )}
      {server.enabled && failure && (
        <p role="alert" className="mt-1.5 text-xs text-destructive">
          {formatMsg(failure.signIn ? "local_engine.mcp.sign_in" : "local_engine.mcp.failed", {
            cli: server.source ?? "",
          })}
        </p>
      )}
      {server.source && <AgentServerSwitch name={server.cli_name ?? server.name} locked={locked} />}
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
    </RemovableRow>
  );
}

/** The fields of a server that this Mac starts: a command, its arguments and its variable names. */
export function CommandServerForm({
  busy,
  taken,
  error,
  autoFocus,
  onSubmit,
  onCancel,
}: {
  busy: boolean;
  taken: readonly string[];
  /** The failure of the last try; the form stays open, so the user can correct it. */
  error: string | null;
  autoFocus: boolean;
  onSubmit: (body: LocalMcpServerInput) => void;
  onCancel: () => void;
}) {
  const [name, setName] = React.useState("");
  const [command, setCommand] = React.useState("");
  const [args, setArgs] = React.useState("");
  const [env, setEnv] = React.useState("");
  const [touched, setTouched] = React.useState(false);
  const trimmedName = name.trim();
  const envNames = lines(env).map((line) => line.trim());
  const errors = {
    name: !NAME_RE.test(trimmedName)
      ? msg("connectors.mcp.name_invalid")
      : taken.includes(trimmedName)
        ? msg("connectors.local_mcp.name_taken")
        : null,
    command: !command.trim() ? msg("connectors.local_mcp.command_invalid") : null,
    env: !envNames.every((line) => ENV_NAME_RE.test(line))
      ? msg("connectors.local_mcp.env_invalid")
      : null,
  };
  const shown = (error: string | null) => (touched ? error : null);

  const submit = () => {
    setTouched(true);
    if (Object.values(errors).some(Boolean)) return;
    onSubmit({
      name: trimmedName,
      type: "stdio",
      command: command.trim(),
      args: lines(args),
      env: envNames,
    });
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
    <div className="flex flex-col gap-2.5">
      <div className="flex flex-col gap-1">
        <Label htmlFor="local-mcp-name" className="text-xs">
          {msg("connectors.mcp.field.name")}
        </Label>
        <Input
          id="local-mcp-name"
          dir="ltr"
          autoFocus={autoFocus}
          autoComplete="off"
          spellCheck={false}
          placeholder={msg("connectors.mcp.field.name_placeholder")}
          data-tab-fill
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={onKeyDown}
          {...invalid("local-mcp-name", shown(errors.name))}
          className={TOUCH_FIELD_SM}
        />
        {fieldError("local-mcp-name", shown(errors.name))}
      </div>
      <div className="flex flex-col gap-1">
        <Label htmlFor="local-mcp-command" className="text-xs">
          {msg("connectors.local_mcp.type.stdio")}
        </Label>
        <div className="flex items-center gap-1">
          <Input
            id="local-mcp-command"
            dir="ltr"
            autoComplete="off"
            spellCheck={false}
            placeholder="npx"
            data-tab-fill
            value={command}
            onChange={(e) => setCommand(e.target.value)}
            onKeyDown={onKeyDown}
            {...invalid("local-mcp-command", shown(errors.command))}
            className={cn(TOUCH_FIELD_SM, "font-mono")}
          />
          <PathPickerButton kind="file" reader="computer" onPick={setCommand} />
        </div>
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
          data-tab-fill
          value={env}
          onChange={(e) => setEnv(e.target.value)}
          onKeyDown={onKeyDown}
          {...invalid("local-mcp-env", shown(errors.env))}
          className="font-mono"
        />
        <p className="text-xs text-muted-foreground">{msg("connectors.local_mcp.env_hint")}</p>
        {fieldError("local-mcp-env", shown(errors.env))}
      </div>
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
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
 * The MCP servers that this Mac runs itself, for the one connectors list; empty
 * on the web. The backend opens a server's sign-in in the system browser; this
 * hook reads the result. A plugin's servers show with the plugin only: name it to get them.
 */
export function useLocalMcpServers(plugin?: string) {
  const local = isLocalMode();
  const [all, setServers] = React.useState<LocalMcpServer[]>([]);
  const [loading, setLoading] = React.useState(local);
  const [error, setError] = React.useState(false);
  const [busy, setBusy] = React.useState<ReadonlySet<string>>(new Set());
  const [submitting, setSubmitting] = React.useState(false);
  const timers = React.useRef(new Map<string, ReturnType<typeof setTimeout>>());
  // Each follow of a row gets a new number; a request that returns under an old
  // number, or after unmount, starts nothing.
  const follows = React.useRef(new Map<string, number>());
  const followSeq = React.useRef(0);
  const mounted = React.useRef(false);
  // Only the newest read of the list counts: an older one can still hold a removed server.
  const loadSeq = React.useRef(0);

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
    const id = ++loadSeq.current;
    try {
      const list = (await listLocalMcpServers()).servers;
      if (id !== loadSeq.current) return;
      setServers(list);
      setError(false);
      // A sign-in can outlive this page; follow it again after a remount.
      for (const server of list) if (signingIn(server)) follow(server);
    } catch {
      if (id === loadSeq.current) setError(true);
    } finally {
      if (id === loadSeq.current) setLoading(false);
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

  /** Add a server and connect it. Throws when the server was not added. */
  const add = async (body: LocalMcpServerInput) => {
    setSubmitting(true);
    try {
      replace(body.name, await addLocalMcpServer(body));
    } finally {
      setSubmitting(false);
    }
    void connect(body.name);
  };

  /** Show the new state of a row, or drop the row with ``null``. */
  const update = React.useCallback(
    (name: string, next: LocalMcpServer | null) => {
      stopFollow(name);
      replace(name, next);
    },
    [replace, stopFollow],
  );

  const servers = React.useMemo(
    () => all.filter((s) => (plugin ? s.plugin === plugin : !s.plugin)),
    [all, plugin],
  );

  return { servers, loading, error, busy, submitting, reload: load, connect, add, update };
}

/** The MCP servers of one plugin, with sign-in and sign-out. The plugin's own switch turns them on and off. */
export function PluginServers({
  plugin,
  on,
  servers,
  logo,
}: {
  plugin: string;
  /** Whether the plugin is on; no server of a plugin that is off can run. */
  on: boolean;
  servers: PluginServer[];
  /** The plugin's logo, for a server that has none of its own. */
  logo: React.ReactNode;
}) {
  const mac = useLocalMcpServers(plugin);
  const [leaving, setLeaving] = React.useState<string | null>(null);
  const [starting, setStarting] = React.useState<string | null>(null);

  const turnOn = async ({ name, plugin_revision }: LocalMcpServer) => {
    setStarting(name);
    try {
      mac.update(name, await updateLocalMcpServer(name, { enabled: true, plugin_revision }));
      void mac.connect(name);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
      // The plugin can have changed the command again, and the user must see the new one.
      void mac.reload();
    } finally {
      setStarting(null);
    }
  };

  const signOut = async (name: string) => {
    setLeaving(name);
    try {
      mac.update(name, await logoutLocalMcpServer(name));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setLeaving(null);
    }
  };

  return (
    <ul className="flex flex-col gap-2">
      {servers.map(({ name, address }) => {
        const entry = mac.servers.find((server) => server.plugin_server === name);
        const kind = entry && statusKind(entry);
        const connected = kind === "connected";
        const errorText = entry && rowError(entry, name);
        const waits = on && entry?.waits_for_user === true;
        return (
          <li key={name} className="rounded-lg border border-border/50 px-3 py-2.5">
            <div className="flex items-center justify-between gap-3">
              <div className="flex min-w-0 items-center gap-2.5">
                <ServerLogo
                  name={entry?.name}
                  fallback={logo}
                  version={
                    entry &&
                    `${entry.command ?? ""} ${entry.args.join(" ")} ${entry.url ?? ""} ${connected}`
                  }
                />
                <div className="flex min-w-0 flex-col gap-0.5">
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    <span dir="ltr" className="text-sm text-foreground font-medium">
                      {name}
                    </span>
                    {kind && (
                      <span className="inline-flex shrink-0 items-center gap-1 text-[0.6875rem] text-muted-foreground">
                        <span
                          aria-hidden="true"
                          className="size-2"
                          style={{ backgroundColor: STATUS_DOT[kind] }}
                        />
                        {msg(`connectors.mcp.status.${kind}`)}
                      </span>
                    )}
                  </span>
                  {address && (
                    <span
                      dir="ltr"
                      className="min-w-0 break-all text-start font-mono text-xs text-muted-foreground"
                    >
                      {address}
                    </span>
                  )}
                </div>
              </div>
              {waits && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  aria-label={formatMsg("connectors.local_mcp.turn_on_name", { name })}
                  disabled={starting !== null}
                  onClick={() => void turnOn(entry)}
                >
                  {msg("connectors.local_mcp.turn_on")}
                </Button>
              )}
              {entry?.enabled && (
                <div className="flex shrink-0 items-center gap-1.5">
                  {!connected && (
                    <ConnectAction
                      name={name}
                      first={kind === "pending"}
                      busy={mac.busy.has(entry.name)}
                      onClick={() => void mac.connect(entry.name)}
                    />
                  )}
                  {connected && entry.type === "http" && (
                    <RowAction
                      label={formatMsg("connectors.local_mcp.sign_out", { name })}
                      onClick={() => void signOut(entry.name)}
                      disabled={leaving !== null}
                    >
                      <SignOut className="size-4 group-hover/btn:translate-x-0.5 rtl:-scale-x-100 rtl:group-hover/btn:-translate-x-0.5" />
                    </RowAction>
                  )}
                </div>
              )}
            </div>
            {waits && (
              <div className="mt-1.5 flex flex-col gap-1 text-xs text-muted-foreground">
                <p>{msg("connectors.local_mcp.plugin_changed")}</p>
                <dl className="flex flex-col gap-1">
                  {shownApproval(entry.approval ?? {}).map(([part, text]) => (
                    <div key={part}>
                      <dt>{msg(`connectors.local_mcp.approve.${part}`)}</dt>
                      <dd>
                        <code dir="ltr" className="break-all font-mono text-foreground">
                          {text}
                        </code>
                      </dd>
                    </div>
                  ))}
                </dl>
              </div>
            )}
            {errorText && (
              <p role="alert" className="mt-1.5 text-xs text-destructive">
                {errorText}
              </p>
            )}
          </li>
        );
      })}
    </ul>
  );
}
