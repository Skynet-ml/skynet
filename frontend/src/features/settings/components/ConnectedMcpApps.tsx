"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { CHAT_MODE_LABEL, knownChatMode } from "@/shared/lib/chat-mode";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { LinkSimple } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RowList } from "@/shared/ui/list-motion";
import { LoadingArea } from "@/shared/ui/loading-area";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TextBone } from "@/shared/ui/skeleton";
import { listMcpClients, revokeMcpClient, type McpClientInfo } from "../lib/mcp-api";
import { AccessRow } from "./AccessRow";
import { CardRowsSkeleton } from "./CardRowsSkeleton";

/** What a connected app can do, in one phrase. */
function accessLabel(client: McpClientInfo): string {
  if (client.server === "optimization")
    return msg(
      client.scopes.includes("runs:write")
        ? "settings.mcp.apps.access.runs_write"
        : "settings.mcp.apps.access.read",
    );
  if (!client.scopes.includes("chats:control")) return msg("settings.mcp.apps.access.read");
  const mode = knownChatMode(client.permission_mode);
  return formatMsg("settings.mcp.apps.access.control", {
    mode: mode ? CHAT_MODE_LABEL[mode]() : String(client.permission_mode),
  });
}

/** The rows of the connected apps. It has no state, so a render test can check it with fixed apps. */
export function ConnectedMcpAppsList({
  clients,
  revoking,
  onRevoke,
}: {
  clients: McpClientInfo[];
  revoking: string | null;
  onRevoke: (client: McpClientInfo) => void;
}) {
  if (clients.length === 0)
    return <p className="ps-7 text-xs text-muted-foreground">{msg("settings.mcp.apps.empty")}</p>;
  // A date that wraps goes to the next line as a whole.
  const date = (iso: string) =>
    new Date(iso)
      .toLocaleDateString(getActiveIntlLocale(), { dateStyle: "medium" })
      .replace(/\s/g, "\u00a0");
  return (
    <RowList className="flex flex-col gap-2.5 ps-7">
      {clients.map((client) => (
        <AccessRow
          key={client.id}
          name={client.name}
          removeLabel={formatMsg("settings.mcp.apps.revoke_aria", { name: client.name })}
          spinnerName="mcp-client-revoke"
          removing={revoking === client.id}
          disabled={revoking !== null}
          onRemove={() => onRevoke(client)}
        >
          <p className="text-xs text-muted-foreground">
            {msg(
              client.server === "cli"
                ? "settings.mcp.server.cli"
                : "settings.mcp.server.optimization",
            )}
            {" · "}
            {accessLabel(client)}
          </p>
          <p className="text-xs text-muted-foreground">
            {client.last_used_at
              ? formatMsg("settings.mcp.apps.last_used", { date: date(client.last_used_at) })
              : msg("settings.api.never_used")}
            {client.expires_at &&
              ` · ${formatMsg("settings.mcp.apps.expires", { date: date(client.expires_at) })}`}
          </p>
        </AccessRow>
      ))}
    </RowList>
  );
}

const CLIENTS_KEY = "settings:mcp-clients";
const readClients = timedRead(CLIENTS_KEY, listMcpClients);

/** Start the connected apps read before the tab opens, so the list shows at once. */
export function prefetchMcpClients(): void {
  void prefetchResource(CLIENTS_KEY, readClients).catch(() => undefined);
}

/** Settings > API & MCP in the Mac app: the apps that signed in to either MCP server. */
export function ConnectedMcpApps() {
  const { data, failed, loading, reload, set } = useCachedResource(CLIENTS_KEY, readClients);
  const wait = useFirstLoadWait(CLIENTS_KEY, data === undefined && !failed, failed);
  const bones = useSkeletonRows(CLIENTS_KEY, 74, 1);
  useRememberedCount(CLIENTS_KEY, data ? data.length : null);
  const [confirm, setConfirm] = React.useState<McpClientInfo | null>(null);
  const [revoking, setRevoking] = React.useState<string | null>(null);

  async function revoke(client: McpClientInfo) {
    setRevoking(client.id);
    try {
      await revokeMcpClient(client.id);
      set((data ?? []).filter((entry) => entry.id !== client.id));
      setConfirm(null);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.mcp.apps.revoke_failed")));
    } finally {
      setRevoking(null);
    }
  }

  return (
    <>
      <SettingsRow
        inline
        icon={LinkSimple}
        label={msg("settings.mcp.apps.title")}
        description={msg("settings.mcp.apps.description")}
      >
        <span />
      </SettingsRow>
      {data ? (
        <ConnectedMcpAppsList clients={data} revoking={revoking} onRevoke={setConfirm} />
      ) : failed ? (
        <InlineErrorRow
          message={msg("settings.mcp.apps.load_failed")}
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      ) : (
        <LoadingArea wait={wait}>
          {bones > 0 ? (
            <CardRowsSkeleton rows={bones} />
          ) : (
            <SkeletonStatus className="ps-7 text-xs">
              <TextBone>{msg("settings.mcp.apps.empty")}</TextBone>
            </SkeletonStatus>
          )}
        </LoadingArea>
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={msg("settings.mcp.apps.confirm_title")}
        description={formatMsg("settings.mcp.apps.confirm_body", { name: confirm?.name ?? "" })}
        confirmLabel={msg("settings.mcp.apps.revoke")}
        cancelLabel={msg("settings.security.macs.cancel")}
        onConfirm={() => confirm && void revoke(confirm)}
        variant="danger"
        pending={revoking !== null}
      />
    </>
  );
}
