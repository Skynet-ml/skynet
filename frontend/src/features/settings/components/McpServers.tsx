"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { OutsideAppsSection } from "@/features/outside-apps";
import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { hostedAppUrl } from "@/shared/lib/share-link";
import { serviceUrls } from "@/shared/lib/site-config";
import { userErrorMessage } from "@/shared/lib/user-error";
import { Cloud, Lightning, Plug, Terminal } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Skeleton } from "@/shared/ui/skeleton";
import { MCP_SETUP_FOCUS } from "../hooks/use-open-mcp-setup";
import { useSettingsModal } from "../hooks/use-settings-modal";
import { getCliMcp, setCliMcpEnabled, setCliMcpTunnel, type CliMcpStatus } from "../lib/mcp-api";
import type { McpServer } from "../lib/mcp-apps";
import { ConnectedMcpApps, prefetchMcpClients } from "./ConnectedMcpApps";
import { CopyLine } from "./CopyLine";
import { McpAppDialog } from "./McpAppDialog";
import { PrefSwitch } from "./PrefRows";

const CLI_MCP_KEY = "settings:cli-mcp";
const readCliMcp = timedRead(CLI_MCP_KEY, getCliMcp);
/** How often to read the public address again while it connects. */
const CONNECTING_POLL_MS = 2000;

/** Start the Mac app's MCP reads before the tab opens, so the tab shows them at once. */
export function prefetchMcpServers(): void {
  if (!isLocalMode()) return;
  void prefetchResource(CLI_MCP_KEY, readCliMcp).catch(() => undefined);
  prefetchMcpClients();
}

/** The optimization server of the hosted app. The Mac app knows it by the site that it links to. */
function hostedMcpUrl(): string {
  return serviceUrls(isLocalMode() ? (hostedAppUrl("/") ?? undefined) : undefined).mcp;
}

function AppButton({ onClick }: { onClick: () => void }) {
  return (
    <Button variant="outline" size="sm" onClick={onClick}>
      <Plug className="size-3.5" aria-hidden="true" />
      {msg("settings.mcp.use_in_app")}
    </Button>
  );
}

/** A settings row with the server's address under it. The line that divides the rows is after both. */
function ServerRow({ row, children }: { row: React.ReactNode; children?: React.ReactNode }) {
  return (
    <div className="border-b border-border/40 last:border-b-0">
      <div>{row}</div>
      {children && <div className="space-y-2 pb-3 ps-7">{children}</div>}
    </div>
  );
}

function OptimizationServer({ url, onUse }: { url: string | null; onUse: () => void }) {
  return (
    <ServerRow
      row={
        <SettingsRow
          icon={Lightning}
          label={msg("settings.mcp.optimization.title")}
          description={msg("settings.mcp.optimization.description")}
        >
          <AppButton onClick={onUse} />
        </SettingsRow>
      }
    >
      {url ? (
        <CopyLine text={url} />
      ) : (
        <SkeletonStatus>
          <Skeleton height={32} containerClassName="leading-none" />
        </SkeletonStatus>
      )}
    </ServerRow>
  );
}

/** Why the public address cannot turn on, or its state while it is on. */
function tunnelNote(status: CliMcpStatus): string | null {
  const { tunnel } = status;
  if (!tunnel) return null;
  if (!tunnel.available) return msg("settings.mcp.tunnel.unavailable");
  if (!status.enabled) return msg("settings.mcp.tunnel.needs_server");
  if (tunnel.state === "connecting") return msg("settings.mcp.tunnel.connecting");
  if (tunnel.state === "error") return msg("settings.mcp.tunnel.error");
  return null;
}

/** The CLI-control server: its switch and address, then the switch for its public address. */
export function CliServer({
  status,
  busy,
  onEnabled,
  onTunnel,
  onUse,
}: {
  status: CliMcpStatus;
  busy: boolean;
  onEnabled: (on: boolean) => void;
  onTunnel: (on: boolean) => void;
  onUse: () => void;
}) {
  const { tunnel } = status;
  const note = tunnelNote(status);
  return (
    <>
      <ServerRow
        row={
          <PrefSwitch
            icon={Terminal}
            label={msg("settings.mcp.cli.title")}
            description={msg("settings.mcp.cli.description")}
            checked={status.enabled}
            disabled={busy}
            onChange={onEnabled}
          />
        }
      >
        {status.enabled && (
          <>
            <CopyLine text={status.url} />
            <AppButton onClick={onUse} />
          </>
        )}
      </ServerRow>
      {tunnel && (
        <ServerRow
          row={
            <PrefSwitch
              icon={Cloud}
              label={msg("settings.mcp.tunnel.title")}
              description={
                <>
                  {msg("settings.mcp.tunnel.description")}
                  {note && (
                    <span role="status" className="mt-1 block text-foreground">
                      {note}
                    </span>
                  )}
                </>
              }
              checked={tunnel.enabled}
              // A public address that is on can always turn off.
              disabled={busy || (!tunnel.enabled && (!tunnel.available || !status.enabled))}
              onChange={onTunnel}
            />
          }
        >
          {status.public_url && <CopyLine text={status.public_url} />}
        </ServerRow>
      )}
    </>
  );
}

/** Whether the "Use in another app" dialog is open, and for which server; null follows the default. */
function useSetupDialog() {
  const { targetFocus, clearFocus } = useSettingsModal();
  const [open, setOpen] = React.useState(false);
  const [server, setServer] = React.useState<McpServer | null>(null);
  React.useEffect(() => {
    if (targetFocus !== MCP_SETUP_FOCUS) return;
    setServer(null);
    setOpen(true);
    clearFocus();
  }, [targetFocus, clearFocus]);
  const use = (next: McpServer) => {
    setServer(next);
    setOpen(true);
  };
  return { open, setOpen, server, setServer, use };
}

function WebMcpServers() {
  const dialog = useSetupDialog();
  const url = hostedMcpUrl();
  return (
    <>
      <OptimizationServer url={url} onUse={() => dialog.use("optimization")} />
      <McpAppDialog
        open={dialog.open}
        onOpenChange={dialog.setOpen}
        server="optimization"
        onServerChange={dialog.setServer}
        optimizationUrls={{ local: null, public: url }}
        cliUrls={null}
        cliEnabled={false}
      />
    </>
  );
}

function MacMcpServers() {
  const dialog = useSetupDialog();
  const { data, failed, loading: retrying, reload, set } = useCachedResource(CLI_MCP_KEY, readCliMcp);
  const loading = data === undefined && !failed;
  const wait = useFirstLoadWait(CLI_MCP_KEY, loading, failed);
  const [busy, setBusy] = React.useState(false);
  const connecting = data?.tunnel?.state === "connecting";

  React.useEffect(() => {
    if (!connecting) return;
    const timer = window.setInterval(reload, CONNECTING_POLL_MS);
    return () => window.clearInterval(timer);
  }, [connecting, reload]);

  async function change(send: Promise<CliMcpStatus>) {
    setBusy(true);
    try {
      set(await send);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.mcp.change_failed")));
    } finally {
      setBusy(false);
    }
  }

  const hosted = hostedMcpUrl();
  // An old backend has no local routes, so its section shows the hosted server.
  const optimizationUrl = loading ? null : (data?.optimization_url ?? hosted);
  const cliUrls = data ? { local: data.url, public: data.public_url } : null;

  return (
    <>
      <OptimizationServer url={optimizationUrl} onUse={() => dialog.use("optimization")} />
      {data ? (
        <CliServer
          status={data}
          busy={busy}
          onEnabled={(on) => void change(setCliMcpEnabled(on))}
          onTunnel={(on) => void change(setCliMcpTunnel(on))}
          onUse={() => dialog.use("cli")}
        />
      ) : failed ? (
        <InlineErrorRow
          message={msg("settings.mcp.load_failed")}
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={retrying} />
          }
        />
      ) : (
        loading && (
          <LoadingArea wait={wait}>
            <SkeletonStatus>
              <SettingsRow
                inline
                icon={Terminal}
                label={msg("settings.mcp.cli.title")}
                description={msg("settings.mcp.cli.description")}
              >
                <Skeleton width={32} height={18} />
              </SettingsRow>
            </SkeletonStatus>
          </LoadingArea>
        )
      )}
      {data && <ConnectedMcpApps />}
      <OutsideAppsSection />
      <McpAppDialog
        open={dialog.open}
        onOpenChange={dialog.setOpen}
        server={dialog.server ?? (data?.enabled ? "cli" : "optimization")}
        onServerChange={dialog.setServer}
        optimizationUrls={{ local: data?.optimization_url ?? null, public: hosted }}
        cliUrls={cliUrls}
        cliEnabled={data?.enabled ?? false}
      />
    </>
  );
}

/** Settings > API & MCP: the MCP servers that outside programs can use. */
export function McpServers() {
  return isLocalMode() ? <MacMcpServers /> : <WebMcpServers />;
}
