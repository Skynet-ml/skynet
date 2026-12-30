"use client";

import { useId, useState } from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { EmptyState } from "@/shared/ui/empty-state";
import { ArrowCounterClockwise, Gear, Plug } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Segmented } from "@/shared/ui/segmented";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { differing, inherited, withSwitch } from "../lib/scope";
import type { McpOverrides, McpScope, McpServer } from "../types";

interface McpScopeProps {
  /** Null while the list loads, or when it failed. */
  servers: McpServer[] | null;
  chat: McpOverrides;
  /** The folder of the chat. Without one there is only the chat level. */
  folder?: { name: string; overrides: McpOverrides } | null;
  failed?: boolean;
  retrying?: boolean;
  onRetry: () => void;
  /** Saves the switches of one level. The next message uses them. */
  onChange: (scope: McpScope, overrides: McpOverrides) => void;
  onOpenSettings: () => void;
}

/** The button of the composer bar that turns MCP servers on or off for this chat or its folder. */
export function McpScopeButton(props: McpScopeProps) {
  const [open, setOpen] = useState(false);
  const { servers, chat, folder } = props;
  const count = differing(servers ?? [], chat, folder?.overrides).length;
  const label = count ? msg("mcp_scope.button_changed", { count }) : msg("mcp_scope.title");
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <TooltipButton side="top" tooltip={label}>
        <PopoverTrigger asChild>
          <button
            type="button"
            aria-label={label}
            className={cn(
              "press inline-flex h-7 min-w-7 shrink-0 cursor-pointer items-center justify-center gap-1 rounded-soft px-1.5 text-xs text-muted-foreground tabular-nums outline-none duration-150 hover:bg-accent/60 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring pointer-coarse:h-11 pointer-coarse:min-w-11",
              open && "bg-accent/60 text-foreground",
              count > 0 && "text-foreground",
            )}
          >
            <Plug className="size-3.5" aria-hidden="true" />
            {count > 0 && count}
          </button>
        </PopoverTrigger>
      </TooltipButton>
      <PopoverContent
        align="start"
        side="top"
        collisionPadding={8}
        className="w-[min(22rem,calc(100vw-1rem))] p-0"
      >
        <Panel {...props} />
      </PopoverContent>
    </Popover>
  );
}

function Panel({
  servers,
  chat,
  folder,
  failed,
  retrying,
  onRetry,
  onChange,
  onOpenSettings,
}: McpScopeProps) {
  const id = useId();
  const [picked, setPicked] = useState<McpScope>("chat");
  const scope = folder ? picked : "chat";
  const own = scope === "chat" ? chat : (folder?.overrides ?? {});
  const above = scope === "chat" ? folder?.overrides : undefined;
  const changed = differing(servers ?? [], own, above);

  const list = () => {
    if (failed)
      return (
        <div className="p-3 pt-0">
          <InlineErrorRow
            message={msg("mcp_scope.failed")}
            action={<RetryIconButton label={msg("mcp_scope.retry")} loading={retrying} onClick={onRetry} />}
          />
        </div>
      );
    if (!servers)
      return (
        <SkeletonStatus>
          <div className="px-3 pb-2">
            {["xxxxxxxxxx", "xxxxxxx", "xxxxxxxxxxxxx"].map((name) => (
              <div key={name} className="flex min-h-12 items-center justify-between gap-3">
                <span className="text-sm">
                  <TextBone>{name}</TextBone>
                </span>
                <Bone className="h-5 w-9 rounded-soft" />
              </div>
            ))}
          </div>
        </SkeletonStatus>
      );
    if (servers.length === 0)
      return (
        <EmptyState
          variant="compact"
          icon={Plug}
          title={msg("mcp_scope.empty")}
          description={msg("mcp_scope.empty_help")}
          action={{ label: msg("mcp_scope.open_settings"), onClick: onOpenSettings }}
        />
      );
    return (
      <>
        <ul className="max-h-[min(20rem,45dvh)] overflow-y-auto px-3">
          {servers.map((server, i) => {
            const usual = inherited(server, above);
            const on = own[server.name] ?? usual;
            const fromFolder = above?.[server.name] !== undefined && usual !== server.on;
            const source = `${fromFolder ? "folder" : "settings"}_${usual ? "on" : "off"}` as const;
            return (
              <li
                key={server.name}
                className="flex min-h-12 items-center justify-between gap-3 py-1.5"
              >
                <label htmlFor={`${id}-${i}`} className="min-w-0 flex-1 cursor-pointer">
                  <span
                    dir="ltr"
                    title={server.name}
                    className="block truncate text-start text-sm rtl:text-right"
                  >
                    {server.name}
                  </span>
                  <span
                    id={`${id}-${i}-about`}
                    className={cn(
                      "block text-xs",
                      on === usual ? "text-muted-foreground" : "font-medium text-foreground",
                    )}
                  >
                    {on === usual
                      ? msg(`mcp_scope.${source}`)
                      : msg("mcp_scope.differs", {
                          here: msg(`mcp_scope.only_${scope}_${on ? "on" : "off"}`),
                          usual: msg(`mcp_scope.${source}`),
                        })}
                  </span>
                </label>
                <Switch
                  id={`${id}-${i}`}
                  aria-describedby={`${id}-${i}-about`}
                  checked={on}
                  onCheckedChange={(next) => onChange(scope, withSwitch(own, server, next, above))}
                />
              </li>
            );
          })}
        </ul>
        <p className="border-t border-border/40 px-3 py-2 text-xs text-muted-foreground">
          {msg(scope === "chat" ? "mcp_scope.applies_chat" : "mcp_scope.applies_folder")}
        </p>
      </>
    );
  };

  return (
    <section aria-label={msg("mcp_scope.title")}>
      <div className="flex min-h-11 items-center gap-1 ps-3 pe-2">
        <h3 className="flex-1 text-sm! font-medium!">{msg("mcp_scope.title")}</h3>
        {changed.length > 0 && (
          <TooltipButton tooltip={msg(above ? "mcp_scope.reset_chat" : "mcp_scope.reset")}>
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label={msg(above ? "mcp_scope.reset_chat" : "mcp_scope.reset")}
              className="text-muted-foreground hover:text-foreground"
              onClick={() => onChange(scope, {})}
            >
              <ArrowCounterClockwise aria-hidden="true" />
            </Button>
          </TooltipButton>
        )}
        <TooltipButton tooltip={msg("mcp_scope.open_settings")}>
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={msg("mcp_scope.open_settings")}
            className="text-muted-foreground hover:text-foreground"
            onClick={onOpenSettings}
          >
            <Gear aria-hidden="true" />
          </Button>
        </TooltipButton>
      </div>
      {folder && servers && servers.length > 0 && !failed && (
        <div className="space-y-1 px-3 pb-2">
          <Segmented<McpScope>
            size="sm"
            value={scope}
            onChange={setPicked}
            label={msg("mcp_scope.level")}
            options={[
              { value: "chat", label: msg("mcp_scope.this_chat") },
              { value: "folder", label: msg("mcp_scope.this_folder") },
            ]}
          />
          {scope === "folder" && (
            <p
              dir="ltr"
              className="truncate pt-1 text-start text-xs text-muted-foreground rtl:text-right"
            >
              {folder.name}
            </p>
          )}
        </div>
      )}
      {list()}
    </section>
  );
}
