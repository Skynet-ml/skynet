"use client";

import * as React from "react";
import { type CliInstall, engineCall, keepEngineWatch } from "@/features/local-engine";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";
import { TaskProgress } from "@/shared/ui/task-progress";
import { ANTIGRAVITY } from "../lib/local-models";

/** Who gives the download of each CLI that the engine can install. */
const VENDORS: Readonly<Record<string, string>> = {
  "claude-code": "Anthropic",
  "codex-cli": "OpenAI",
  [ANTIGRAVITY]: "Google",
};

/** `ours`: it worked while this was open. The engine also keeps the result of an old install. */
type Shown = CliInstall & { readonly ours: boolean };

const WORKING: ReadonlySet<CliInstall["phase"]> = new Set(["downloading", "extracting", "verifying"]);

/** The engine's install of a CLI. It starts only when the user presses the button. */
export function EngineInstall({
  account,
  provider,
  name,
  onInstalled,
}: {
  /** The engine's id of the account. */
  account: string;
  provider: string;
  name: string;
  onInstalled: () => void;
}) {
  const [install, setInstall] = React.useState<Shown | null>(null);
  const [asking, setAsking] = React.useState<"start" | "cancel" | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  // The watch connects again by itself, so the next state clears this.
  const [lost, setLost] = React.useState(false);
  const followed = React.useRef<string | null>(null);
  const latest = React.useRef<CliInstall | null>(null);
  const finished = React.useRef(false);
  const onInstalledRef = React.useRef(onInstalled);
  React.useEffect(() => {
    onInstalledRef.current = onInstalled;
  });
  const take = React.useCallback((state: CliInstall) => {
    latest.current = state;
    setLost(false);
    if (WORKING.has(state.phase)) followed.current = state.operation;
    const ours = state.operation !== null && state.operation === followed.current;
    setInstall({ ...state, ours });
    if (state.phase === "succeeded" && ours && !finished.current) {
      finished.current = true;
      onInstalledRef.current();
    }
  }, []);
  React.useEffect(
    () =>
      keepEngineWatch<CliInstall>("providers", "watchInstall", [account], take, () => setLost(true)),
    [account, take],
  );

  const working = install !== null && WORKING.has(install.phase);
  const start = async () => {
    setAsking("start");
    setError(null);
    try {
      const state = await engineCall<CliInstall>("providers", "startInstall", account);
      followed.current = state.operation;
      // The watch can be ahead of this answer.
      take(latest.current?.operation === state.operation ? latest.current : state);
    } catch {
      setError(formatMsg("local_providers.install.error.start_failed", { name }));
    } finally {
      setAsking(null);
    }
  };
  const cancel = async () => {
    if (!install?.operation) return;
    setAsking("cancel");
    setError(null);
    try {
      await engineCall("providers", "cancelInstall", account, install.operation);
    } catch {
      setError(msg("local_providers.engine_install.cancel_failed"));
    } finally {
      setAsking(null);
    }
  };

  const failure =
    error ??
    (install?.ours && install.phase === "failed"
      ? formatMsg("local_providers.install.error.install_failed", { name })
      : lost
        ? msg("local_providers.engine_install.lost")
        : null);
  // The engine knows the size of the whole download only while it downloads.
  const sized = install?.phase === "downloading" && install.totalBytes ? install.totalBytes : null;
  const label = formatMsg(
    install?.phase === "downloading"
      ? "local_providers.engine_install.downloading"
      : "local_providers.install.running",
    { name },
  );
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border p-3.5">
      {working ? (
        <div className="flex items-center gap-3">
          <TaskProgress
            className="flex-1"
            label={label}
            aria-label={label}
            value={sized && install.downloadedBytes}
            max={sized}
            count={sized && `${Math.floor(Math.min(1, install.downloadedBytes / sized) * 100)}%`}
          />
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={asking === "cancel"}
            onClick={() => void cancel()}
          >
            {msg("shared.agent.cancel")}
          </Button>
        </div>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            {formatMsg("local_providers.engine_install.help", { name, vendor: VENDORS[provider] ?? name })}
          </p>
          <Button
            type="button"
            className="self-start"
            disabled={asking !== null}
            onClick={() => void start()}
          >
            {formatMsg("local_providers.install.button", { name })}
          </Button>
        </>
      )}
      <div role="status" className="flex flex-col gap-1 text-sm empty:hidden">
        {install?.ours && install.phase === "cancelled" && !failure && (
          <p className="text-muted-foreground">{msg("local_providers.install.error.cancelled")}</p>
        )}
        {failure && <p className="text-destructive">{failure}</p>}
        {failure && install?.ours && install.phase === "failed" && install.message && (
          <p className="break-words text-xs text-muted-foreground" dir="auto">
            {install.message}
          </p>
        )}
      </div>
    </div>
  );
}
