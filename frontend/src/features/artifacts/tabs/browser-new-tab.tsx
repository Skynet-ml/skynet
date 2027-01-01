"use client";

/*
 * The New tab page of the built-in browser: the last pages that the user opened, and the
 * servers that run on this computer now. A server of an agent or a shell ends with its owner,
 * so only the others get a stop button.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { useEngineOn } from "@/features/devices";
import { engineCall } from "@/features/local-engine";
import type { LocalServer } from "@/features/local-engine/types";
import { useWatch } from "@/features/thread-details";
import { removeRecentPage, useRecentPages } from "@/shared/lib/browser-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { Globe, HardDrives, Square, X, type Icon } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { PANE_ROW_CLASS } from "@/shared/ui/list-row";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { cn } from "@/shared/lib/utils";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { splitAddress } from "./browser-state";
import { EmptyState } from "./empty-state";

const serverKey = ({ pid, host, port }: LocalServer) => `${pid ?? ""}:${host}:${port}`;

/** One page to open, with one more action at the end of its row. */
function PageRow({
  icon: RowIcon,
  title,
  detail,
  onOpen,
  children,
}: {
  icon: Icon;
  title: string;
  detail: string;
  onOpen: () => void;
  children?: React.ReactNode;
}) {
  return (
    <li className={cn(PANE_ROW_CLASS, "flex items-center gap-1 p-0 hover:bg-accent/50")}>
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-2 px-3 py-2 text-start outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onClick={onOpen}
      >
        <RowIcon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <bdi className="truncate text-[13px]">{title}</bdi>
        <bdi dir="ltr" className="min-w-0 truncate text-xs text-muted-foreground">
          {detail}
        </bdi>
      </button>
      {children && <span className="pe-1.5">{children}</span>}
    </li>
  );
}

function RowAction({
  label,
  ...props
}: { label: string } & Omit<React.ComponentProps<typeof Button>, "variant" | "size">) {
  return (
    <TooltipButton tooltip={label}>
      <Button type="button" variant="ghost" size="icon-xs" aria-label={label} {...props} />
    </TooltipButton>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  const id = React.useId();
  return (
    <section aria-labelledby={id} className="flex flex-col gap-1.5">
      <h3 id={id} className="text-xs! font-medium! text-muted-foreground">
        {title}
      </h3>
      {children}
    </section>
  );
}

export function BrowserNewTab({ onOpen }: { onOpen: (url: string) => void }) {
  const engineOn = useEngineOn();
  const servers = useWatch<readonly LocalServer[]>("browser", "watchServers", engineOn ? [] : null);
  const saved = useRecentPages();
  const recent = isLocalMode() ? saved : [];
  const mayStop = usePairedMay("POST /local/engine/v1/browser/stopServer");
  const [stopping, setStopping] = React.useState<ReadonlySet<string>>(new Set());
  const list = [...(servers.value ?? [])].sort((a, b) => a.port - b.port);
  const loading = engineOn && !servers.value && !servers.failed;

  const stop = async (server: LocalServer) => {
    const key = serverKey(server);
    setStopping((now) => new Set(now).add(key));
    try {
      await engineCall("browser", "stopServer", server.pid, server.port);
    } catch {
      toast.error(msg("agent.browser.server_stop_failed"));
    } finally {
      setStopping((now) => {
        const next = new Set(now);
        next.delete(key);
        return next;
      });
    }
  };

  if (!recent.length && !list.length && !loading && !servers.failed) {
    return (
      <EmptyState
        icon={Globe}
        text={msg("artifacts.new_tab")}
        description={msg(engineOn ? "agent.browser.empty_servers" : "agent.browser.empty")}
      />
    );
  }
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto p-4">
      {recent.length > 0 && (
        <Section title={msg("agent.browser.recent")}>
          <ul className="flex flex-col gap-1.5">
            {recent.map((url) => {
              const parts = splitAddress(url);
              return (
                <PageRow
                  key={url}
                  icon={Globe}
                  title={parts?.host ?? url}
                  detail={parts?.rest ?? ""}
                  onOpen={() => onOpen(url)}
                >
                  <RowAction
                    label={formatMsg("agent.browser.recent_remove", { site: parts?.host ?? url })}
                    onClick={() => removeRecentPage(url)}
                  >
                    <X aria-hidden />
                  </RowAction>
                </PageRow>
              );
            })}
          </ul>
        </Section>
      )}
      {engineOn && (
        <Section title={msg("chat_details.servers")}>
          {servers.failed ? (
            <InlineErrorRow
              message={msg("agent.browser.servers_failed")}
              action={
                <Button size="xs" variant="outline" onClick={servers.retry}>
                  {msg("artifacts.retry")}
                </Button>
              }
            />
          ) : loading ? (
            <div role="status" className="flex h-9 items-center">
              <Spinner size="sm" name="browser-servers" idle={null} />
              <span className="sr-only">{msg("artifacts.loading")}</span>
            </div>
          ) : list.length === 0 ? (
            <p className="text-xs text-pretty text-muted-foreground">
              {msg("agent.browser.empty_servers")}
            </p>
          ) : (
            <ul className="flex flex-col gap-1.5">
              {list.map((server) => (
                <PageRow
                  key={serverKey(server)}
                  icon={HardDrives}
                  title={server.name ?? `${server.host}:${server.port}`}
                  detail={server.name ? `${server.host}:${server.port}` : ""}
                  onOpen={() => onOpen(server.url)}
                >
                  {server.pid !== null && mayStop && (
                    <RowAction
                      label={formatMsg("agent.browser.server_stop", {
                        server: server.name ?? `${server.host}:${server.port}`,
                      })}
                      disabled={stopping.has(serverKey(server))}
                      onClick={() => void stop(server)}
                    >
                      <Square weight="fill" aria-hidden />
                    </RowAction>
                  )}
                </PageRow>
              ))}
            </ul>
          )}
        </Section>
      )}
    </div>
  );
}
