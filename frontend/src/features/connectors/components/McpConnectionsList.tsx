"use client";

import * as React from "react";
import { createPortal, flushSync } from "react-dom";
import { toast } from "react-toastify";
import {
  ApiError,
  addMcpConnection,
  deleteLocalMcpServer,
  deleteMcpConnection,
  finishMcpConnection,
  getMcpDirectory,
  listLocalMcpServers,
  listMcpConnections,
  mcpConnectionSource,
  reconnectMcpConnection,
  removeConnector,
  removeHuggingFaceConnector,
  signOutMcpConnection,
  updateMcpConnection,
  type McpConnection,
  type McpConnectionStart,
  type McpDirectoryEntry,
  type McpToolApproval,
  type LocalMcpServer,
  type LocalMcpServerInput,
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
import { useWait } from "@/shared/hooks/use-wait";
import { startHostedSignIn, useLinkedAccount, wasLinked } from "@/shared/hooks/use-linked-account";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import {
  hintedCount,
  rememberLayout,
  screenRows,
  useLayoutHint,
  useRememberedCount,
  useSkeletonRows,
} from "@/shared/lib/layout-hint";
import { forgetOAuthReturn } from "@/shared/lib/oauth-return";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import {
  Check,
  Desktop,
  FunnelSimple,
  Globe,
  Key,
  Plug,
  Plus,
  SignOut,
  Trash,
  Wrench,
  type Icon,
} from "@/shared/ui/icons";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { EmptyState } from "@/shared/ui/empty-state";
import { LogoMarquee } from "@/shared/ui/logo-marquee";
import { PanelHeading } from "@/shared/ui/panel-heading";
import { SearchInput } from "@/shared/ui/search-input";
import { Bone, IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Segmented } from "@/shared/ui/segmented";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { refuseInvalidFields } from "@/shared/ui/field-error";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { SpotlightMask } from "@/features/experience/spotlight";
import { useMcpFailures } from "@/features/local-engine";
import {
  CONNECTORS_CHANGED_EVENT,
  mcpClientApp,
  useConnectors,
  useMcpConnections,
} from "../hooks/use-connectors";
import {
  NAME_RE,
  isSignInError,
  isValidLocalUrl,
  isValidMcpUrl,
  nameFromUrl,
  serverHost,
  serverKey,
} from "../lib/mcp-servers";
import { shownUrl } from "../lib/shown-command";
import {
  categoryName,
  ConnectorDirectory,
  groupByCategory,
  KEY_PROVIDER_CATEGORY,
  MONO_MARKS,
  PRESET_MARKS,
  presetHost,
} from "./ConnectorDirectory";
import { CodexApprovals } from "./CodexApprovals";
import { ConnectorPage } from "./ConnectorPage";
import { DatasetCredentialForm } from "./DatasetCredentialForm";
import {
  cliFailure,
  CommandServerForm,
  DEFAULT_MODE,
  LocalServerRow,
  useLocalMcpServers,
} from "./LocalMcpServers";
import { McpToolApprovals, ToolsReveal } from "./McpToolApprovals";
import { DATASET_PROVIDERS, providerMeta, type ProviderMeta } from "./providers";
import { ConnectAction, RowAction, TOOLS_ACTION_CLASS } from "./RowAction";
import { ServerLogo } from "./ServerLogo";

const TOAST_OPTIONS = { position: "top-center" } as const;

// The web callback opens in a new tab, which has no React state from this one.
// That tab removes this key when the sign-in ends; the first tab then reloads its list.
const PENDING_KEY = "skynet.mcp.pending";

// The callback tab writes the time here after each finish, so every other tab
// reloads, also for an older sign-in whose id is no longer the pending one.
// It holds no id and no handle.
const CHANGED_KEY = "skynet.mcp.changed";

// The Mac servers that move to the account: name -> the account connection and
// what it took. A sign-in can end while the list is closed, so the move outlives the page.
const MOVING_KEY = "skynet.mcp.moving";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// With fewer logos, the rows of the band would show the same ones again and again.
const MIN_BAND = 8;

/** A row of the list, by the data attribute that holds its id. */
interface PageRow {
  kind: "mcpConnection" | "datasetLink" | "localMcpServer";
  id: string;
}

/** The main action of a connector's page: go to its row, open a form in the list, or run. */
interface PageAction {
  label: string;
  busy?: boolean;
  disabled?: boolean;
  row?: PageRow;
  openForm?: () => void;
  run?: () => void;
}

interface Page {
  name: string;
  logo: React.ReactNode;
  detail: string;
  category?: string;
  /** Null while the lists that tell the state load. */
  kind: StatusKind | null;
  action?: PageAction;
}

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

type ToolModes = Record<string, McpToolApproval>;

type Moves = Record<string, { connection: string; url: string; modes: ToolModes }>;

function readMoves(): Moves {
  try {
    return JSON.parse(window.localStorage.getItem(MOVING_KEY) ?? "{}") as Moves;
  } catch {
    return {};
  }
}

/** Remember the move of a Mac server, or forget it with null. */
function writeMove(name: string, move: Moves[string] | null) {
  const { [name]: _, ...rest } = readMoves();
  try {
    window.localStorage.setItem(
      MOVING_KEY,
      JSON.stringify(move ? { ...rest, [name]: move } : rest),
    );
  } catch {}
}

/**
 * Tell whether the account can take a Mac server: it needs only its URL and a
 * sign-in, so no key leaves the Mac. A new account row cannot carry an off
 * state or a tool limit, so a server with one stays on the Mac.
 */
function fitsAccount(server: LocalMcpServer): boolean {
  return (
    server.enabled &&
    isValidMcpUrl(server.url ?? "") &&
    !shownUrl(server.url ?? "").hidden &&
    !server.secret_names?.length &&
    !server.bearer_token_env_var &&
    !Object.keys(server.headers ?? {}).length &&
    !server.headers_helper &&
    !server.scopes?.length &&
    !server.oauth_resource &&
    !server.oauth &&
    !server.enabled_tools &&
    !server.disabled_tools?.length
  );
}

/**
 * Return the Mac server's tool modes for the account, where ``*`` is the mode
 * of every other tool. It comes last: a tool with that name must not set it.
 */
const accountModes = (server: LocalMcpServer): ToolModes => ({
  ...server.tool_approvals,
  "*": DEFAULT_MODE,
});

/** Tell whether two sets of tool modes give each tool the same mode. */
const sameModes = (a: ToolModes = {}, b: ToolModes = {}) =>
  Object.keys({ ...a, ...b }).every((tool) => (a[tool] ?? a["*"]) === (b[tool] ?? b["*"]));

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
      <ConnectAction name={label} busy={busy} onClick={onReconnect} />
      {signIn && meta.fields.length > 0 && (
        <RowAction
          label={formatMsg("connectors.mcp.add_key", { name: meta.name })}
          onClick={onAddKey}
          disabled={busy}
        >
          <Key className="size-4 group-hover/btn:-rotate-45" />
        </RowAction>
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

type StatusKind =
  | "connected"
  | "needs_auth"
  | "failed"
  | "disabled"
  | "pending"
  | "sync"
  | "unknown";

const STATUS_DOT: Record<StatusKind, string> = {
  connected: "var(--status-success)",
  needs_auth: "var(--status-paused)",
  failed: "var(--status-failed)",
  disabled: "var(--status-cancelled)",
  pending: "var(--status-pending)",
  sync: "var(--status-paused)",
  unknown: "var(--status-pending)",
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
        className="size-2"
        style={{ backgroundColor: STATUS_DOT[kind] }}
      />
      {msg(kind === "unknown" ? "localUsage.valueUnknown" : `connectors.mcp.status.${kind}`)}
    </span>
  );
}

/** The host of a server's address, or undefined for a row without one. */
function hostOf(url: string | null | undefined): string | undefined {
  return url && URL.canParse(url) ? new URL(url).hostname : undefined;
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
  const source = mcpConnectionSource(connection);
  const Mark = mark;
  // An old Mac row only connects again on the hosted account, or goes away.
  const legacy = connection.legacy === true;
  const connected = !legacy && !retiredDataset(connection) && connection.status === "connected";
  const invalid = dataset !== null && link?.connected === true && link.status === "invalid";
  const usable = connected && !invalid;
  // The switch shows the saved choice, so the user can also turn off a server that is not connected.
  const on = connection.enabled && usable;
  const kind = invalid && connection.enabled ? "needs_auth" : statusKind(connection);
  const error = errorKey ?? connection.last_error;
  // The badge already asks for the sign-in, so the line does not repeat it.
  const repeatsBadge = kind === "needs_auth" && !!error && isSignInError(error);
  const errorText =
    error && !repeatsBadge
      ? (knownErrorCodeMessage(error, { name: connection.title }) ?? msg("connectors.toast.failed"))
      : null;

  const toggle = async (enabled: boolean) => {
    setToggling(true);
    try {
      onChange(await updateMcpConnection(connection.id, { enabled }, source));
      return true;
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
      return false;
    } finally {
      setToggling(false);
    }
  };

  const signOut = async () => {
    setToggling(true);
    try {
      onChange(await signOutMcpConnection(connection.id, source));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setToggling(false);
    }
  };

  const switchTo = async (next: boolean) => {
    if ((await toggle(next)) && next && !usable) onReconnect();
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
    <RemovableRow
      ref={rowRef}
      rowId={connection.id}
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
            <ServerLogo host={hostOf(connection.server_url)} />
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
          {dataset && !usable ? (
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
              <ConnectAction
                name={connection.title}
                first={connection.status === "pending"}
                busy={busy}
                onClick={onReconnect}
              />
            )
          )}
          {on && (
            <RowAction
              label={formatMsg("connectors.mcp.tools", { name: connection.title })}
              onClick={() => setToolsOpen((open) => !open)}
              aria-expanded={toolsOpen}
              className={cn(TOOLS_ACTION_CLASS, toolsOpen && "text-foreground")}
            >
              <Wrench className={cn("size-4", toolsOpen && "-rotate-45")} />
            </RowAction>
          )}
          {connected && connection.signed_in && (
            <RowAction
              label={formatMsg("connectors.local_mcp.sign_out", { name: connection.title })}
              onClick={() => void signOut()}
              disabled={toggling || busy}
            >
              <SignOut className="size-4 group-hover/btn:translate-x-0.5 rtl:-scale-x-100 rtl:group-hover/btn:-translate-x-0.5" />
            </RowAction>
          )}
          {!legacy && (
            <Switch
              checked={connection.enabled}
              disabled={toggling || busy || (!connection.enabled && !usable && !canReconnect)}
              onCheckedChange={(next) => void switchTo(next)}
              aria-label={formatMsg("connectors.mcp.enabled", { name: connection.title })}
              className="mx-1"
            />
          )}
          <RowAction
            label={formatMsg("connectors.mcp.disconnect", { name: connection.title })}
            onClick={() => setConfirmOpen(true)}
            className="hover:bg-destructive/10 hover:text-destructive"
          >
            <Trash className="size-4 group-hover/btn:-rotate-12" />
          </RowAction>
        </div>
      </div>
      {errorText && (
        <p role="alert" className="mt-1.5 text-xs text-destructive">
          {errorText}
        </p>
      )}
      {children}
      <ToolsReveal show={toolsOpen && on}>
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
    </RemovableRow>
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
    <RemovableRow
      ref={rowRef}
      rowId={meta.id}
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
          <RowAction
            label={formatMsg("connectors.mcp.disconnect", { name: meta.name })}
            onClick={() => setConfirmOpen(true)}
            className="hover:bg-destructive/10 hover:text-destructive"
          >
            <Trash className="size-4 group-hover/btn:-rotate-12" />
          </RowAction>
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
    </RemovableRow>
  );
}

/**
 * The form for a server that is not in the directory: its URL, a name that
 * follows the URL until the user edits it, and an access key for a server with
 * no sign-in. With ``server`` it only asks for a new key of that connection.
 * In the Mac app an address that the account cannot hold stays on this Mac.
 */
function CustomServerForm({
  busy,
  taken,
  server,
  mac,
  autoFocus = true,
  error,
  onSubmit,
  onCancel,
}: {
  busy: boolean;
  taken: ReadonlySet<string>;
  server?: { name: string; url: string };
  /** Mac app only: the names in use on this Mac, and whether the account can take a server. */
  mac?: { taken: readonly string[]; accountOpen: boolean };
  autoFocus?: boolean;
  /** The failure of the last try; the form stays open, so the user can correct it. */
  error: string | null;
  onSubmit: (name: string, url: string, key: string, onMac: boolean) => void;
  onCancel: () => void;
}) {
  const [editedName, setName] = React.useState<string | null>(null);
  const [url, setUrl] = React.useState("");
  const [key, setKey] = React.useState("");
  const [touched, setTouched] = React.useState(false);
  const trimmedUrl = server ? server.url : url.trim();
  const name = server ? server.name : (editedName ?? nameFromUrl(trimmedUrl, taken));
  const trimmedName = name.trim();
  const onAccount = isValidMcpUrl(trimmedUrl) && (!mac || mac.accountOpen);
  const onMac = !onAccount && mac !== undefined && isValidLocalUrl(trimmedUrl);
  const urlOk = onAccount || onMac;
  const nameError = !NAME_RE.test(trimmedName)
    ? msg("connectors.mcp.name_invalid")
    : onMac && mac.taken.includes(trimmedName)
      ? msg("connectors.local_mcp.name_taken")
      : null;
  const keyOk = !server || key.trim() !== "";

  const formRef = React.useRef<HTMLDivElement>(null);
  const submit = () => {
    setTouched(true);
    if (nameError || !urlOk || !keyOk) {
      refuseInvalidFields(formRef.current);
      return;
    }
    onSubmit(trimmedName, trimmedUrl, onMac ? "" : key.trim(), onMac);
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
    <div ref={formRef} className={cn("flex flex-col gap-2.5", server && "mt-2.5")}>
      {!server &&
        field(
          "mcp-custom-url",
          msg("connectors.mcp.field.url"),
          touched && !urlOk
            ? msg(mac ? "connectors.local_mcp.url_invalid" : "connectors.mcp.url_invalid")
            : null,
          {
            type: "url",
            autoFocus,
            placeholder: msg("connectors.mcp.field.url_placeholder"),
            value: url,
            onChange: (e) => setUrl(e.target.value),
          },
        )}
      {!server &&
        field("mcp-custom-name", msg("connectors.mcp.field.name"), touched ? nameError : null, {
          placeholder: msg("connectors.mcp.field.name_placeholder"),
          value: name,
          onChange: (e) => setName(e.target.value),
        })}
      {/* A server on this Mac signs in by itself and takes no key. */}
      {!onMac &&
        (!mac || mac.accountOpen) &&
        field(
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

type AddKind = "url" | "command";

/** Add a server by its URL, or by a command (Mac app only). */
function AddServerPanel({
  busy,
  taken,
  mac,
  error,
  onAddUrl,
  onAddCommand,
  onSwitch,
  onClose,
}: {
  busy: boolean;
  taken: ReadonlySet<string>;
  mac?: { taken: readonly string[]; accountOpen: boolean };
  error: string | null;
  onAddUrl: (name: string, url: string, key: string, onMac: boolean) => void;
  onAddCommand: (body: LocalMcpServerInput) => void;
  /** The user picked another way to add, so the last failure no longer applies. */
  onSwitch: () => void;
  onClose: () => void;
}) {
  const [kind, setKind] = React.useState<AddKind | null>(null);
  const shown = kind ?? "url";
  // Only the first form takes the focus: later it would leave the choice after one arrow key.
  const autoFocus = kind === null;
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-border/50 px-3 py-3">
      {mac && (
        <Segmented<AddKind>
          size="sm"
          value={shown}
          onChange={(next) => {
            setKind(next);
            onSwitch();
          }}
          options={[
            { value: "url", label: msg("connectors.local_mcp.type.http") },
            { value: "command", label: msg("connectors.local_mcp.type.stdio") },
          ]}
          label={msg("connectors.local_mcp.type")}
          className="w-full"
        />
      )}
      {shown === "url" || !mac ? (
        <CustomServerForm
          busy={busy}
          taken={taken}
          mac={mac}
          autoFocus={autoFocus}
          error={error}
          onSubmit={onAddUrl}
          onCancel={onClose}
        />
      ) : (
        <CommandServerForm
          busy={busy}
          taken={mac.taken}
          autoFocus={autoFocus}
          error={error}
          onSubmit={onAddCommand}
          onCancel={onClose}
        />
      )}
    </div>
  );
}

const ROWS_KEY = "connectors:rows";
const PRESETS_KEY = "connectors:presets";

/** The connections while they load: as many rows as the page last showed. */
export function ConnectionsSkeleton() {
  const rows = useSkeletonRows(ROWS_KEY, 56, 2);
  return (
    <div role="status" className="flex flex-col gap-2.5">
      <span className="sr-only">{msg("share.loading")}</span>
      {rows > 0 && <Bone className={cn("w-full", TOUCH_FIELD_SM)} />}
      <ul aria-hidden="true" className="flex flex-col gap-2.5 empty:hidden">
        {Array.from({ length: rows }, (_, row) => (
          <li
            key={row}
            className="flex items-start justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5"
          >
            <div className="flex min-w-0 flex-1 items-center gap-2.5">
              <Skeleton width={20} height={20} borderRadius={0} />
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <Skeleton width="35%" height={14} containerClassName="flex h-5 items-center" />
                <Skeleton width="55%" height={12} containerClassName="flex h-4 items-center" />
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <IconButtonBone />
              <Bone className="mx-1 h-5 w-9 rounded-full" />
              <IconButtonBone />
            </div>
          </li>
        ))}
      </ul>
      {rows === 0 && (
        <div aria-hidden="true" className="invisible">
          <EmptyState
            variant="list"
            icon={Plug}
            title={msg("connectors.mcp.empty")}
            description={msg("connectors.mcp.empty_description")}
          />
        </div>
      )}
      <Bone className="h-8 w-full any-pointer-coarse:h-[44px]" />
    </div>
  );
}

/** One group of directory cards as the page last showed it. */
interface DirectoryGroupHint {
  heading: boolean;
  cards: number;
}

/** The directory while it loads: the groups and cards that the page last showed, up to one screen. */
export function DirectorySkeleton() {
  const hint = useLayoutHint<DirectoryGroupHint[]>(PRESETS_KEY);
  // An older version of the app kept one number here.
  const groups = Array.isArray(hint) ? hint : [{ heading: true, cards: 6 }];
  let room = 2 * screenRows(60);
  const shown: Array<{ heading: boolean; count: number }> = [];
  for (const { heading, cards } of groups) {
    const count = hintedCount(cards, 0, room);
    room -= count;
    if (count > 0) shown.push({ heading, count });
  }
  if (shown.length === 0) return null;
  return (
    <div aria-hidden="true" className="flex flex-col gap-2.5">
      <PanelHeading className="mb-0">
        <Skeleton width={96} />
      </PanelHeading>
      <Bone className={cn("w-full", TOUCH_FIELD_SM)} />
      {shown.map(({ heading, count }, group) => (
        <div key={group} className="flex flex-col gap-1.5">
          {heading && (
            <div className="text-xs">
              <Skeleton width={80} />
            </div>
          )}
          <ul className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            {Array.from({ length: count }, (_, i) => (
              <li
                key={i}
                className="flex items-center gap-1 rounded-lg border border-border/50 pe-1.5"
              >
                <div className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2">
                  <Skeleton width={28} height={28} borderRadius={0} containerClassName="flex" />
                  <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <Skeleton width="45%" height={14} containerClassName="flex h-5 items-center" />
                    <Skeleton width="65%" height={12} containerClassName="flex h-4 items-center" />
                  </div>
                </div>
                <IconButtonBone />
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

const PLACES = ["all", "local", "remote"] as const;
type Place = (typeof PLACES)[number];

const PLACE_ICONS: Record<Place, Icon> = { all: FunnelSimple, local: Desktop, remote: Globe };

const PLACE_LABELS: Record<Place, () => string> = {
  all: () => msg("connectors.mcp.place.all"),
  local: () => msg("connectors.mcp.place.local"),
  remote: () => msg("connectors.mcp.place.remote"),
};

/** The filter by where a server runs. Its icon shows the choice, so a filtered list is never a surprise. */
function PlaceMenu({ place, onPlace }: { place: Place; onPlace: (place: Place) => void }) {
  const Current = PLACE_ICONS[place];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          data-place-menu
          className="text-muted-foreground hover:text-foreground"
          aria-label={`${msg("connectors.mcp.place")}: ${PLACE_LABELS[place]()}`}
        >
          <Current aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {PLACES.map((p) => {
          const PlaceIcon = PLACE_ICONS[p];
          return (
            <DropdownMenuItem
              key={p}
              data-place={p}
              role="menuitemradio"
              aria-checked={p === place}
              onSelect={() => onPlace(p)}
            >
              <PlaceIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              <span className="flex-1">{PLACE_LABELS[p]()}</span>
              <Check
                className={cn("size-4 shrink-0 text-primary", p !== place && "invisible")}
                aria-hidden
              />
            </DropdownMenuItem>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * Settings → Connectors: the MCP servers of the user, the same on the web and
 * on the Mac. The web app signs in in a new tab and comes back on
 * ``?settings=connectors&mcp=..``. The Mac app signs in in the system browser
 * and comes back through its own deep link: ``skynet://``, or
 * ``skynet-staging://`` in the staging app. Dataset connectors are
 * rows of the same list, built in by Skynet, with no server URL. In the Mac
 * app the servers that this Mac runs itself are rows of it too.
 */
export function McpConnectionsList({
  focusProvider = null,
}: {
  /** Deep-linked from an import of this provider: show its row or its connect step. */
  focusProvider?: string | null;
}) {
  const { connections, loading, error, request, hostedFailed, replace, refetch } =
    useMcpConnections();
  const links = useConnectors();
  const mac = useLocalMcpServers();
  const macPolicy = useManagedPolicy("mcpServers");
  const cliServers = useMcpFailures();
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
  // The add panel below the list is open.
  const [adding, setAdding] = React.useState(false);
  // The connection whose access key the user replaces.
  const [keyFor, setKeyFor] = React.useState<string | null>(null);
  const [formError, setFormError] = React.useState<string | null>(null);
  // The connection whose sign-in runs in a browser now.
  const [pending, setPending] = React.useState<string | null>(null);
  // The id (or preset name) of the start request in flight.
  const [starting, setStarting] = React.useState<string | null>(null);
  // Errors from a callback, per connection. The backend keeps no error for a decline.
  const [callbackErrors, setCallbackErrors] = React.useState<Record<string, string>>({});
  // Web: the connection whose sign-in finishes now, after the callback.
  const [finishing, setFinishing] = React.useState<string | null>(null);
  const [finishFailed, setFinishFailed] = React.useState(false);
  const finishWait = useWait({
    key: "mcp:finish",
    active: finishing !== null,
    failed: finishFailed,
    typicalMs: 3000,
  });
  const pendingRef = React.useRef<string | null>(null);
  React.useEffect(() => {
    pendingRef.current = pending;
  }, [pending]);
  // The dataset connector whose credentials form is open.
  const [formFor, setFormFor] = React.useState<ConnectorProvider | null>(null);
  // Web: a dataset sign-in runs in its own tab; the next focus reloads the lists.
  const [datasetPending, setDatasetPending] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [place, setPlace] = React.useState<Place>("all");
  const [spotlight, setSpotlight] = React.useState<ConnectorProvider | null>(null);
  const endSpotlight = React.useCallback(() => setSpotlight(null), []);
  const listRef = React.useRef<HTMLElement>(null);
  // The connector whose page is open. It stays while the dialog closes, so the content does too.
  const [pageId, setPageId] = React.useState<string | null>(null);
  const [pageOpen, setPageOpen] = React.useState(false);
  const pageOpener = React.useRef<HTMLElement | null>(null);
  // A step that needs a form or a row of this list waits for the dialog to give the focus back.
  const afterPage = React.useRef<(() => void) | null>(null);
  const [rowSpotlight, setRowSpotlight] = React.useState<HTMLElement | null>(null);
  const endRowSpotlight = React.useCallback(() => setRowSpotlight(null), []);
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
        setFinishing(connectionId);
        try {
          showResult({
            ok: true,
            connection: await finishMcpConnection(connectionId, callback.handle),
          });
        } catch (cause) {
          const error = cause instanceof ApiError ? (cause.code ?? null) : null;
          setFinishFailed(true);
          showResult({ ok: false, connection: connectionId, error, cause });
        }
        setFinishing(null);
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
  const openPanel = (open: boolean) => {
    setFormError(null);
    setKeyFor(null);
    setAdding(open);
  };
  const addOnMac = async (body: LocalMcpServerInput) => {
    setFormError(null);
    try {
      await mac.add(body);
      openPanel(false);
    } catch (err) {
      setFormError(userErrorMessage(err, msg("connectors.toast.failed")));
    }
  };
  const connectCustom = (name: string, url: string, key: string, onMac: boolean) => {
    if (onMac) {
      void addOnMac({ name, type: "http", url });
      return;
    }
    setFormError(null);
    if (key) {
      void connectWithKey(name, url, key);
      return;
    }
    void begin(
      name,
      async () => {
        const started = await addMcpConnection({ name, url, client }, "hosted");
        openPanel(false);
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
      openPanel(false);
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
  const canMove = (server: LocalMcpServer) =>
    remoteOpen && !names.has(server.name) && fitsAccount(server);
  const moveToAccount = (server: LocalMcpServer) =>
    void begin(server.name, async () => {
      const url = server.url ?? "";
      const modes = accountModes(server);
      // This screen's list can be old or missing, and an add with a known name changes that
      // connection. So the account tells what it has now, and refuses a name taken since then.
      const { connections: held } = await listMcpConnections("hosted");
      if (held.some((c) => c.name === server.name)) {
        refetch();
        const code = "mcp_connection.name_reserved";
        throw new ApiError(code, { status: 409, code, params: { name: server.name } });
      }
      const terms = { client, tool_approvals: modes, must_be_new: true };
      const started = await addMcpConnection(
        directory.some((preset) => preset.name === server.name && preset.url === url)
          ? { preset: server.name, ...terms }
          : { name: server.name, url, ...terms },
        "hosted",
      );
      // An account of an older version does not know `must_be_new`; this is then another connection.
      if (started.connection.server_url !== url) {
        refetch();
        throw new Error(msg("connectors.toast.failed"));
      }
      // An account that did not take the modes would run tools with fewer questions
      // than the Mac. Off is safe, and a removal could take a connection that was there before.
      if (!sameModes(started.connection.tool_approvals, modes)) {
        const off = await updateMcpConnection(started.connection.id, { enabled: false }, "hosted");
        replace(off.id, off);
        throw new Error(msg("connectors.toast.failed"));
      }
      writeMove(server.name, { connection: started.connection.id, url, modes });
      return started;
    });
  // The account row replaces the Mac row only after its sign-in ends, so a
  // cancelled sign-in loses no server.
  const { servers: macServers, loading: macLoading, error: macError } = mac;
  const { update: updateMac, reload: reloadMac } = mac;
  const endingRef = React.useRef(new Set<string>());
  React.useEffect(() => {
    const end = async (name: string, move: Moves[string]) => {
      // The Mac server goes for good, so both sides say again what they have now.
      const answers = await Promise.all([
        listMcpConnections("hosted"),
        listLocalMcpServers(),
      ]).catch(() => null);
      const works = answers?.[0].connections.some(
        (c) =>
          c.id === move.connection &&
          c.status === "connected" &&
          c.enabled &&
          c.server_url === move.url,
      );
      // The move waits: the next load of this list tries again.
      if (!answers || !works) return;
      // The move ends here in each case, so a failed removal shows one error and
      // the user can remove the row.
      writeMove(name, null);
      const server = answers[1].servers.find((s) => s.name === name);
      if (!server || server.url !== move.url || !fitsAccount(server)) return;
      // The user changed a tool mode on the Mac during the sign-in, and the account has the old one.
      if (!sameModes(move.modes, accountModes(server))) return;
      try {
        await deleteLocalMcpServer(name);
        updateMac(name, null);
        // The end of the sign-in also reads the list, and that read can be older than the removal.
        void reloadMac();
      } catch (err) {
        toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
      }
    };
    if (macLoading || macError) return;
    for (const [name, move] of Object.entries(readMoves())) {
      if (!macServers.some((s) => s.name === name)) {
        writeMove(name, null);
        continue;
      }
      const connected = connections.some(
        (c) => c.id === move.connection && c.status === "connected",
      );
      const ending = endingRef.current;
      if (!connected || ending.has(name)) continue;
      ending.add(name);
      void end(name, move).finally(() => ending.delete(name));
    }
  }, [connections, macServers, macLoading, macError, updateMac, reloadMac]);
  const reconnect = (connection: McpConnection) => {
    if (connection.uses_key && !connection.legacy) {
      openPanel(false);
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

  const canReconnect = (connection: McpConnection) =>
    retiredDataset(connection)
      ? remoteOpen && directory.some((preset) => preset.name === connection.name)
      : !connection.legacy || (remoteOpen && directoryLoaded);

  // A retired dataset row keeps its name, but its preset stays in the directory to connect it again.
  const names = new Set(connections.filter((c) => !retiredDataset(c)).map((c) => c.name));
  // On the Mac a retired local row stays after its preset connects on the
  // hosted account (SKY-1321): hide it once a live row has its name.
  const live = connections.filter((c) => !retiredDataset(c) || !names.has(c.name));
  // The account and a CLI of this Mac can hold the same server. It is one row: the one that
  // works, or the account's when neither or both do.
  const macByUrl = new Map(
    mac.servers.flatMap((s) => (s.url ? [[serverKey(s.url), s] as const] : [])),
  );
  const shown = live.filter((c) => {
    const twin = c.server_url ? macByUrl.get(serverKey(c.server_url)) : undefined;
    // With the same name, chats and runs use the account's.
    return c.status === "connected" || twin?.status !== "connected" || twin.name === c.name;
  });
  const shownUrls = new Set(shown.flatMap((c) => (c.server_url ? [serverKey(c.server_url)] : [])));
  // A move that waits for its sign-in shows both, so a cancelled one leaves the Mac server in reach.
  const moving = readMoves();
  const macRows = mac.servers.filter(
    (s) => !s.url || s.name in moving || !shownUrls.has(serverKey(s.url)),
  );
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
  const rowCount = shown.length + linkedOnly.length + macRows.length;
  // The first load waits for both reads, so no row pushes another one down.
  const [settled, setSettled] = React.useState(false);
  if (!settled && !loading && !mac.loading) setSettled(true);
  const waiting = settled ? loading && rowCount === 0 : connections.length === 0 || mac.loading;
  const searchShown = !waiting && rowCount > 0;
  const addShown = !adding && !waiting && ((local && !macPolicy) || listShown);
  const loadFailed = error && connections.length === 0;
  const macNames = mac.servers.map((server) => server.name);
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
            // A dataset import needs the account's connection, so its preset stays.
            (datasetIds.has(preset.name)
              ? !hasEntry(preset.name as ConnectorProvider)
              : !macByUrl.has(serverKey(preset.url))),
        )
      : [];
  const keyProviders =
    listShown && linksShown
      ? KEY_ONLY_PROVIDERS.filter((id) => !hasEntry(id)).map(providerMeta)
      : [];
  const listsReady = listShown && linksShown && !linksFailed;
  useRememberedCount(ROWS_KEY, listsReady && !mac.loading ? rowCount : null);
  React.useEffect(() => {
    if (!listsReady || (remoteOpen && !directoryLoaded)) return;
    const groups = groupByCategory([
      ...keyProviders.map(() => ({ category: KEY_PROVIDER_CATEGORY })),
      ...available,
    ]);
    rememberLayout(
      PRESETS_KEY,
      groups.map(
        ({ title, entries }): DirectoryGroupHint => ({
          heading: title !== "",
          cards: entries.length,
        }),
      ),
    );
  });
  const bandLoading = remoteOpen && !directoryLoaded && !directoryError;
  // The directory comes once and whole, after the rows above it. A later read keeps it.
  const [directoryShown, setDirectoryShown] = React.useState(false);
  if (!directoryShown && !waiting && linksShown && !bandLoading) setDirectoryShown(true);
  // Only a first load with no second read and no error says how long the next one takes.
  const listWait = useWait({
    key: "connectors:list",
    active: waiting,
    failed: loadFailed || hostedFailed || mac.error || request > 0,
    typicalMs: 2000,
  });
  const directoryWait = useWait({
    key: "connectors:directory",
    active: !directoryShown,
    failed:
      loadFailed ||
      hostedFailed ||
      mac.error ||
      directoryError ||
      linksFailed ||
      request > 0 ||
      links.request > 0,
    typicalMs: 2000,
  });
  const bandMarks = new Set(MONO_MARKS);
  // Two servers of one brand have the same logo, so only the first one is in the band.
  const inBand = (Mark: ProviderMeta["Mark"]) => !bandMarks.has(Mark) && !!bandMarks.add(Mark);
  const band =
    bandLoading || !remoteOpen
      ? []
      : [
          ...DATASET_PROVIDERS.map(providerMeta).flatMap(({ id, name, Mark }) =>
            inBand(Mark) ? [{ id: id as string, name, logo: <Mark size={18} /> }] : [],
          ),
          ...directory.flatMap((preset) => {
            const Mark = PRESET_MARKS[preset.name];
            // Only the Mac app finds a logo by host.
            if (datasetIds.has(preset.name) || (Mark ? !inBand(Mark) : !local)) return [];
            const logo = Mark ? <Mark size={18} /> : <ServerLogo host={presetHost(preset)} />;
            return [{ id: preset.name, name: preset.title, logo }];
          }),
        ];
  const needle = query.trim().toLowerCase();
  const matches = (...texts: Array<string | null | undefined>) =>
    texts.some((text) => text?.toLowerCase().includes(needle));
  const isLocalServer = (s: LocalMcpServer) => !s.url;
  const localCount = macRows.filter(isLocalServer).length;
  // The filter only helps when the list has both kinds; without it, it hides nothing.
  const placeShown = localCount > 0 && localCount < rowCount;
  const inPlace = (isLocal: boolean) =>
    !placeShown || place === "all" || (place === "local") === isLocal;
  const foundConnections = shown.filter((c) => {
    if (!inPlace(false)) return false;
    const provider = datasetProvider(c);
    return matches(c.name, c.title, c.server_url, provider && providerMeta(provider).name);
  });
  const foundLinks = linkedOnly.filter((meta) => inPlace(false) && matches(meta.name));
  const foundMac = macRows.filter(
    (s) => inPlace(isLocalServer(s)) && matches(s.name, s.url, s.source),
  );
  const foundCount = foundConnections.length + foundLinks.length + foundMac.length;
  // A row that only the search or the filter hides goes at once.
  const rowIds = new Set<string | undefined>([
    ...shown.map((c) => c.id),
    ...linkedOnly.map((meta) => meta.id),
    ...macRows.map((s) => `mac:${s.name}`),
  ]);
  const formMeta = formFor ? providerMeta(formFor) : null;
  const formOnRow = formFor !== null && hasEntry(formFor);
  const closeForm = () => setFormFor(null);

  const openPage = (id: string, from: HTMLElement) => {
    pageOpener.current = from;
    afterPage.current = null;
    setPageId(id);
    setPageOpen(true);
  };
  const leavePage = (next: () => void) => {
    afterPage.current = next;
    setPageOpen(false);
  };
  const leaveForForm = (openForm: () => void) =>
    leavePage(() => {
      // The search can hide the row that shows the form.
      setQuery("");
      openForm();
    });
  const goToRow = ({ kind, id }: PageRow) => {
    // The search can hide the row.
    flushSync(() => setQuery(""));
    const row = [...(listRef.current?.querySelectorAll<HTMLElement>("li") ?? [])].find(
      (item) => item.dataset[kind] === id,
    );
    if (!row) return;
    row.scrollIntoView({ block: "center" });
    row.tabIndex = -1;
    row.focus({ preventScroll: true });
    setRowSpotlight(row);
  };
  const pageOf = (id: string): Page => {
    const preset = directory.find(({ name }) => name === id);
    const provider = DATASET_PROVIDERS.find((p) => p === id);
    const meta = provider ? providerMeta(provider) : null;
    const url = preset && serverKey(preset.url);
    const own = shown.filter(
      (c) => c.name === id || (!!c.server_url && serverKey(c.server_url) === url),
    );
    const connection = own.find((c) => statusKind(c) === "connected") ?? own[0];
    const linked = !connection && linkedOnly.some((entry) => entry.id === id);
    const free = !!preset && available.includes(preset);
    // A free preset connects the account, also when the Mac has a server of the same service.
    const server =
      connection || linked || free
        ? undefined
        : macRows.find((s) => !!s.url && serverKey(s.url) === url);
    const Mark = meta?.Mark ?? PRESET_MARKS[id];
    const about = {
      name: meta?.name ?? preset?.title ?? id,
      logo: Mark ? (
        <Mark size={32} />
      ) : (
        <ServerLogo host={preset && presetHost(preset)} className="size-8" />
      ),
      detail: connection?.server_url
        ? serverHost(connection.server_url)
        : (!connection && !linked && preset && presetHost(preset)) ||
          msg("connectors.mcp.built_in"),
      category: categoryName(
        preset?.category ??
          (KEY_ONLY_PROVIDERS.some((p) => p === id) ? KEY_PROVIDER_CATEGORY : undefined),
      ),
    };
    const showRow = (kind: PageRow["kind"], id: string): PageAction => ({
      label: msg("connectors.mcp.show_row"),
      row: { kind, id },
    });
    const addKey = msg("settings.keys.add");
    const connect = (key: string, first: boolean) => ({
      label: msg(first ? "connectors.mcp.connect_button" : "connector_import.reconnect"),
      busy: starting === key,
      disabled: starting !== null,
    });

    if (connection || linked) {
      const dataset = connection ? datasetProvider(connection) : (provider ?? null);
      const link = dataset && links.byProvider(dataset);
      const rejected = link?.connected === true && link.status === "invalid";
      const saved = connection ? statusKind(connection) : "connected";
      const kind = rejected && saved !== "disabled" ? "needs_auth" : saved;
      if (kind === "connected" || kind === "disabled" || (connection && !canReconnect(connection)))
        return {
          ...about,
          kind,
          action: connection ? showRow("mcpConnection", connection.id) : showRow("datasetLink", id),
        };
      if (dataset) {
        const entry = providerMeta(dataset);
        const action = signInOf(entry)
          ? { ...connect(dataset, false), run: () => connectDataset(entry) }
          : { label: addKey, openForm: () => connectDataset(entry) };
        return { ...about, kind, action };
      }
      const again = () => connection && reconnect(connection);
      const action =
        connection?.uses_key && !connection.legacy
          ? { label: addKey, openForm: again }
          : { ...connect(connection?.id ?? id, kind === "pending"), run: again };
      return { ...about, kind, action };
    }
    if (server) {
      const kind: StatusKind = !server.enabled
        ? "disabled"
        : server.status === "connected" ||
            server.status === "needs_auth" ||
            server.status === "failed"
          ? server.status
          : "pending";
      const action =
        kind === "connected" || kind === "disabled"
          ? showRow("localMcpServer", server.name)
          : {
              ...connect(server.name, kind === "pending"),
              run: () => void mac.connect(server.name),
              busy: mac.busy.has(server.name) || starting === server.name,
            };
      return { ...about, kind, action };
    }
    if (!settled || !linksShown || (!listShown && !loadFailed)) return { ...about, kind: null };
    // A list that did not load can hold this connector.
    const unknown = loadFailed || (!!provider && linksFailed) || (!!url && mac.error);
    const kind: StatusKind = unknown ? "unknown" : "pending";
    const keyMeta = keyProviders.find((entry) => entry.id === id);
    if (keyMeta)
      return {
        ...about,
        kind,
        action: { label: addKey, openForm: () => setFormFor(keyMeta.id) },
      };
    if (free)
      return { ...about, kind, action: { ...connect(id, true), run: () => connectPreset(preset) } };
    return { ...about, kind };
  };
  const page = pageId === null ? null : pageOf(pageId);
  const runPageAction = ({ row, openForm, run }: PageAction) => {
    if (row) leavePage(() => goToRow(row));
    else if (openForm) leaveForForm(openForm);
    else run?.();
  };

  // A deep link from an import shows the provider's row, or marks its connect step.
  const focusDone = React.useRef(false);
  const focusReady = focusProvider !== null && listShown && linksShown && directoryShown;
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
    // Runs once, when the lists and the directory are on the page.
  }, [focusReady]);
  // Keyboard users start on the marked button; Enter signs in, Tab moves on.
  React.useEffect(() => {
    if (spotlight) connectButton(spotlight)?.focus({ preventScroll: true });
  }, [spotlight, connectButton]);

  return (
    <section
      ref={listRef}
      aria-labelledby="mcp-connections-heading"
      className="relative flex flex-col gap-2.5"
    >
      {!waiting && <WaitProgress wait={finishWait} label={msg("auth.login.loading")} />}
      {spotlight && (
        <Spotlight
          target={() => connectButton(spotlight)?.closest("li") ?? null}
          onDone={endSpotlight}
        />
      )}
      {rowSpotlight && <Spotlight target={() => rowSpotlight} onDone={endRowSpotlight} />}
      {page && (
        <ConnectorPage
          open={pageOpen}
          logo={page.logo}
          name={page.name}
          detail={page.detail}
          status={page.kind && <StatusBadge kind={page.kind} />}
          wait={listWait ?? directoryWait}
          category={page.category}
          action={page.action && { ...page.action, run: () => runPageAction(page.action!) }}
          onClose={() => setPageOpen(false)}
          onClosed={() =>
            (afterPage.current ?? (() => pageOpener.current?.focus({ preventScroll: true })))()
          }
        />
      )}
      <h3 id="mcp-connections-heading" className="sr-only">
        {msg("connectors.mcp.heading")}
      </h3>
      {(bandLoading || band.length >= MIN_BAND) && (
        <LogoMarquee items={band} onOpen={({ id }, from) => openPage(id, from)} />
      )}
      {(searchShown || addShown) && (
        <div className="flex items-center justify-end gap-2">
          {searchShown && (
            <SearchInput
              size="sm"
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onClear={() => setQuery("")}
              placeholder={msg("connectors.mcp.search_own")}
              aria-label={msg("connectors.mcp.search_own")}
              className="min-w-0 flex-1"
            />
          )}
          {searchShown && placeShown && <PlaceMenu place={place} onPlace={setPlace} />}
          {addShown && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="text-muted-foreground hover:text-foreground"
              onClick={() => openPanel(true)}
              aria-label={msg("connectors.mcp.add")}
            >
              <Plus aria-hidden="true" />
            </Button>
          )}
        </div>
      )}

      {macPolicy && (
        <ManagedNote
          policy={macPolicy}
          text={formatMsg("managed_policy.mcp", { organization: macPolicy.organization })}
        />
      )}

      {linksFailed && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p role="alert" className="text-sm text-muted-foreground">
            {msg("connectors.error")}
          </p>
          <RetryIconButton label={msg("connectors.retry")} onClick={links.refetch} />
        </div>
      )}

      {!waiting && loadFailed && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p className="text-sm text-muted-foreground">{msg("connectors.mcp.error")}</p>
          <RetryIconButton label={msg("connectors.retry")} onClick={refetch} />
        </div>
      )}
      {!waiting && mac.error && mac.servers.length === 0 && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p className="text-sm text-muted-foreground">{msg("connectors.local_mcp.error")}</p>
          <RetryIconButton label={msg("connectors.retry")} onClick={() => void mac.reload()} />
        </div>
      )}
      {waiting ? (
        <div className="relative">
          <WaitProgress
            floating
            wait={finishing === null ? listWait : finishWait}
            label={msg(finishing === null ? "share.loading" : "auth.login.loading")}
          />
          <ConnectionsSkeleton />
        </div>
      ) : rowCount === 0 ? (
        !loadFailed &&
        !mac.error &&
        !adding && (
          <EmptyState
            variant="list"
            icon={Plug}
            title={msg("connectors.mcp.empty")}
            description={msg("connectors.mcp.empty_description")}
          />
        )
      ) : foundCount === 0 ? (
        <p role="status" className="py-4 text-center text-sm text-muted-foreground">
          {msg("connectors.mcp.no_match")}
        </p>
      ) : (
        <RowList gone={(id) => !rowIds.has(id)} className="flex flex-col gap-2.5">
          {foundConnections.map((connection) => {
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
                busy={
                  finishing === connection.id ||
                  starting === connection.id ||
                  (provider !== null && starting === provider)
                }
                canReconnect={canReconnect(connection)}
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
                    onCancel={() => openPanel(false)}
                  />
                )}
              </McpConnectionRow>
            );
          })}
          {foundLinks.map((meta) => (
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
          {foundMac.map((server) => {
            const failure = cliFailure(server, cliServers.failures);
            return (
              <LocalServerRow
                key={`mac:${server.name}`}
                server={server}
                busy={mac.busy.has(server.name) || starting === server.name}
                failure={failure}
                locked={macPolicy !== null}
                cliSigningIn={!!failure && cliServers.signingIn === failure}
                onConnect={() => void mac.connect(server.name)}
                onCliSignIn={cliServers.signIn}
                onMove={canMove(server) ? () => moveToAccount(server) : undefined}
                onChange={(next) => mac.update(server.name, next)}
                onRemoved={() => mac.update(server.name, null)}
              />
            );
          })}
        </RowList>
      )}
      {cliServers.failures && foundCount > 0 && (
        <p className="text-xs text-muted-foreground">{msg("local_engine.mcp.no_tools")}</p>
      )}
      {local && <CodexApprovals />}

      {adding && (
        <AddServerPanel
          busy={starting !== null || mac.submitting}
          taken={new Set([...names, ...macNames])}
          mac={local && !macPolicy ? { taken: macNames, accountOpen: remoteOpen } : undefined}
          error={formError}
          onAddUrl={connectCustom}
          onAddCommand={(body) => void addOnMac(body)}
          onSwitch={() => setFormError(null)}
          onClose={() => openPanel(false)}
        />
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

      {!directoryShown && (
        <div className="relative empty:hidden">
          {/* One line at a time: the list above shows its own first. */}
          {!waiting && finishing === null && (
            <WaitProgress floating wait={directoryWait} label={msg("share.loading")} />
          )}
          <DirectorySkeleton />
        </div>
      )}
      {directoryShown && (available.length > 0 || keyProviders.length > 0) && (
        <ConnectorDirectory
          presets={available}
          keyProviders={keyProviders}
          starting={starting}
          spotlight={spotlight}
          onOpen={openPage}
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
