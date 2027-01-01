"use client";

import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import * as React from "react";
import { toast } from "react-toastify";
import { wasLinked } from "@/shared/hooks/use-linked-account";
import { useWait } from "@/shared/hooks/use-wait";
import { finishOAuth } from "@/shared/lib/api";
import { parseOAuthFinish } from "@/shared/lib/oauth-finish";
import { forgetOAuthReturn, takeOAuthReturn } from "@/shared/lib/oauth-return";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { LogoMarquee } from "@/shared/ui/logo-marquee";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useSettingsModal } from "@/features/settings";
import { CONNECTORS_CHANGED_EVENT } from "../hooks/use-connectors";
import {
  ConnectionsSkeleton,
  DirectorySkeleton,
  McpConnectionsList,
  announceWebFinish,
} from "./McpConnectionsList";
import { EngineMcpServers } from "./EngineMcpServers";
import { SourceControlSection } from "./SourceControlSection";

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
 * ``finishing`` is true while a connector finish runs, so the tab shows a
 * skeleton instead of a stale "not connected" list.
 */
function useOAuthFinishFragment() {
  const [finishing, setFinishing] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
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
        // Keep the skeleton while the page goes back, so the list never shows.
        if (back) {
          window.location.replace(back);
          return;
        }
        // The list mounts after the skeleton, so it loads the links as they are now.
        notifyConnectorsChanged();
        setFinishing(false);
      })
      .catch((err) => {
        forgetOAuthReturn();
        setFailed(true);
        setFinishing(false);
        toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
      });
    // Runs once on mount: the fragment is read and cleared in the same pass.
  }, []);
  return { finishing, failed };
}

/**
 * Settings → Connectors: one list of the user's connectors. MCP servers and
 * the dataset connectors that Skynet builds in are rows of the same list.
 */
export function ConnectorsTab() {
  return usePairedBrowser() ? <PairedConnectors /> : <OwnerConnectors />;
}

/** The MCP servers and the source control of this computer, without the connectors of the owner's account. */
function PairedConnectors() {
  return (
    <div data-setup="connectors" className="space-y-4">
      <EngineMcpServers />
      <SourceControlSection />
    </div>
  );
}

function OwnerConnectors() {
  const { targetFocus, clearFocus } = useSettingsModal();
  // Held locally so the highlight outlives the context value, which is cleared
  // right away so a later manual open of Settings doesn't re-focus it.
  const [focusProvider] = React.useState(targetFocus);
  React.useEffect(() => {
    if (targetFocus) clearFocus();
  }, [targetFocus, clearFocus]);
  useConnectorErrorParam();
  const { finishing, failed } = useOAuthFinishFragment();
  const wait = useWait({
    key: "connector:finish",
    active: finishing,
    failed,
    typicalMs: 3000,
  });

  return (
    <div data-setup="connectors" className="space-y-4">
      {finishing ? (
        <div className="relative flex flex-col gap-2.5">
          <WaitProgress floating wait={wait} label={msg("auth.login.loading")} />
          {(!isLocalMode() || wasLinked()) && <LogoMarquee items={[]} />}
          <ConnectionsSkeleton />
          <DirectorySkeleton />
        </div>
      ) : (
        <McpConnectionsList focusProvider={focusProvider} />
      )}
      <EngineMcpServers />
      <SourceControlSection />
    </div>
  );
}
