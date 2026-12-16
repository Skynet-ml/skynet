"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  ApiError,
  addMcpConnection,
  deleteMcpConnection,
  finishMcpConnection,
  getMcpDirectory,
  reconnectMcpConnection,
  updateMcpConnection,
  type McpClientApp,
  type McpConnection,
  type McpConnectionStart,
  type McpDirectoryEntry,
} from "@/shared/lib/api";
import {
  onMcpDesktopResult,
  takeUnseenMcpDesktopFailure,
  type McpDesktopCallback,
  type McpDesktopMessage,
  type McpDesktopResult,
} from "@/shared/lib/mcp-desktop-finish";
import { formatMsg, msg } from "@/shared/lib/messages";
import { forgetOAuthReturn } from "@/shared/lib/oauth-return";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { ArrowsClockwise, CircleNotch, Plug, Plus, Trash, Wrench } from "@/shared/ui/icons";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { LoadingState } from "@/shared/ui/loading-state";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { CONNECTORS_CHANGED_EVENT, useMcpConnections } from "../hooks/use-connectors";
import { McpToolApprovals } from "./McpToolApprovals";

const TOAST_OPTIONS = { position: "top-center" } as const;

// The web callback opens in a new tab, which has no React state from this one.
// That tab removes this key when the sign-in ends; the first tab then reloads its list.
const PENDING_KEY = "skynet.mcp.pending";

// The callback tab writes the time here after each finish, so every other tab
// reloads, also for an older sign-in whose id is no longer the pending one.
// It holds no id and no handle.
const CHANGED_KEY = "skynet.mcp.changed";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// The Mac app focuses the window before it sends the callback event. A focus
// with no event in this time means the user closed the browser sign-in.
const MAC_EVENT_GRACE_MS = 1500;

const NAME_RE = /^[a-z][a-z0-9_-]{0,39}$/;

/** The callback result that the web redirect carries; the Mac deep link has the same shape. */
type McpCallback = McpDesktopCallback;

const notifyConnectorsChanged = () => window.dispatchEvent(new Event(CONNECTORS_CHANGED_EVENT));

/** Remember the connection whose web sign-in runs now. */
function writePending(id: string) {
  try {
    window.localStorage.setItem(PENDING_KEY, id);
  } catch {}
}

/** Tell the other tabs that a web sign-in ended. */
function announceWebFinish() {
  try {
    window.localStorage.setItem(CHANGED_KEY, String(Date.now()));
  } catch {}
}

/** Forget the pending web sign-in, but only when it is this connection's. */
function forgetPending(id: string) {
  try {
    if (window.localStorage.getItem(PENDING_KEY) === id)
      window.localStorage.removeItem(PENDING_KEY);
  } catch {}
}

/** True for an HTTPS URL with no query, fragment or credentials, like the backend rule. */
export function isValidMcpUrl(raw: string): boolean {
  if (raw.length > 2048) return false;
  try {
    const url = new URL(raw);
    return (
      url.protocol === "https:" &&
      !!url.hostname &&
      !url.search &&
      !url.hash &&
      !raw.includes("?") &&
      !raw.includes("#") &&
      !url.username &&
      !url.password
    );
  } catch {
    return false;
  }
}

/** The host of a server URL, or the URL itself when it does not parse. */
function serverHost(serverUrl: string): string {
  try {
    return new URL(serverUrl).host;
  } catch {
    return serverUrl;
  }
}

/**
 * Read and remove the web callback from the URL: ``?mcp=..&connection=..``
 * and the ``#handle=..`` fragment. The URL is clean before any request runs,
 * so a reload or a copied link never sends the handle again.
 */
function takeWebCallback(): McpCallback | null {
  const url = new URL(window.location.href);
  const status = url.searchParams.get("mcp");
  if (status === null) return null;
  const handle = new URLSearchParams(url.hash.slice(1)).get("handle");
  const rawConnection = url.searchParams.get("connection");
  const connection = rawConnection !== null && UUID_RE.test(rawConnection) ? rawConnection : null;
  const error = url.searchParams.get("error");
  url.searchParams.delete("mcp");
  url.searchParams.delete("connection");
  url.searchParams.delete("error");
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}`);
  if (status !== "authorized" && status !== "failed") return null;
  return { status, connection, handle, error };
}

type StatusKind = "connected" | "needs_auth" | "failed" | "disabled" | "pending";

const STATUS_DOT: Record<StatusKind, string> = {
  connected: "var(--status-success)",
  needs_auth: "var(--status-paused)",
  failed: "var(--status-failed)",
  disabled: "var(--status-cancelled)",
  pending: "var(--status-pending)",
};

/** The badge of a row; a disabled connection shows "Off" whatever its sign-in state. */
function statusKind(connection: McpConnection): StatusKind {
  if (!connection.enabled) return "disabled";
  if (
    connection.status === "connected" ||
    connection.status === "needs_auth" ||
    connection.status === "failed"
  ) {
    return connection.status;
  }
  return "pending";
}

/** A colored dot and the status word. */
function StatusBadge({ kind }: { kind: StatusKind }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1 text-[0.6875rem] text-muted-foreground">
      <span
        aria-hidden="true"
        className="size-2 rounded-full"
        style={{ backgroundColor: STATUS_DOT[kind] }}
      />
      {msg(`connectors.mcp.status.${kind}`)}
    </span>
  );
}

/** One MCP server: title, host, status, last error and its actions. */
function McpConnectionRow({
  connection,
  errorKey,
  busy,
  onReconnect,
  onChange,
  onDeleted,
}: {
  connection: McpConnection;
  /** An error from the last callback, shown before the stored one. */
  errorKey: string | null;
  busy: boolean;
  onReconnect: () => void;
  onChange: (connection: McpConnection) => void;
  onDeleted: () => void;
}) {
  const [toolsOpen, setToolsOpen] = React.useState(false);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [removing, setRemoving] = React.useState(false);
  const [toggling, setToggling] = React.useState(false);
  const kind = statusKind(connection);
  const connected = connection.status === "connected";
  const error = errorKey ?? connection.last_error;
  const errorText = error
    ? (knownErrorCodeMessage(error, { name: connection.title }) ?? msg("connectors.toast.failed"))
    : null;

  const toggle = async (enabled: boolean) => {
    setToggling(true);
    try {
      onChange(await updateMcpConnection(connection.id, { enabled }));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setToggling(false);
    }
  };

  const remove = async () => {
    setRemoving(true);
    try {
      await deleteMcpConnection(connection.id);
      setConfirmOpen(false);
      onDeleted();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setRemoving(false);
    }
  };

  return (
    <li
      data-mcp-connection={connection.id}
      className="rounded-lg border border-border/50 px-3 py-2.5"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <Plug className="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span dir="auto" className="text-sm font-medium text-foreground">
                {connection.title}
              </span>
              <StatusBadge kind={kind} />
            </span>
            <span dir="ltr" className="min-w-0 break-all text-start text-xs text-muted-foreground">
              {serverHost(connection.server_url)}
            </span>
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          {!connected && (
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={onReconnect}
              disabled={busy}
              className="text-muted-foreground hover:text-foreground"
              aria-label={formatMsg("connectors.mcp.reconnect", { name: connection.title })}
            >
              {busy ? (
                <CircleNotch
                  className="animate-spin motion-reduce:animate-none"
                  aria-hidden="true"
                />
              ) : (
                <ArrowsClockwise className="size-4" />
              )}
            </Button>
          )}
          {connected && connection.enabled && (
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={() => setToolsOpen((open) => !open)}
              aria-expanded={toolsOpen}
              className={cn(
                "text-muted-foreground hover:text-foreground",
                toolsOpen && "text-foreground",
              )}
              aria-label={formatMsg("connectors.mcp.tools", { name: connection.title })}
            >
              <Wrench className="size-4" />
            </Button>
          )}
          <Switch
            checked={connection.enabled}
            disabled={toggling}
            onCheckedChange={(enabled) => void toggle(enabled)}
            aria-label={formatMsg("connectors.mcp.enabled", { name: connection.title })}
            className="mx-1"
          />
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => setConfirmOpen(true)}
            className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
            aria-label={formatMsg("connectors.mcp.disconnect", { name: connection.title })}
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
      {toolsOpen && connected && connection.enabled && (
        <McpToolApprovals connection={connection} onChange={onChange} />
      )}
      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        variant="danger"
        title={formatMsg("connectors.mcp.disconnect_title", { name: connection.title })}
        description={msg("connectors.mcp.disconnect_body")}
        cancelLabel={msg("connectors.mcp.cancel")}
        confirmLabel={msg("connectors.disconnect")}
        onConfirm={() => void remove()}
        pending={removing}
      />
    </li>
  );
}

/** The name and URL form for a server that is not in the directory. */
function CustomServerForm({
  busy,
  onSubmit,
  onCancel,
}: {
  busy: boolean;
  onSubmit: (name: string, url: string) => void;
  onCancel: () => void;
}) {
  const [name, setName] = React.useState("");
  const [url, setUrl] = React.useState("");
  const [touched, setTouched] = React.useState(false);
  const trimmedName = name.trim();
  const trimmedUrl = url.trim();
  const nameError =
    touched && !NAME_RE.test(trimmedName) ? msg("connectors.mcp.name_invalid") : null;
  const urlError = touched && !isValidMcpUrl(trimmedUrl) ? msg("connectors.mcp.url_invalid") : null;

  const submit = () => {
    setTouched(true);
    if (!NAME_RE.test(trimmedName) || !isValidMcpUrl(trimmedUrl)) return;
    onSubmit(trimmedName, trimmedUrl);
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") onCancel();
    if (e.key === "Enter") submit();
  };

  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-border/50 px-3 py-2.5">
      <div className="flex flex-col gap-1">
        <Label htmlFor="mcp-custom-name" className="text-xs">
          {msg("connectors.mcp.field.name")}
        </Label>
        <Input
          id="mcp-custom-name"
          dir="ltr"
          autoFocus
          autoComplete="off"
          spellCheck={false}
          placeholder={msg("connectors.mcp.field.name_placeholder")}
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={onKeyDown}
          aria-invalid={nameError ? true : undefined}
          aria-describedby={nameError ? "mcp-custom-name-error" : undefined}
          className={TOUCH_FIELD_SM}
        />
        {nameError && (
          <p id="mcp-custom-name-error" role="alert" className="text-xs text-destructive">
            {nameError}
          </p>
        )}
      </div>
      <div className="flex flex-col gap-1">
        <Label htmlFor="mcp-custom-url" className="text-xs">
          {msg("connectors.mcp.field.url")}
        </Label>
        <Input
          id="mcp-custom-url"
          dir="ltr"
          type="url"
          autoComplete="off"
          spellCheck={false}
          placeholder={msg("connectors.mcp.field.url_placeholder")}
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={onKeyDown}
          aria-invalid={urlError ? true : undefined}
          aria-describedby={urlError ? "mcp-custom-url-error" : undefined}
          className={TOUCH_FIELD_SM}
        />
        {urlError && (
          <p id="mcp-custom-url-error" role="alert" className="text-xs text-destructive">
            {urlError}
          </p>
        )}
      </div>
      <KeyFormActions
        submitLabel={msg("connectors.mcp.connect_button")}
        submitIcon={<Plug className="size-4" aria-hidden="true" />}
        busy={busy}
        disabled={busy}
        onSubmit={submit}
        onCancel={onCancel}
      />
    </div>
  );
}

/**
 * Settings → Connectors: the MCP servers of the user, the same on the web and
 * on the Mac. The web app signs in in a new tab and comes back on
 * ``?settings=connectors&mcp=..``. The Mac app signs in in the system browser
 * and comes back through the ``skynet://`` deep link.
 */
export function McpConnectionsList() {
  const { connections, loading, error, replace, refetch } = useMcpConnections();
  const local = isLocalMode();
  const client: McpClientApp = local ? "mac" : "web";
  const [directory, setDirectory] = React.useState<McpDirectoryEntry[]>([]);
  const [customOpen, setCustomOpen] = React.useState(false);
  // The connection whose sign-in runs in a browser now.
  const [pending, setPending] = React.useState<string | null>(null);
  // The id (or preset name) of the start request in flight.
  const [starting, setStarting] = React.useState<string | null>(null);
  const [notFinished, setNotFinished] = React.useState(false);
  // Errors from a callback, per connection. The backend keeps no error for a decline.
  const [callbackErrors, setCallbackErrors] = React.useState<Record<string, string>>({});
  const pendingRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    pendingRef.current = pending;
  }, [pending]);

  React.useEffect(() => {
    let cancelled = false;
    getMcpDirectory()
      .then((res) => {
        if (!cancelled) setDirectory(res.presets);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
    // The presets are fixed; `available` below hides the ones that are already added.
  }, []);

  // Show a finished or failed sign-in on its row. A failure with no connection
  // id changes no row: with two sign-ins open, a guess could pick the wrong one.
  const showResult = React.useCallback(
    (result: McpDesktopResult) => {
      const id = result.ok ? result.connection.id : result.connection;
      if (id) {
        if (pendingRef.current === id) {
          setPending(null);
          setNotFinished(false);
        }
        forgetPending(id);
      }
      if (result.ok) {
        const connection = result.connection;
        replace(connection.id, connection);
        setCallbackErrors(({ [connection.id]: _, ...rest }) => rest);
        toast.success(
          formatMsg("connectors.toast.provider_connected", { provider: connection.title }),
          TOAST_OPTIONS,
        );
        notifyConnectorsChanged();
        return;
      }
      const fallback = msg("connectors.toast.failed");
      toast.error(
        result.cause !== undefined
          ? userErrorMessage(result.cause, fallback)
          : (knownErrorCodeMessage(result.error ?? "") ?? fallback),
        TOAST_OPTIONS,
      );
      if (!id) return;
      if (result.error) setCallbackErrors((prev) => ({ ...prev, [id]: result.error as string }));
      refetch();
    },
    [replace, refetch],
  );

  // Web: the callback lands on this page, in the tab that the sign-in opened,
  // and this list finishes it.
  React.useEffect(() => {
    if (local) return;
    const callback = takeWebCallback();
    if (!callback) return;
    void (async () => {
      if (callback.status === "authorized" && callback.connection && callback.handle) {
        const connectionId = callback.connection;
        try {
          showResult({
            ok: true,
            connection: await finishMcpConnection(connectionId, callback.handle),
          });
        } catch (cause) {
          const error = cause instanceof ApiError ? (cause.code ?? null) : null;
          showResult({ ok: false, connection: connectionId, error, cause });
        }
      } else {
        showResult({
          ok: false,
          connection: callback.connection,
          error: callback.error ?? "mcp_connection.declined",
        });
      }
      announceWebFinish();
    })();
    // Runs once on mount: the URL is read and cleared in the same pass.
  }, []);

  // Mac: the window-wide handler (`shared/lib/mcp-desktop-finish`) finishes the
  // sign-in; this list only shows the result, also one that came while it was closed.
  React.useEffect(() => {
    if (!local) return;
    const missed = takeUnseenMcpDesktopFailure();
    if (missed) showResult(missed);
    return onMcpDesktopResult((message: McpDesktopMessage) => {
      if ("ok" in message) {
        showResult(message);
        return;
      }
      // The sign-in came back and its finish runs now: it is no longer "not finished".
      if (pendingRef.current === message.finishing) {
        setPending(null);
        setNotFinished(false);
      }
    });
  }, [local, showResult]);

  // Web: the sign-in can end in its tab after this tab got focus back. That
  // tab removes the pending key or writes the changed key, and this tab loads the result.
  React.useEffect(() => {
    if (local) return;
    const onStorage = (event: StorageEvent) => {
      if ((event.key === PENDING_KEY && event.newValue === null) || event.key === CHANGED_KEY)
        refetch();
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [local, refetch]);

  // Back from the browser with a sign-in still open.
  React.useEffect(() => {
    if (!pending) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const onFocus = () => {
      if (!local) {
        // The web callback finishes in its own tab; this tab only loads the result.
        setPending(null);
        refetch();
        return;
      }
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (pendingRef.current) setNotFinished(true);
      }, MAC_EVENT_GRACE_MS);
    };
    window.addEventListener("focus", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
      clearTimeout(timer);
    };
  }, [pending, local, refetch]);

  const begin = async (key: string, start: () => Promise<McpConnectionStart>) => {
    setNotFinished(false);
    setStarting(key);
    // The new tab copies this tab's sessionStorage. A return path left there by
    // another sign-in would send the callback away before this list finishes it.
    if (!local) forgetOAuthReturn();
    // A tab opened in the click keeps the popup blocker away; the URL comes after the request.
    const tab = local ? null : window.open("", "_blank");
    if (!local && !tab) {
      toast.error(msg("connectors.mcp.popup_blocked"), TOAST_OPTIONS);
      setStarting(null);
      return;
    }
    try {
      const { connection, authorize_url } = await start();
      replace(connection.id, connection);
      setCallbackErrors(({ [connection.id]: _, ...rest }) => rest);
      // A server that needs no sign-in is connected already.
      if (authorize_url === null) {
        tab?.close();
        return;
      }
      setPending(connection.id);
      if (!local) writePending(connection.id);
      if (tab) {
        tab.opener = null;
        tab.location.href = authorize_url;
      } else {
        window.open(authorize_url, "_blank", "noopener,noreferrer");
      }
    } catch (err) {
      tab?.close();
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setStarting(null);
    }
  };

  const connectPreset = (preset: McpDirectoryEntry) =>
    void begin(preset.name, () => addMcpConnection({ preset: preset.name, client }));
  const connectCustom = (name: string, url: string) =>
    void begin(name, async () => {
      const started = await addMcpConnection({ name, url, client });
      setCustomOpen(false);
      return started;
    });
  const reconnect = (connection: McpConnection) =>
    void begin(connection.id, () => reconnectMcpConnection(connection.id, client));

  const names = new Set(connections.map((c) => c.name));
  // Until the list loads, no preset is known to be free.
  const listShown = connections.length > 0 || (!loading && !error);
  const available = listShown ? directory.filter((preset) => !names.has(preset.name)) : [];

  return (
    <section aria-labelledby="mcp-connections-heading" className="flex flex-col gap-2.5">
      <div className="flex flex-col gap-0.5">
        <h4
          id="mcp-connections-heading"
          className="flex items-center gap-1.5 text-[0.6875rem] font-semibold uppercase tracking-widest text-muted-foreground"
        >
          <Plug className="size-3.5 shrink-0" aria-hidden="true" />
          {msg("connectors.mcp.heading")}
        </h4>
        <p className="text-xs text-muted-foreground">{msg("connectors.mcp.subtitle")}</p>
      </div>

      {notFinished && (
        <p role="status" className="text-xs text-destructive">
          {msg("connectors.mcp.not_finished")}
        </p>
      )}

      {loading && connections.length === 0 ? (
        <LoadingState className="py-4" />
      ) : error && connections.length === 0 ? (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p className="text-sm text-muted-foreground">{msg("connectors.mcp.error")}</p>
          <RetryIconButton label={msg("connectors.retry")} onClick={refetch} />
        </div>
      ) : connections.length === 0 ? (
        <p className="text-xs text-muted-foreground">{msg("connectors.mcp.empty")}</p>
      ) : (
        <ul className="flex flex-col gap-2.5">
          {connections.map((connection) => (
            <McpConnectionRow
              key={connection.id}
              connection={connection}
              errorKey={callbackErrors[connection.id] ?? null}
              busy={starting === connection.id}
              onReconnect={() => reconnect(connection)}
              onChange={(next) => replace(connection.id, next)}
              onDeleted={() => {
                replace(connection.id, null);
                notifyConnectorsChanged();
              }}
            />
          ))}
        </ul>
      )}

      {available.length > 0 && (
        <div className="flex flex-col gap-1.5">
          <p className="text-xs font-medium text-foreground">{msg("connectors.mcp.directory")}</p>
          <ul className="flex flex-wrap gap-1.5">
            {available.map((preset) => (
              <li key={preset.name}>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => connectPreset(preset)}
                  disabled={starting !== null}
                  aria-label={formatMsg("connectors.mcp.connect", { name: preset.title })}
                >
                  {starting === preset.name ? (
                    <CircleNotch
                      className="animate-spin motion-reduce:animate-none"
                      aria-hidden="true"
                    />
                  ) : (
                    <Plug className="size-4" aria-hidden="true" />
                  )}
                  {preset.title}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {customOpen ? (
        <CustomServerForm
          busy={starting !== null}
          onSubmit={connectCustom}
          onCancel={() => setCustomOpen(false)}
        />
      ) : (
        <div>
          <Button variant="ghost" size="sm" onClick={() => setCustomOpen(true)}>
            <Plus className="size-4" aria-hidden="true" />
            {msg("connectors.mcp.add_custom")}
          </Button>
        </div>
      )}
    </section>
  );
}
