"use client";

import * as React from "react";
import { formatMsg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Plug } from "@/shared/ui/icons";
import { ReconnectIcon } from "@/shared/ui/reconnect-icon";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { Button } from "@/shared/ui/primitives/button";

// On the button: its icon-button [&_svg] timing beats a class on the icon itself.
export const TOOLS_ACTION_CLASS = "[&_svg]:duration-300 [&_svg]:ease-[cubic-bezier(0.22,1,0.36,1)]";

/** One icon action of a server row: its label is the tooltip and the accessible name. */
export function RowAction({
  label,
  className,
  children,
  ...props
}: { label: string } & Omit<React.ComponentProps<typeof Button>, "aria-label" | "size">) {
  return (
    <TooltipButton tooltip={label} side="top">
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label={label}
        className={cn("text-muted-foreground hover:text-foreground", className)}
        {...props}
      >
        {children}
      </Button>
    </TooltipButton>
  );
}

/** Connect a server for the first time (a plug), or connect it again (turning arrows). */
export function ConnectAction({
  name,
  first = false,
  busy,
  onClick,
}: {
  name: string;
  /** True for a server that never connected. */
  first?: boolean;
  busy: boolean;
  onClick: () => void;
}) {
  return (
    <RowAction
      label={formatMsg(first ? "connectors.mcp.connect" : "connectors.mcp.reconnect", { name })}
      onClick={onClick}
      disabled={busy}
    >
      {busy ? (
        <Spinner name={first ? "mcp-connect" : "mcp-reconnect"} idle={first ? <Plug className="size-4" /> : <ReconnectIcon />} />
      ) : first ? (
        <Plug className="size-4 group-hover/btn:-rotate-45 group-active/btn:scale-75" />
      ) : (
        <ReconnectIcon />
      )}
    </RowAction>
  );
}
