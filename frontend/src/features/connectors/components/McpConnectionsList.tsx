"use client";

import * as React from "react";
import { createPortal } from "react-dom";
import { toast } from "react-toastify";
import {
  ApiError,
  addMcpConnection,
  deleteMcpConnection,
  finishMcpConnection,
  getMcpDirectory,
  mcpConnectionSource,
  reconnectMcpConnection,
  removeConnector,
  removeHuggingFaceConnector,
  updateMcpConnection,
  type McpConnection,
  type McpConnectionStart,
  type McpDirectoryEntry,
  type ConnectorProvider,
  type ConnectorStatus,
} from "@/shared/lib/api";
import {
  onMcpDesktopResult,
  takeUnseenMcpDesktopFailure,
  type McpDesktopCallback,
  type McpDesktopMessage,
  type McpDesktopResult,
} from "@/shared/lib/mcp-desktop-finish";
import { startHostedSignIn, useLinkedAccount, wasLinked } from "@/shared/hooks/use-linked-account";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { forgetOAuthReturn } from "@/shared/lib/oauth-return";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { ArrowsClockwise, DownloadSimple, Key, Plug, Plus, Trash, Wrench } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { EmptyState } from "@/shared/ui/empty-state";
// The bare package, not shared/ui/skeleton: the root layout already loads the bone
// styles and theme, and the stylesheet import would break the node tests that load this file.
import Skeleton from "react-loading-skeleton";
import { PanelHeading } from "@/shared/ui/panel-heading";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { SpotlightMask } from "@/features/experience/spotlight";
import {
  CONNECTORS_CHANGED_EVENT,
  mcpClientApp,
  useConnectors,
  useMcpConnections,
} from "../hooks/use-connectors";
import { NAME_RE, isValidMcpUrl, nameFromUrl, serverHost } from "../lib/mcp-servers";
import { ConnectorDirectory, PRESET_MARKS } from "./ConnectorDirectory";
import { DatasetCredentialForm } from "./DatasetCredentialForm";
import { McpImportForm } from "./McpImportForm";
import { McpToolApprovals, ToolsReveal } from "./McpToolApprovals";
import { DATASET_PROVIDERS, providerMeta, type ProviderMeta } from "./providers";

const TOAST_OPTIONS = { position: "top-center" } as const;

// The web callback opens in a new tab, which has no React state from this one.
// That tab removes this key when the sign-in ends; the first tab then reloads its list.
const PENDING_KEY = "skynet.mcp.pending";

// The callback tab writes the time here after each finish, so every other tab
// reloads, also for an older sign-in whose id is no longer the pending one.
// It holds no id and no handle.
const CHANGED_KEY = "skynet.mcp.changed";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// Above the Settings modal, like the setup tour's mask.
const SPOTLIGHT_Z = 60;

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
export function announceWebFinish() {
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

/** The provider of a dataset connection: the backend gives it the provider's name and no server URL. */
function datasetProvider(connection: McpConnection): ConnectorProvider | null {
  if (connection.server_url) return null;
  return DATASET_PROVIDERS.find((id) => id === connection.name) ?? null;
}

/**
 * An old dataset row of a provider that now connects only as a remote preset
 * (SKY-1321). It serves no tools, so it is not connected, and its preset
 * connects it again.
 */
function retiredDataset(connection: McpConnection): boolean {
  return !connection.server_url && datasetProvider(connection) === null;
}

/** How a dataset connector signs in: OAuth on the web. */
type DatasetSignIn = "oauth";

// Langfuse's MCP server takes no OAuth sign-in, so it keeps its pasted keys (SKY-1321).
// Every other data source connects as a built-in MCP server.
const KEY_ONLY_PROVIDERS: readonly ConnectorProvider[] = ["langfuse"];

/** The sign-in of a dataset connector; pasted credentials stay a second way when it has fields. */
function datasetSignIn(meta: ProviderMeta, status: ConnectorStatus | null): DatasetSignIn | null {
  if (meta.oauthButton && status?.oauth_available) return "oauth";
  return null;
}

/**
 * Forget a provider's stored credential. Deleting a dataset row keeps a
 * repository host's token, because repository reads use it; the user still
 * removes it here.
 */
function removeLink(id: ConnectorProvider) {
  return id === "huggingface" ? removeHuggingFaceConnector() : removeConnector(id);
}

/** The account line of a linked provider, and the hint for a credential that the provider rejected. */
function LinkDetails({ meta, link }: { meta: ProviderMeta; link: ConnectorStatus | null }) {
  return (
    <>
      {link?.connected && link.account_label && (
        <span dir="auto" className="min-w-0 break-all text-start text-xs text-muted-foreground">
          {link.account_label}
        </span>
      )}
      {link?.connected && link.status === "invalid" && (
        <span role="alert" className="text-start text-xs text-destructive">
          {formatMsg("connectors.reconnect_hint", { provider: meta.name })}
        </span>
      )}
    </>
  );
}

/** The reconnect actions of a dataset connector: its sign-in, and the credential form when it has fields. */
function DatasetReconnect({
  meta,
  label,
  busy,
  signIn,
  onReconnect,
  onAddKey,
}: {
  meta: ProviderMeta;
  label: string;
  busy: boolean;
  signIn: boolean;
  onReconnect: () => void;
  onAddKey: () => void;
}) {
  return (
    <>
      <Button
        variant="ghost"
        size="icon-sm"
        onClick={onReconnect}
        disabled={busy}
        className="text-muted-foreground hover:text-foreground"
        aria-label={formatMsg("connectors.mcp.reconnect", { name: label })}
      >
        {busy ? <Spinner /> : <ArrowsClockwise className="size-4" />}
      </Button>
      {signIn && meta.fields.length > 0 && (
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={onAddKey}
          disabled={busy}
          className="text-muted-foreground hover:text-foreground"
          aria-label={formatMsg("connectors.mcp.add_key", { name: meta.name })}
        >
          <Key className="size-4" />
        </Button>
      )}
    </>
  );
}

/**
 * Dims everything but one element, in the setup tour's style, until the
 * user's first click or key press. The dim never takes the click itself.
 */
function Spotlight({ target, onDone }: { target: () => HTMLElement | null; onDone: () => void }) {
  const [rect, setRect] = React.useState<DOMRect | null>(null);
  React.useEffect(() => {
    let raf = 0;
    let last = "";
    let still = 0;
    // Polled while the modal opens and scrolls the element into view; it stops once the
    // element holds still, and a scroll or resize measures it again.
    const tick = () => {
      const r = target()?.getBoundingClientRect();
      const key = r ? `${r.x}|${r.y}|${r.width}|${r.height}` : "";
      if (r && key !== last) {
        last = key;
        still = 0;
        setRect(r);
      } else if (++still > 30) {
        raf = 0;
        return;
      }
      raf = requestAnimationFrame(tick);
    };
    const remeasure = () => {
      still = 0;
      if (!raf) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    // Capture phase, so the press that ends the spotlight still reaches its target.
    window.addEventListener("pointerdown", onDone, true);
    window.addEventListener("keydown", onDone, true);
    window.addEventListener("scroll", remeasure, true);
    window.addEventListener("resize", remeasure);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("pointerdown", onDone, true);
      window.removeEventListener("keydown", onDone, true);
      window.removeEventListener("scroll", remeasure, true);
      window.removeEventListener("resize", remeasure);
    };
  }, [target, onDone]);
  if (!rect) return null;
  return createPortal(
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 [&_*]:!pointer-events-none"
      style={{ zIndex: SPOTLIGHT_Z }}
    >
      <SpotlightMask targetRect={rect} />
    </div>,
    document.body,
  );
}

type StatusKind = "connected" | "needs_auth" | "failed" | "disabled" | "pending" | "sync";

const STATUS_DOT: Record<StatusKind, string> = {
  connected: "var(--status-success)",
  needs_auth: "var(--status-paused)",
  failed: "var(--status-failed)",
  disabled: "var(--status-cancelled)",
  pending: "var(--status-pending)",
  sync: "var(--status-paused)",
};

/**
 * The badge of a row; a disabled connection shows "Off" whatever its sign-in
 * state. An old remote row on the Mac shows that it must connect again to sync.
 */
function statusKind(connection: McpConnection): StatusKind {
  if (connection.legacy) return "sync";
  if (!connection.enabled) return "disabled";
  if (retiredDataset(connection)) return "pending";
  if (
    connection.status === "connected" ||
    connection.status === "needs_auth" ||
    connection.status === "failed"
  ) {
    return connection.status;
  }
  return "pending";
}

/** A colored dot and the status word, kept together on one line. */
function StatusBadge({ kind }: { kind: StatusKind }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-[0.6875rem] text-muted-foreground">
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
  dataset,
  mark,
  link,
  signIn,
  onAddKey,
  focused,
  errorKey,
  busy,
  canReconnect,
  onReconnect,
  onChange,
  onDeleted,
  children,
}: {
  connection: McpConnection;
  /** The provider of a dataset connection, which has no server to show. */
  dataset: ProviderMeta | null;
  /** The brand mark of the dataset provider or the remote server preset, if any. */
  mark: React.ComponentType<{ size: number }> | null;
  /** The provider's link status, for a dataset connection. */
  link: ConnectorStatus | null;
  /** True when a dataset connection can sign in again, so its credential form is a second way. */
  signIn: boolean;
  onAddKey: () => void;
  /** Deep-linked from an import of this provider: scroll here and frame the row. */
  focused: boolean;
  /** An error from the last callback, shown before the stored one. */
  errorKey: string | null;
  busy: boolean;
  /**
   * False for an old Mac row while the Mac is not linked (it can connect again
   * only on the hosted account), or until the hosted directory loads.
   */
  canReconnect: boolean;
  onReconnect: () => void;
  onChange: (connection: McpConnection) => void;
  onDeleted: () => void;
  /** The credentials form, when it is open on this row. */
  children?: React.ReactNode;
}) {
  const rowRef = React.useRef<HTMLLIElement>(null);
  React.useEffect(() => {
    if (focused) rowRef.current?.scrollIntoView({ block: "center" });
  }, [focused]);
  const [toolsOpen, setToolsOpen] = React.useState(false);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [removing, setRemoving] = React.useState(false);
  const [toggling, setToggling] = React.useState(false);
  const kind = statusKind(connection);
  const source = mcpConnectionSource(connection);
  const Mark = mark;
  // An old Mac row only connects again on the hosted account, or goes away.
  const legacy = connection.legacy === true;
  const connected = !legacy && !retiredDataset(connection) && connection.status === "connected";
  const invalid = dataset !== null && link?.connected === true && link.status === "invalid";
  const error = errorKey ?? connection.last_error;
  const errorText = error
    ? (knownErrorCodeMessage(error, { name: connection.title }) ?? msg("connectors.toast.failed"))
    : null;

  const toggle = async (enabled: boolean) => {
    setToggling(true);
    try {
      onChange(await updateMcpConnection(connection.id, { enabled }, source));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setToggling(false);
    }
  };

  const remove = async () => {
    setRemoving(true);
    try {
      await deleteMcpConnection(connection.id, source);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
      setRemoving(false);
      return;
    }
    try {
      if (dataset) {
        await removeLink(dataset.id);
        toast.success(
          formatMsg("connectors.toast.provider_disconnected", { provider: dataset.name }),
          TOAST_OPTIONS,
        );
      }
    } catch (err) {
      // The row is gone but the credential stays; the reloaded links show it as a link row,
      // whose Disconnect tries the credential delete again.
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setRemoving(false);
      setConfirmOpen(false);
      onDeleted();
    }
  };

  return (
    <li
      ref={rowRef}
      data-mcp-connection={connection.id}
      className={cn(
        "rounded-lg border border-border/50 px-3 py-2.5",
        focused && "border-primary-fill ring-[3px] ring-primary/25",
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          {Mark ? (
            <span className="flex size-5 shrink-0 items-center justify-center" aria-hidden="true">
              <Mark size={18} />
            </span>
          ) : (
            <Plug className="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />
          )}
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span dir="auto" className="text-sm font-medium text-foreground">
                {connection.title}
              </span>
              <StatusBadge kind={kind} />
            </span>
            {dataset ? (
              <>
                <span className="min-w-0 text-start text-xs text-muted-foreground">
                  {msg("connectors.mcp.built_in")}
                </span>
                <LinkDetails meta={dataset} link={link} />
              </>
            ) : (
              <span
                dir="ltr"
                className="min-w-0 break-all text-start text-xs text-muted-foreground"
              >
                {serverHost(connection.server_url)}
              </span>
            )}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          {dataset && (!connected || invalid) ? (
            <DatasetReconnect
              meta={dataset}
              label={connection.title}
              busy={busy}
              signIn={signIn}
              onReconnect={onReconnect}
              onAddKey={onAddKey}
            />
          ) : (
            !connected &&
            canReconnect && (
              <Button
                variant="outline"
                size="sm"
                onClick={onReconnect}
                disabled={busy}
                aria-label={formatMsg(
                  connection.status === "pending"
                    ? "connectors.mcp.connect"
                    : "connectors.mcp.reconnect",
                  { name: connection.title },
                )}
              >
                {busy && <Spinner />}
                {msg(
                  connection.status === "pending"
                    ? "connectors.mcp.connect_button"
                    : "connectors.mcp.reconnect_button",
                )}
              </Button>
            )
          )}
          {connected && connection.enabled && (
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={() => setToolsOpen((open) => !open)}
              aria-expanded={toolsOpen}
              className={cn(
                // On the button: its icon-button [&_svg] timing beats a class on the icon itself.
                "text-muted-foreground hover:text-foreground [&_svg]:duration-300 [&_svg]:ease-[cubic-bezier(0.22,1,0.36,1)]",
                toolsOpen && "text-foreground",
              )}
              aria-label={formatMsg("connectors.mcp.tools", { name: connection.title })}
            >
              <Wrench className={cn("size-4", toolsOpen && "-rotate-45")} />
            </Button>
          )}
          {!legacy && (
            <Switch
              checked={connection.enabled}
              disabled={toggling}
              onCheckedChange={(enabled) => void toggle(enabled)}
              aria-label={formatMsg("connectors.mcp.enabled", { name: connection.title })}
              className="mx-1"
            />
          )}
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
      {children}
      <ToolsReveal show={toolsOpen && connected && connection.enabled}>
        <McpToolApprovals connection={connection} onChange={onChange} />
      </ToolsReveal>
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

/**
 * A provider that is linked but has no dataset row: a Mac copy of the web
 * link, a remote connection of its preset that serves it, or a custom server
 * that holds its name. It shows the link, so the user can see and remove it.
 */
function DatasetLinkRow({
  meta,
  link,
  focused,
  busy,
  signIn,
  onReconnect,
  onAddKey,
  onRemoved,
  children,
}: {
  meta: ProviderMeta;
  link: ConnectorStatus;
  focused: boolean;
  busy: boolean;
  signIn: boolean;
  onReconnect: () => void;
  onAddKey: () => void;
  onRemoved: () => void;
  /** The credentials form, when it is open on this row. */
  children?: React.ReactNode;
}) {
  const rowRef = React.useRef<HTMLLIElement>(null);
  React.useEffect(() => {
    if (focused) rowRef.current?.scrollIntoView({ block: "center" });
  }, [focused]);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [removing, setRemoving] = React.useState(false);
  const invalid = link.status === "invalid";

  const remove = async () => {
    setRemoving(true);
    try {
      await removeLink(meta.id);
      toast.success(
        formatMsg("connectors.toast.provider_disconnected", { provider: meta.name }),
        TOAST_OPTIONS,
      );
      setConfirmOpen(false);
      onRemoved();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setRemoving(false);
    }
  };

  return (
    <li
      ref={rowRef}
      data-dataset-link={meta.id}
      className={cn(
        "rounded-lg border border-border/50 px-3 py-2.5",
        focused && "border-primary-fill ring-[3px] ring-primary/25",
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="flex size-5 shrink-0 items-center justify-center" aria-hidden="true">
            <meta.Mark size={18} />
          </span>
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span dir="auto" className="text-sm font-medium text-foreground">
                {meta.name}
              </span>
              <StatusBadge kind={invalid ? "needs_auth" : "connected"} />
            </span>
            <span className="min-w-0 text-start text-xs text-muted-foreground">
              {msg("connectors.mcp.built_in")}
            </span>
            <LinkDetails meta={meta} link={link} />
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          {invalid && (
            <DatasetReconnect
              meta={meta}
              label={meta.name}
              busy={busy}
              signIn={signIn}
              onReconnect={onReconnect}
              onAddKey={onAddKey}
            />
          )}
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => setConfirmOpen(true)}
            className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
            aria-label={formatMsg("connectors.mcp.disconnect", { name: meta.name })}
          >
            <Trash className="size-4" />
          </Button>
        </div>
      </div>
      {children}
      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        variant="danger"
        title={formatMsg("connectors.mcp.disconnect_title", { name: meta.name })}
        description={msg("connectors.mcp.disconnect_body")}
        cancelLabel={msg("connectors.mcp.cancel")}
        confirmLabel={msg("connectors.disconnect")}
        onConfirm={() => void remove()}
        pending={removing}
      />
    </li>
  );
}

/**
 * The form for a server that is not in the directory: its URL, a name that
 * follows the URL until the user edits it, and an access key for a server with
 * no sign-in. With ``server`` it only asks for a new key of that connection.
 */
function CustomServerForm({
  busy,
  taken,
  server,
  error,
  onSubmit,
  onCancel,
}: {
  busy: boolean;
  taken: ReadonlySet<string>;
  server?: { name: string; url: string };
  /** The failure of the last try; the form stays open, so the user can correct it. */
  error: string | null;
  onSubmit: (name: string, url: string, key: string) => void;
  onCancel: () => void;
}) {
  const [editedName, setName] = React.useState<string | null>(null);
  const [url, setUrl] = React.useState("");
  const [key, setKey] = React.useState("");
  const [touched, setTouched] = React.useState(false);
  const trimmedUrl = server ? server.url : url.trim();
  const name = server ? server.name : (editedName ?? nameFromUrl(trimmedUrl, taken));
  const trimmedName = name.trim();
  const nameOk = NAME_RE.test(trimmedName);
  const urlOk = isValidMcpUrl(trimmedUrl);
  const keyOk = !server || key.trim() !== "";

  const submit = () => {
    setTouched(true);
    if (!nameOk || !urlOk || !keyOk) return;
    onSubmit(trimmedName, trimmedUrl, key.trim());
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") onCancel();
    if (e.key === "Enter") submit();
  };
  const field = (
    id: string,
    label: string,
    fieldError: string | null,
    input: React.ComponentProps<typeof Input>,
    hint?: string,
  ) => (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id} className="text-xs">
        {label}
      </Label>
      <Input
        id={id}
        dir="ltr"
        autoComplete="off"
        spellCheck={false}
        onKeyDown={onKeyDown}
        aria-invalid={fieldError ? true : undefined}
        aria-describedby={fieldError ? `${id}-error` : hint ? `${id}-hint` : undefined}
        className={TOUCH_FIELD_SM}
        {...input}
      />
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
      {fieldError && (
        <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
          {fieldError}
        </p>
      )}
    </div>
  );

  return (
    <div
      className={cn(
        "flex flex-col gap-2.5",
        server ? "mt-2.5" : "rounded-lg border border-border/50 px-3 py-2.5",
      )}
    >
      {!server &&
        field(
          "mcp-custom-url",
          msg("connectors.mcp.field.url"),
          touched && !urlOk ? msg("connectors.mcp.url_invalid") : null,
          {
            type: "url",
            autoFocus: true,
            placeholder: msg("connectors.mcp.field.url_placeholder"),
            value: url,
            onChange: (e) => setUrl(e.target.value),
          },
        )}
      {!server &&
        field(
          "mcp-custom-name",
          msg("connectors.mcp.field.name"),
          touched && !nameOk ? msg("connectors.mcp.name_invalid") : null,
          {
            placeholder: msg("connectors.mcp.field.name_placeholder"),
            value: name,
            onChange: (e) => setName(e.target.value),
          },
        )}
      {field(
        "mcp-custom-key",
        msg(server ? "connectors.mcp.field.key" : "connectors.mcp.field.key_optional"),
        touched && !keyOk ? msg("connectors.mcp.key_required") : null,
        {
          type: "password",
          autoFocus: server !== undefined,
          // A password manager must not offer a site password here.
          autoComplete: "new-password",
          value: key,
          onChange: (e) => setKey(e.target.value),
        },
        server ? undefined : msg("connectors.mcp.field.key_hint"),
      )}
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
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

const ROWS_KEY = "connectors:rows";
const PRESETS_KEY = "connectors:presets";
const PRESET_BONE_WIDTHS = [96, 112, 84, 104];

/** The connections while they load: the rows and connect buttons that the page last showed. */
export function ConnectionsSkeleton() {
  const rows = useSkeletonRows(ROWS_KEY, 56, 2);
  const presets = useSkeletonRows(PRESETS_KEY, 10, 0);
  return (
    <div role="status" className="flex flex-col gap-2.5">
      <span className="sr-only">{msg("share.loading")}</span>
      <ul aria-hidden="true" className="flex flex-col gap-2.5 empty:hidden">
        {Array.from({ length: rows }, (_, row) => (
          <li
            key={row}
            className="flex items-center gap-2.5 rounded-lg border border-border/50 px-3 py-2.5"
          >
            <Skeleton width={20} height={20} borderRadius={4} />
            <div className="flex min-w-0 flex-1 flex-col gap-0.5">
              <Skeleton width="35%" height={14} containerClassName="flex h-5 items-center" />
              <Skeleton width="55%" height={12} containerClassName="flex h-4 items-center" />
            </div>
            <Skeleton width={32} height={18} borderRadius={9} />
          </li>
        ))}
      </ul>
      {presets > 0 && (
        <div aria-hidden="true" className="flex flex-col gap-1.5">
          <PanelHeading className="mb-0">
            <Skeleton width={96} />
          </PanelHeading>
          <ul className="flex flex-wrap gap-1.5">
            {Array.from({ length: presets }, (_, i) => (
              <li key={i} className="flex">
                <Skeleton
                  width={PRESET_BONE_WIDTHS[i % PRESET_BONE_WIDTHS.length]}
                  height={32}
                  containerClassName="leading-none"
                />
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/**
 * Settings → Connectors: the MCP servers of the user, the same on the web and
 * on the Mac. The web app signs in in a new tab and comes back on
 * ``?settings=connectors&mcp=..``. The Mac app signs in in the system browser
 * and comes back through its own deep link: ``skynet://``, or
 * ``skynet-staging://`` in the staging app. Dataset connectors are
 * rows of the same list, built in by Skynet, with no server URL.
 */
export function McpConnectionsList({
  focusProvider = null,
  showHeading = true,
}: {
  /** Deep-linked from an import of this provider: show its row or its connect step. */
  focusProvider?: string | null;
  /** False inside the Connectors tabs, where the tab already names the list. */
  showHeading?: boolean;
}) {
  const { connections, loading, error, replace, refetch } = useMcpConnections();
  const links = useConnectors();
  const local = isLocalMode();
  const account = useLinkedAccount();
  // On the Mac, remote servers live on the linked hosted account, so an unlinked Mac adds none.
  const remoteOpen = !local || (account ? account.linked : wasLinked());
  const client = mcpClientApp();
  const [directory, setDirectory] = React.useState<McpDirectoryEntry[]>([]);
  // An old Mac row connects again only after the read: with no presets known, a
  // preset's name would go as a custom server, which hosted can refuse as reserved.
  const [directoryLoaded, setDirectoryLoaded] = React.useState(false);
  const [directoryError, setDirectoryError] = React.useState(false);
  const [directoryTry, setDirectoryTry] = React.useState(0);
  // The open form below the list: a server by URL, or many from a configuration.
  const [adding, setAdding] = React.useState<"custom" | "import" | null>(null);
  // The connection whose access key the user replaces.
  const [keyFor, setKeyFor] = React.useState<string | null>(null);
  const [formError, setFormError] = React.useState<string | null>(null);
  // The connection whose sign-in runs in a browser now.
  const [pending, setPending] = React.useState<string | null>(null);
  // The id (or preset name) of the start request in flight.
  const [starting, setStarting] = React.useState<string | null>(null);
  // Errors from a callback, per connection. The backend keeps no error for a decline.
  const [callbackErrors, setCallbackErrors] = React.useState<Record<string, string>>({});
  const pendingRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    pendingRef.current = pending;
  }, [pending]);
  // The dataset connector whose credentials form is open.
  const [formFor, setFormFor] = React.useState<ConnectorProvider | null>(null);
  // Web: a dataset sign-in runs in its own tab; the next focus reloads the lists.
  const [datasetPending, setDatasetPending] = React.useState(false);
  const [spotlight, setSpotlight] = React.useState<ConnectorProvider | null>(null);
  const endSpotlight = React.useCallback(() => setSpotlight(null), []);
  const listRef = React.useRef<HTMLElement>(null);
  const connectButton = React.useCallback(
    (id: string) =>
      listRef.current?.querySelector<HTMLElement>(`[data-mcp-connect="${id}"]`) ?? null,
    [],
  );

  React.useEffect(() => {
    if (!remoteOpen) return;
    let cancelled = false;
    setDirectoryError(false);
    getMcpDirectory("hosted")
      .then((res) => {
        if (cancelled) return;
        setDirectory(res.presets);
        setDirectoryLoaded(true);
      })
      .catch(() => {
        if (!cancelled) setDirectoryError(true);
      });
    return () => {
      cancelled = true;
    };
    // The presets are fixed; `available` below hides the ones that are already added.
    // A Mac that links while the list is open reads them then.
  }, [remoteOpen, directoryTry]);

  // Show a finished or failed sign-in on its row. A failure with no connection
  // id changes no row: with two sign-ins open, a guess could pick the wrong one.
  const showResult = React.useCallback(
    (result: McpDesktopResult) => {
      const id = result.ok ? result.connection.id : result.connection;
      if (id) {
        if (pendingRef.current === id) setPending(null);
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
      // The sign-in came back and its finish runs now.
      if (pendingRef.current === message.finishing) setPending(null);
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

  // Web: back from the sign-in tab. The callback finishes in its own tab; this
  // tab only loads the result. On the Mac an unfinished sign-in keeps its row's
  // "Not connected" badge and Connect button.
  React.useEffect(() => {
    if (!pending || local) return;
    const onFocus = () => {
      setPending(null);
      refetch();
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [pending, local, refetch]);

  const showToast = (message: string) => toast.error(message, TOAST_OPTIONS);
  const begin = async (
    key: string,
    start: () => Promise<McpConnectionStart>,
    onError: (message: string) => void = showToast,
  ) => {
    setStarting(key);
    // The new tab copies this tab's sessionStorage. A return path left there by
    // another sign-in would send the callback away before this list finishes it.
    if (!local) forgetOAuthReturn();
    // A tab opened in the click keeps the popup blocker away; the URL comes after the request.
    const tab = local ? null : window.open("", "_blank");
    if (!local && !tab) {
      onError(msg("connectors.mcp.popup_blocked"));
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
      onError(userErrorMessage(err, msg("connectors.toast.failed")));
    } finally {
      setStarting(null);
    }
  };

  const connectDatasetOAuth = async (meta: ProviderMeta) => {
    setStarting(meta.id);
    if (local) {
      try {
        window.location.assign((await meta.startOAuth()).authorize_url);
      } catch (err) {
        toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
        setStarting(null);
      }
      return;
    }
    // The new tab finishes the sign-in on its own Connectors tab. A return path
    // copied into its sessionStorage would send it away first.
    forgetOAuthReturn();
    const tab = window.open("", "_blank");
    if (!tab) {
      toast.error(msg("connectors.mcp.popup_blocked"), TOAST_OPTIONS);
      setStarting(null);
      return;
    }
    try {
      const { authorize_url } = await meta.startOAuth();
      tab.opener = null;
      tab.location.href = authorize_url;
      setDatasetPending(true);
    } catch (err) {
      tab.close();
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setStarting(null);
    }
  };

  React.useEffect(() => {
    if (!datasetPending) return;
    const onFocus = () => {
      setDatasetPending(false);
      notifyConnectorsChanged();
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [datasetPending]);

  const connectDataset = (meta: ProviderMeta) => {
    const signIn = datasetSignIn(meta, links.byProvider(meta.id));
    if (signIn === "oauth") void connectDatasetOAuth(meta);
    // With no link status (the list failed to load) a pasted credential is still a way in.
    else setFormFor(meta.id);
  };

  // A custom server can take a preset's name, so its URL must match the preset's too.
  const presetMark = (connection: McpConnection) =>
    directory.some(
      (preset) => preset.name === connection.name && preset.url === connection.server_url,
    )
      ? (PRESET_MARKS[connection.name] ?? null)
      : null;
  const connectPreset = (preset: McpDirectoryEntry) =>
    void begin(preset.name, () => addMcpConnection({ preset: preset.name, client }, "hosted"));
  const openForm = (form: "custom" | "import" | null) => {
    setFormError(null);
    setKeyFor(null);
    setAdding(form);
  };
  const connectCustom = (name: string, url: string, key: string) => {
    setFormError(null);
    if (key) {
      void connectWithKey(name, url, key);
      return;
    }
    void begin(
      name,
      async () => {
        const started = await addMcpConnection({ name, url, client }, "hosted");
        openForm(null);
        return started;
      },
      setFormError,
    );
  };
  // A key connects at once, so no sign-in tab opens.
  const connectWithKey = async (name: string, url: string, key: string) => {
    setStarting(name);
    try {
      const { connection } = await addMcpConnection(
        { name, url, client, credentials: { token: key } },
        "hosted",
      );
      replace(connection.id, connection);
      setCallbackErrors(({ [connection.id]: _, ...rest }) => rest);
      openForm(null);
      notifyConnectorsChanged();
    } catch (err) {
      setFormError(userErrorMessage(err, msg("connectors.toast.failed")));
    } finally {
      setStarting(null);
    }
  };
  // An old Mac row connects again as a new hosted connection; its token never
  // leaves the Mac. The hosted row takes its place, and a load after the
  // hosted row connects deletes the old one.
  const connectAgain = (connection: McpConnection) =>
    void begin(connection.id, async () => {
      const started = await addMcpConnection(
        directory.some((preset) => preset.name === connection.name)
          ? { preset: connection.name, client }
          : { name: connection.name, url: connection.server_url, client },
        "hosted",
      );
      replace(connection.id, null);
      return started;
    });
  const reconnect = (connection: McpConnection) => {
    if (connection.uses_key && !connection.legacy) {
      openForm(null);
      setKeyFor(connection.id);
      return;
    }
    if (connection.legacy) connectAgain(connection);
    else if (retiredDataset(connection))
      void begin(connection.id, () =>
        addMcpConnection({ preset: connection.name, client }, "hosted"),
      );
    else void begin(connection.id, () => reconnectMcpConnection(connection.id, client, "hosted"));
  };

  // A retired dataset row keeps its name, but its preset stays in the directory to connect it again.
  const names = new Set(connections.filter((c) => !retiredDataset(c)).map((c) => c.name));
  // On the Mac a retired local row stays after its preset connects on the
  // hosted account (SKY-1321): hide it once a live row has its name.
  const shown = connections.filter((c) => !retiredDataset(c) || !names.has(c.name));
  // Until the list loads, no preset is known to be free.
  const listShown = connections.length > 0 || (!loading && !error);
  const linksShown = links.connectors.length > 0 || !links.loading;
  const linksFailed = links.error && links.connectors.length === 0;
  // The link status, not a row's name, says that a provider is linked: a Mac
  // copy of the web link or a remote connection that serves it makes no dataset row.
  const rowProviders = new Set(
    connections.map(datasetProvider).filter((p): p is ConnectorProvider => p !== null),
  );
  const linkedOnly = DATASET_PROVIDERS.filter(
    (id) => !rowProviders.has(id) && links.byProvider(id)?.connected === true,
  ).map(providerMeta);
  const hasEntry = (id: ConnectorProvider) =>
    rowProviders.has(id) || links.byProvider(id)?.connected === true;
  const signInOf = (meta: ProviderMeta) => datasetSignIn(meta, links.byProvider(meta.id)) !== null;
  const datasetIds = new Set<string>(DATASET_PROVIDERS);
  // A provider that is also a dataset connector (Notion, Hugging Face) links once:
  // its preset hides while the provider has an entry.
  const available =
    listShown && linksShown && remoteOpen
      ? directory.filter(
          (preset) =>
            !names.has(preset.name) &&
            !(datasetIds.has(preset.name) && hasEntry(preset.name as ConnectorProvider)),
        )
      : [];
  const keyProviders =
    listShown && linksShown
      ? KEY_ONLY_PROVIDERS.filter((id) => !hasEntry(id)).map(providerMeta)
      : [];
  const listsReady = listShown && linksShown && !linksFailed;
  useRememberedCount(ROWS_KEY, listsReady ? shown.length + linkedOnly.length : null);
  useRememberedCount(
    PRESETS_KEY,
    listsReady && (!remoteOpen || directoryLoaded) ? keyProviders.length + available.length : null,
  );
  const formMeta = formFor ? providerMeta(formFor) : null;
  const formOnRow = formFor !== null && hasEntry(formFor);
  const closeForm = () => setFormFor(null);

  // A deep link from an import shows the provider's row, or marks its connect step.
  const focusDone = React.useRef(false);
  const focusReady = focusProvider !== null && listShown && linksShown;
  React.useEffect(() => {
    if (!focusReady || focusDone.current) return;
    focusDone.current = true;
    const id = DATASET_PROVIDERS.find((p) => p === focusProvider);
    if (!id || hasEntry(id)) return;
    if (KEY_ONLY_PROVIDERS.includes(id)) {
      setFormFor(id);
      return;
    }
    connectButton(id)?.scrollIntoView({ block: "center" });
    setSpotlight(id);
    // Runs once, when both lists are loaded.
  }, [focusReady]);
  // Keyboard users start on the marked button; Enter signs in, Tab moves on.
  React.useEffect(() => {
    if (spotlight) connectButton(spotlight)?.focus({ preventScroll: true });
  }, [spotlight, connectButton]);

  return (
    <section
      ref={listRef}
      aria-labelledby={showHeading ? "mcp-connections-heading" : undefined}
      className="flex flex-col gap-2.5"
    >
      {spotlight && <Spotlight target={() => connectButton(spotlight)} onDone={endSpotlight} />}
      {showHeading && (
        <SettingsHeading id="mcp-connections-heading" icon={Plug}>
          {msg("connectors.mcp.heading")}
        </SettingsHeading>
      )}

      {linksFailed && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p role="alert" className="text-sm text-muted-foreground">
            {msg("connectors.error")}
          </p>
          <RetryIconButton label={msg("connectors.retry")} onClick={links.refetch} />
        </div>
      )}

      {loading && connections.length === 0 ? (
        <ConnectionsSkeleton />
      ) : error && connections.length === 0 ? (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p className="text-sm text-muted-foreground">{msg("connectors.mcp.error")}</p>
          <RetryIconButton label={msg("connectors.retry")} onClick={refetch} />
        </div>
      ) : connections.length === 0 && linkedOnly.length === 0 ? (
        remoteOpen &&
        adding === null && (
          <EmptyState
            variant="list"
            icon={Plug}
            title={msg("connectors.mcp.empty")}
            description={msg("connectors.mcp.empty_description")}
          />
        )
      ) : (
        <ul className="flex flex-col gap-2.5">
          {shown.map((connection) => {
            const provider = datasetProvider(connection);
            const dataset = provider ? providerMeta(provider) : null;
            return (
              <McpConnectionRow
                key={connection.id}
                connection={connection}
                dataset={dataset}
                mark={dataset?.Mark ?? presetMark(connection)}
                link={provider ? links.byProvider(provider) : null}
                signIn={dataset !== null && signInOf(dataset)}
                onAddKey={() => provider && setFormFor(provider)}
                focused={provider !== null && provider === focusProvider}
                errorKey={callbackErrors[connection.id] ?? null}
                busy={starting === connection.id || (provider !== null && starting === provider)}
                canReconnect={
                  retiredDataset(connection)
                    ? remoteOpen && directory.some((preset) => preset.name === connection.name)
                    : !connection.legacy || (remoteOpen && directoryLoaded)
                }
                onReconnect={() => (dataset ? connectDataset(dataset) : reconnect(connection))}
                onChange={(next) => replace(connection.id, next)}
                onDeleted={() => {
                  replace(connection.id, null);
                  notifyConnectorsChanged();
                }}
              >
                {formMeta && formOnRow && formFor === provider && (
                  <DatasetCredentialForm meta={formMeta} onDone={closeForm} />
                )}
                {keyFor === connection.id && (
                  <CustomServerForm
                    busy={starting !== null}
                    taken={names}
                    server={{ name: connection.name, url: connection.server_url }}
                    error={formError}
                    onSubmit={connectCustom}
                    onCancel={() => openForm(null)}
                  />
                )}
              </McpConnectionRow>
            );
          })}
          {linkedOnly.map((meta) => (
            <DatasetLinkRow
              key={meta.id}
              meta={meta}
              link={links.byProvider(meta.id) as ConnectorStatus}
              focused={meta.id === focusProvider}
              busy={starting === meta.id}
              signIn={signInOf(meta)}
              onReconnect={() => connectDataset(meta)}
              onAddKey={() => setFormFor(meta.id)}
              onRemoved={notifyConnectorsChanged}
            >
              {formMeta && formOnRow && formFor === meta.id && (
                <DatasetCredentialForm meta={formMeta} onDone={closeForm} />
              )}
            </DatasetLinkRow>
          ))}
        </ul>
      )}

      {local && !remoteOpen && (
        <div className="flex flex-col items-start gap-2 rounded-lg border border-border/50 px-3 py-2.5">
          <p className="text-xs text-muted-foreground">{msg("connectors.mcp.link_prompt")}</p>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void startHostedSignIn()}
          >
            {msg("local_identity.sign_in")}
          </Button>
        </div>
      )}

      {remoteOpen && adding === "custom" && (
        <CustomServerForm
          busy={starting !== null}
          taken={names}
          error={formError}
          onSubmit={connectCustom}
          onCancel={() => openForm(null)}
        />
      )}
      {remoteOpen && adding === "import" && <McpImportForm onClose={() => openForm(null)} />}
      {listShown && remoteOpen && adding === null && (
        <div className="flex flex-wrap gap-1.5">
          <Button variant="outline" size="sm" onClick={() => openForm("custom")}>
            <Plus className="size-4" aria-hidden="true" />
            {msg("connectors.mcp.add_custom")}
          </Button>
          <Button variant="outline" size="sm" onClick={() => openForm("import")}>
            <DownloadSimple className="size-4" aria-hidden="true" />
            {msg("connectors.import.open")}
          </Button>
        </div>
      )}

      {(available.length > 0 || keyProviders.length > 0) && (
        <ConnectorDirectory
          presets={available}
          keyProviders={keyProviders}
          starting={starting}
          spotlight={spotlight}
          onConnect={connectPreset}
          onAddKey={(meta) => setFormFor(meta.id)}
        >
          {formMeta && !formOnRow && (
            <div className="rounded-lg border border-border/50 px-3 py-2.5">
              <p className="text-sm font-medium text-foreground">
                {formatMsg("connectors.mcp.connect", { name: formMeta.name })}
              </p>
              <DatasetCredentialForm key={formMeta.id} meta={formMeta} onDone={closeForm} />
            </div>
          )}
        </ConnectorDirectory>
      )}
      {remoteOpen && directoryError && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p role="alert" className="text-sm text-muted-foreground">
            {msg("connectors.mcp.directory_error")}
          </p>
          <RetryIconButton
            label={msg("connectors.retry")}
            onClick={() => setDirectoryTry((n) => n + 1)}
          />
        </div>
      )}
    </section>
  );
}
