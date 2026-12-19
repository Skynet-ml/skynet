"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { motion, useReducedMotion } from "motion/react";
import { LoadingState } from "@/shared/ui/loading-state";
import { finishOAuth } from "@/shared/lib/api";
import { parseOAuthFinish } from "@/shared/lib/oauth-finish";
import { forgetOAuthReturn, takeOAuthReturn } from "@/shared/lib/oauth-return";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { Desktop, Plug } from "@/shared/ui/icons";
import {
  UNDERLINE_TABS_LIST_CLASS,
  UNDERLINE_TABS_TRIGGER_CLASS,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/shared/ui/primitives/tabs";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { useSettingsModal } from "@/features/settings";
import { CONNECTORS_CHANGED_EVENT } from "../hooks/use-connectors";
import { LocalMcpServers } from "./LocalMcpServers";
import { McpConnectionsList, announceWebFinish } from "./McpConnectionsList";
import { LocalGitAccess } from "./LocalGitAccess";

const TOAST_OPTIONS = { position: "top-center" } as const;

// Other views that list links (the run wizard's host picker) reload on this event.
const notifyConnectorsChanged = () => window.dispatchEvent(new Event(CONNECTORS_CHANGED_EVENT));

/**
 * Consume a ``?connector_error=<code>`` left by an OAuth callback redirect:
 * toast the translated message once and strip the param so a reload stays quiet.
 */
function useConnectorErrorParam() {
  React.useEffect(() => {
    const url = new URL(window.location.href);
    const code = url.searchParams.get("connector_error");
    if (!code) return;
    toast.error(knownErrorCodeMessage(code) ?? msg("connectors.toast.failed"), TOAST_OPTIONS);
    url.searchParams.delete("connector_error");
    window.history.replaceState(
      window.history.state,
      "",
      `${url.pathname}${url.search}${url.hash}`,
    );
  }, []);
}

/**
 * Finish a connector sign-in from the
 * ``#oauth_flow=..&oauth_state=..&oauth_code=..`` fragment of the callback
 * redirect. The backend checks that this signed-in user started the sign-in.
 * The fragment is cleared first, so the code is sent once. After the link the
 * page returns to where the flow started, or every list reads the links again.
 * Returns true while a connector finish runs, so the tab shows a spinner
 * instead of a stale "not connected" list.
 */
function useOAuthFinishFragment() {
  const [finishing, setFinishing] = React.useState(false);
  React.useEffect(() => {
    const finish = parseOAuthFinish(window.location.hash);
    if (!finish?.flow.startsWith("connector:")) return;
    const url = new URL(window.location.href);
    window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}`);
    setFinishing(true);
    finishOAuth(finish.path, finish)
      .then(() => {
        // The tab that started the sign-in reloads its lists.
        announceWebFinish();
        const back = takeOAuthReturn();
        // Keep the spinner while the page goes back, so the list never shows.
        if (back) {
          window.location.replace(back);
          return;
        }
        // The list mounts after the spinner, so it loads the links as they are now.
        notifyConnectorsChanged();
        setFinishing(false);
      })
      .catch((err) => {
        forgetOAuthReturn();
        setFinishing(false);
        toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
      });
    // Runs once on mount: the fragment is read and cleared in the same pass.
  }, []);
  return finishing;
}

/**
 * Settings → Connectors: one list of the user's connectors. MCP servers and
 * the dataset connectors that Skynet builds in are rows of the same list.
 */
export function ConnectorsTab() {
  const { targetFocus, clearFocus } = useSettingsModal();
  // Held locally so the highlight outlives the context value, which is cleared
  // right away so a later manual open of Settings doesn't re-focus it.
  const [focusProvider] = React.useState(targetFocus);
  React.useEffect(() => {
    if (targetFocus) clearFocus();
  }, [targetFocus, clearFocus]);
  useConnectorErrorParam();
  const finishing = useOAuthFinishFragment();

  if (!isLocalMode()) {
    return (
      <div data-setup="connectors" className="space-y-4">
        {finishing ? <LoadingState /> : <McpConnectionsList focusProvider={focusProvider} />}
        <LocalGitAccess />
      </div>
    );
  }

  return (
    <div data-setup="connectors" className="space-y-4">
      <ServerTabs
        remoteFirst={Boolean(focusProvider) || finishing}
        remote={
          finishing ? (
            <LoadingState />
          ) : (
            <McpConnectionsList focusProvider={focusProvider} showHeading={false} />
          )
        }
      />
      <LocalGitAccess />
    </div>
  );
}

type ServerTab = "local" | "remote";

/**
 * Local and remote MCP servers as two tabs. The underline slides like the
 * dashboard's Optimizations and Usage tabs.
 */
function ServerTabs({ remote, remoteFirst }: { remote: React.ReactNode; remoteFirst: boolean }) {
  const [tab, setTab] = React.useState<ServerTab>(remoteFirst ? "remote" : "local");
  // A deep link or a finished sign-in is about a remote server, so show that tab.
  React.useEffect(() => {
    if (remoteFirst) setTab("remote");
  }, [remoteFirst]);
  const reduceMotion = useReducedMotion();
  const pillTransition = reduceMotion
    ? { duration: 0 }
    : { type: "tween" as const, duration: 0.2, ease: [0.2, 0.8, 0.2, 1] as const };

  const trigger = (value: ServerTab, Icon: typeof Plug, label: string) => (
    <TabsTrigger
      value={value}
      className={cn(
        UNDERLINE_TABS_TRIGGER_CLASS,
        "group-data-[orientation=vertical]/tabs:justify-center",
      )}
    >
      {tab === value && (
        <motion.span
          layoutId="connectorsTabPill"
          transition={pillTransition}
          className="absolute inset-x-0 -bottom-px z-0 h-0.5 bg-primary"
          aria-hidden="true"
        />
      )}
      <span className="relative z-10 inline-flex items-center gap-1.5">
        <Icon className="size-3.5" />
        {label}
      </span>
    </TabsTrigger>
  );

  return (
    <Tabs value={tab} onValueChange={(value) => setTab(value as ServerTab)} className="gap-4">
      {/* The Settings window's vertical tabs share this group name, so the row must be set here. */}
      <TabsList
        className={cn(UNDERLINE_TABS_LIST_CLASS, "group-data-[orientation=vertical]/tabs:flex-row")}
      >
        {trigger("local", Desktop, msg("connectors.tabs.local"))}
        {trigger("remote", Plug, msg("connectors.tabs.remote"))}
      </TabsList>
      <TabsContent value="local">
        <LocalMcpServers />
      </TabsContent>
      <TabsContent value="remote">{remote}</TabsContent>
    </Tabs>
  );
}
