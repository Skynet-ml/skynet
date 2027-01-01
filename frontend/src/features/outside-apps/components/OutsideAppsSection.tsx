"use client";

import * as React from "react";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { AccessSelect } from "@/features/computer-links";
import { useEngineOn } from "@/features/devices";
import type { LinkAccess, OutsideAppRequest, PhoneAccessState } from "@/features/local-engine/types";
import { useConnect } from "@/features/t3-connect";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { CopyButton } from "@/shared/ui/copy-button";
import { Plug, X } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useOutsideApps, type OutsideApps } from "../hooks/use-outside-apps";
import { setupCommands } from "../lib/setup";

type App = PhoneAccessState["apps"][number];

const appName = ({ label }: App) => label ?? msg("outside_apps.app");

/** The site that an app sends the browser to, so that the user can see who asks. */
function hostOf(address: string): string {
  try {
    return new URL(address).host || address;
  } catch {
    return address;
  }
}

function CopyLine({ label, text }: { label: string; text: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="text-xs text-muted-foreground">{label}</span>
      <div dir="ltr" className="flex min-w-0 items-start gap-2 border border-border/60 py-1 ps-3 pe-1">
        <pre className="min-w-0 flex-1 overflow-x-auto py-1 font-mono text-xs text-foreground">{text}</pre>
        <CopyButton
          text={text}
          ariaLabel={msg("outside_apps.copy", { name: label })}
          copiedAriaLabel={msg("outside_apps.copied")}
        />
      </div>
    </div>
  );
}

function RequestItem({ request, allow, deny }: { request: OutsideAppRequest } & Pick<OutsideApps, "allow" | "deny">) {
  const [access, setAccess] = React.useState<LinkAccess>("approval-required");
  const [sending, setSending] = React.useState(false);
  const send = async (answer: Promise<void>) => {
    setSending(true);
    await answer;
    setSending(false);
  };
  return (
    <div
      role="group"
      aria-label={msg("outside_apps.request", { name: request.name })}
      className="flex min-w-0 flex-col gap-3 border border-border/60 px-4 py-3"
    >
      <div className="flex min-w-0 flex-col gap-0.5">
        <p dir="auto" className="text-sm font-medium [overflow-wrap:anywhere]">
          {msg("outside_apps.request", { name: request.name })}
        </p>
        <p className="text-xs text-pretty text-muted-foreground [overflow-wrap:anywhere]">
          {msg("outside_apps.request_hint", { host: hostOf(request.returnsTo) })}
        </p>
      </div>
      <AccessSelect value={access} onChange={setAccess} label={msg("computer_links.access")} disabled={sending} />
      <div className="flex justify-end gap-2">
        <Button size="sm" variant="ghost" disabled={sending} onClick={() => void send(deny(request.id))}>
          {msg("outside_apps.deny")}
        </Button>
        <Button size="sm" disabled={sending} onClick={() => void send(allow(request.id, access))}>
          {msg("outside_apps.allow")}
        </Button>
      </div>
    </div>
  );
}

function AppItem({ app, onRevoke }: { app: App; onRevoke: () => void }) {
  const label = msg("settings.mcp.apps.revoke_aria", { name: appName(app) });
  return (
    <div className="flex items-center gap-3 py-2">
      <div className="flex min-w-0 flex-1 flex-col items-start">
        <p dir="auto" title={appName(app)} className="max-w-full truncate text-sm text-foreground">
          {appName(app)}
        </p>
        <p className="text-xs text-muted-foreground">
          {app.lastSeenAt
            ? msg("phone_access.last_seen", { time: formatRelativeTime(app.lastSeenAt) })
            : msg("outside_apps.allowed", { time: formatRelativeTime(app.pairedAt) })}
        </p>
      </div>
      <TooltipButton tooltip={label}>
        <Button size="icon-sm" variant="ghost" aria-label={label} onClick={onRevoke}>
          <X className="size-3.5" aria-hidden="true" />
        </Button>
      </TooltipButton>
    </div>
  );
}

function Details({ state, apps, allow, deny, revoke }: OutsideApps) {
  const [ask, setAsk] = React.useState<App | null>(null);
  // The dialog keeps its text while it closes.
  const [shown, setShown] = React.useState<App | null>(null);
  const [ending, setEnding] = React.useState(false);
  const end = async () => {
    if (!ask) return;
    setEnding(true);
    await revoke(ask.id);
    setEnding(false);
    setAsk(null);
  };
  return (
    <div className="flex min-w-0 flex-col gap-3 ps-7">
      {state?.portTaken && <InlineErrorRow message={msg("outside_apps.port_taken")} />}
      {state?.requests.map((request) => (
        <RequestItem key={request.id} request={request} allow={allow} deny={deny} />
      ))}
      {state?.url && (
        <>
          <CopyLine label={msg("outside_apps.address")} text={state.url} />
          {setupCommands(state.url).map(({ app, commands }) => (
            <CopyLine key={app} label={app} text={commands} />
          ))}
          <p className="text-xs text-pretty text-muted-foreground">{msg("outside_apps.after")}</p>
        </>
      )}
      {apps.length > 0 ? (
        <RowList>
          {apps.map((app) => (
            <RemovableRow key={app.id}>
              <AppItem
                app={app}
                onRevoke={() => {
                  setAsk(app);
                  setShown(app);
                }}
              />
            </RemovableRow>
          ))}
        </RowList>
      ) : (
        state?.enabled && <p className="text-xs text-muted-foreground">{msg("settings.mcp.apps.empty")}</p>
      )}
      {shown && (
        <ConfirmDialog
          open={ask !== null}
          onOpenChange={(next) => !next && !ending && setAsk(null)}
          title={msg("settings.mcp.apps.confirm_title")}
          description={msg("settings.mcp.apps.confirm_body", { name: appName(shown) })}
          confirmLabel={msg("settings.mcp.apps.revoke")}
          cancelLabel={msg("phone_access.cancel")}
          variant="danger"
          pending={ending}
          pendingName="outside-app"
          onConfirm={() => void end()}
        />
      )}
    </div>
  );
}

/** Agent apps in the cloud cannot reach this computer without the public address of T3 Connect. */
function CloudApps() {
  const { state } = useConnect();
  if (!state) return null;
  const toolsUrl = state.link?.toolsUrl;
  return (
    <div className="flex min-w-0 flex-col gap-1 ps-7">
      {toolsUrl ? (
        <CopyLine label={msg("t3_connect.outside_apps")} text={toolsUrl} />
      ) : (
        <span className="text-xs text-muted-foreground">{msg("t3_connect.outside_apps")}</span>
      )}
      <p className="text-xs text-pretty text-muted-foreground">
        {msg(
          toolsUrl
            ? "t3_connect.outside_apps.on"
            : state.configured
              ? "t3_connect.outside_apps.off"
              : "t3_connect.not_set_up",
        )}
      </p>
    </div>
  );
}

function Section() {
  const outside = useOutsideApps();
  const covered = useBroadcastOn();
  const { state } = outside;
  return (
    <section aria-label={msg("outside_apps.title")} className="flex min-w-0 flex-col gap-2">
      <PrefSwitch
        icon={Plug}
        label={msg("outside_apps.title")}
        description={msg("outside_apps.description")}
        checked={state && state.enabled}
        disabled={state === null || outside.changing}
        onChange={(enabled) => void outside.setEnabled(enabled)}
      />
      {outside.failed ? (
        <InlineErrorRow
          message={msg("settings.mcp.apps.load_failed")}
          action={<RetryIconButton label={msg("notifications.retry")} onClick={outside.retry} />}
        />
      ) : covered ? (
        <p className="ps-7 text-xs text-muted-foreground">{msg("broadcast_mode.hidden")}</p>
      ) : (
        <Details {...outside} />
      )}
      {!covered && <CloudApps />}
    </section>
  );
}

/** Lets other agent apps on this computer use the chats. Nothing while the engine is off. */
export function OutsideAppsSection() {
  return useEngineOn() ? <Section /> : null;
}
