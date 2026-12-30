"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Desktop, Square } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";

import {
  chatComputer,
  computerBridge,
  EMPTY_COMPUTER,
  parseComputerState,
  type ComputerAccessKind,
  type ComputerApp,
  type ComputerRequest,
  type ComputerState,
} from "../lib/computer-state";

const TIER_LABEL = {
  read: "agent.computer.tier.read",
  click: "agent.computer.tier.click",
  full: "agent.computer.tier.full",
} as const;

/** The card text for an ask that names no apps: the whole screen, or the clipboard. */
const KIND_TEXT = {
  screen: { title: "agent.computer.screen_title", hint: "agent.computer.screen_hint" },
  clipboard: { title: "agent.computer.clipboard_title", hint: "agent.computer.clipboard_hint" },
} as const satisfies Record<Exclude<ComputerAccessKind, "apps">, { title: string; hint: string }>;

/**
 * The `app` that `useChatComputer` gives while the agent controls the whole screen.
 * The chat panel passes only `using.name` to the bar, so the bar knows full-screen control by it.
 */
export const FULL_SCREEN_APP = "\u2063full-screen";

/**
 * Follow the computer-use state of one chat.
 *
 * Args:
 *   chat: The chat's id.
 *
 * Returns:
 *   That chat's access cards, the app it uses now, and whether any chat has access; empty outside the Mac app.
 */
export function useChatComputer(chat: string | null | undefined): ComputerState {
  const [state, setState] = React.useState<ComputerState>(EMPTY_COMPUTER);
  React.useEffect(() => {
    const bridge = computerBridge();
    if (!bridge) return;
    let live = true;
    const off = bridge.onChanged((raw) => setState(parseComputerState(raw)));
    void bridge
      .state()
      .then((raw) => {
        if (live) setState(parseComputerState(raw));
      })
      .catch(() => {});
    return () => {
      live = false;
      off();
    };
  }, []);
  return React.useMemo(() => {
    const mine = chatComputer(state, chat ?? "");
    return mine.using?.screen ? { ...mine, using: { ...mine.using, name: FULL_SCREEN_APP } } : mine;
  }, [state, chat]);
}

/** The app's icon from the Mac, or a plain desktop glyph. */
function AppIcon({ app, className }: { app: ComputerApp; className?: string }) {
  if (app.icon) {
    return <img src={app.icon} alt="" className={cn("size-6 shrink-0 rounded-md", className)} />;
  }
  return (
    <span
      className={cn(
        "inline-flex size-6 shrink-0 items-center justify-center rounded-md bg-foreground/10",
        className,
      )}
    >
      <Desktop className="size-3.5 text-foreground/70" aria-hidden="true" />
    </span>
  );
}

/**
 * The agent's ask to use Mac apps, as Claude's computer-use card: the apps with
 * what the agent may do in each, the reason, and Deny or Allow for this chat.
 * A full-screen or clipboard ask shows its own title and warning, and no app list.
 */
export function ComputerAccessCard({
  request,
  className,
}: {
  request: ComputerRequest;
  className?: string;
}) {
  const [busy, setBusy] = React.useState<"allow" | "deny" | null>(null);
  const kindText = request.kind === "apps" ? null : KIND_TEXT[request.kind];
  const title = kindText
    ? msg(kindText.title)
    : request.apps.length === 1
      ? msg("agent.computer.title_one", { app: request.apps[0]?.name ?? "" })
      : msg("agent.computer.title_many", { count: request.apps.length });

  const answer = async (allow: boolean) => {
    const bridge = computerBridge();
    if (!bridge) return;
    setBusy(allow ? "allow" : "deny");
    try {
      await bridge.respond(request.id, allow);
    } catch {
      toast.error(msg("agent.computer.failed"));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div
      className={cn(
        "rounded-md border border-border/50 bg-white dark:bg-card overflow-hidden",
        className,
      )}
    >
      <div className="px-4 pt-3 pb-2.5">
        <div className="flex items-center gap-2.5">
          <span className="flex shrink-0 -space-x-2">
            {kindText ? (
              <AppIcon app={{ name: "", bundleId: "", tier: "full" }} className="size-7" />
            ) : (
              request.apps
                .slice(0, 3)
                .map((app) => (
                  <AppIcon
                    key={app.bundleId || app.name}
                    app={app}
                    className="size-7 ring-2 ring-white dark:ring-card"
                  />
                ))
            )}
          </span>
          <div
            dir="auto"
            className="min-w-0 flex-1 text-[0.875rem] font-semibold leading-tight text-foreground"
          >
            {title}
          </div>
        </div>
        {request.reason && (
          <p dir="auto" className="mt-2 text-[0.75rem] leading-snug text-muted-foreground">
            {request.reason}
          </p>
        )}
        {!kindText && (
          <ul className="mt-2.5 divide-y divide-border/40 rounded-md border border-border/40">
            {request.apps.map((app) => (
              <li key={app.bundleId || app.name} className="flex items-center gap-2.5 px-3 py-2">
                <AppIcon app={app} />
                <span
                  dir="auto"
                  className="min-w-0 flex-1 truncate text-[0.8125rem] text-foreground"
                >
                  {app.name}
                </span>
                <span className="shrink-0 bg-muted px-2 py-0.5 text-[0.6875rem] text-muted-foreground">
                  {msg(TIER_LABEL[app.tier])}
                </span>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-2 text-[0.6875rem] text-muted-foreground">
          {msg(kindText ? kindText.hint : "agent.computer.hint")}
        </p>
      </div>
      <div className="flex items-center gap-2 px-4 py-2.5 border-t border-border/40 *:flex-1">
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy !== null}
          onClick={() => void answer(false)}
        >
          <BusyLabel busy={busy === "deny"} name="computer-access-deny">
            {msg("agent.computer.deny")}
          </BusyLabel>
        </Button>
        <Button type="button" size="sm" disabled={busy !== null} onClick={() => void answer(true)}>
          <BusyLabel busy={busy === "allow"} name="computer-access-allow">
            {msg("agent.computer.allow")}
          </BusyLabel>
        </Button>
      </div>
    </div>
  );
}

/** The open access cards of one chat. */
export function ComputerAccessCards({
  requests,
  className,
}: {
  requests: ComputerRequest[];
  className?: string;
}) {
  if (!requests.length) return null;
  return (
    <div className={cn("flex flex-col gap-2", className)}>
      {requests.map((request) => (
        <ComputerAccessCard key={request.id} request={request} />
      ))}
    </div>
  );
}

/**
 * The bar that shows while the agent controls an app or the whole screen, with Stop,
 * as Claude's "using" bar. `app` is `FULL_SCREEN_APP` for the whole screen. It stays
 * while any chat has `access`, so the user can always take the access back.
 */
export function ComputerUseBar({
  app,
  access,
  className,
}: {
  app: string | null | undefined;
  access: boolean;
  className?: string;
}) {
  const [stopping, setStopping] = React.useState(false);
  if (!app && !access) return null;

  const stop = async () => {
    const bridge = computerBridge();
    if (!bridge) return;
    setStopping(true);
    try {
      await bridge.stop();
    } catch {
      toast.error(msg("agent.computer.failed"));
    } finally {
      setStopping(false);
    }
  };

  return (
    <div className={className}>
      <div
        role="status"
        className="flex items-center gap-2 rounded-md border border-primary/30 bg-primary/5 px-3 py-1.5 text-[0.75rem] text-foreground"
      >
        <span
          className={cn("size-2 shrink-0 bg-primary", app && "animate-pulse")}
          aria-hidden="true"
        />
        <span dir="auto" className="min-w-0 flex-1 truncate">
          {!app
            ? msg("agent.computer.has_access")
            : app === FULL_SCREEN_APP
              ? msg("agent.computer.using_screen")
              : msg("agent.computer.using", { app })}
        </span>
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          className="text-muted-foreground hover:text-foreground size-6"
          disabled={stopping}
          aria-label={msg("agent.computer.stop")}
          onClick={() => void stop()}
        >
          {stopping ? <Spinner name="computer-use-stop" idle={<Square className="size-3" weight="fill" aria-hidden="true" />} /> : <Square className="size-3" weight="fill" aria-hidden="true" />}
        </Button>
      </div>
    </div>
  );
}
