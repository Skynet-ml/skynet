"use client";

import * as React from "react";
import { motion, useReducedMotion } from "motion/react";

import { WindowsSetupNote } from "@/features/computer-links/windows-setup-note";
import { useWait } from "@/shared/hooks/use-wait";
import { ListChecks, X } from "@/shared/ui/icons";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

const EASE = [0.16, 1, 0.3, 1] as const;

interface CliHook {
  event: string;
  matcher: string;
  runs: string;
  source: string;
  enabled: boolean;
}

interface HooksCardProps {
  provider: string;
  folder: string;
  /** The chat's account of the CLI; null when it is not known. */
  account: string | null;
  onClose: () => void;
}

/** The `/hooks` card: the hooks that the chat's CLI has for this folder. It starts none of them. */
export function HooksCard({ provider, folder, account, onClose }: HooksCardProps) {
  const reduce = useReducedMotion();
  const ref = React.useRef<HTMLElement>(null);
  // As the /session card: focus moves to the card, and back to the opener on close.
  React.useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const card = ref.current;
    card?.focus();
    return () => {
      const active = document.activeElement;
      const lost = !active || active === document.body || Boolean(card?.contains(active));
      if (lost && opener?.isConnected && opener !== card) opener.focus();
    };
  }, []);
  const [tries, setTries] = React.useState(0);
  const query = account && String(new URLSearchParams({ provider, folder, account }));
  const request = `${tries} ${query}`;
  // The answer keeps its request, so the list of another account or folder never shows.
  const [answer, setAnswer] = React.useState<{ request: string; hooks: CliHook[] | null } | null>(
    null,
  );
  React.useEffect(() => {
    let current = true;
    const read = async () => {
      if (!query) return null;
      const res = await fetchWithAuthRetry(
        `${getRuntimeEnv().apiUrl}/local/host-cli/hooks?${query}`,
        {},
      );
      if (!res.ok) return null;
      const body = (await res.json()) as { hooks: CliHook[]; failed: boolean };
      return body.failed ? null : body.hooks;
    };
    void read()
      .catch(() => null)
      .then((hooks) => {
        if (current) setAnswer({ request, hooks });
      });
    return () => {
      current = false;
    };
  }, [query, request]);
  const loaded = answer?.request === request ? answer : null;
  const wait = useWait({
    key: `cli-hooks:${provider}`,
    subject: request,
    active: !loaded,
    failed: loaded?.hooks === null,
  });
  return (
    <motion.section
      ref={ref}
      tabIndex={-1}
      aria-label={msg("agent.hooks.title")}
      aria-busy={!loaded}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation();
        onClose();
      }}
      initial={{ opacity: 0, y: reduce ? 0 : 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.28, ease: EASE }}
      className="rounded-md border border-border bg-card px-4 py-3 text-sm focus:outline-none"
    >
      <div className="mb-2 flex items-center gap-2">
        <ListChecks aria-hidden className="size-4 text-muted-foreground" />
        <h3 className="flex-1 text-sm! font-medium! text-foreground">{msg("agent.hooks.title")}</h3>
        <Button
          variant="ghost"
          size="icon-xs"
          onClick={onClose}
          aria-label={msg("shared.dialog.close")}
        >
          <X className="size-3.5" />
        </Button>
      </div>
      <WindowsSetupNote />
      {wait ? (
        <WaitProgress wait={wait} label={msg("share.loading")} />
      ) : !loaded ? (
        <SkeletonStatus>
          <div className="space-y-2">
            {["w-3/5", "w-4/5"].map((width) => (
              <div key={width} className="space-y-0.5">
                <div dir="ltr" className="flex h-5 items-center justify-between">
                  <Bone className="h-3.5 w-28" />
                  <Bone className="h-3.5 w-16" />
                </div>
                <div dir="ltr" className="flex h-4 items-center">
                  <Bone className={`h-3 ${width}`} />
                </div>
              </div>
            ))}
          </div>
        </SkeletonStatus>
      ) : !loaded.hooks ? (
        <div role="alert" className="flex items-center gap-2 text-muted-foreground">
          <span className="flex-1">{msg("agent.hooks.failed")}</span>
          <RetryIconButton
            label={msg("auto.features.agent.panel.components.generalistpanel.error_retry")}
            onClick={() => setTries((n) => n + 1)}
          />
        </div>
      ) : !loaded.hooks.length ? (
        <p className="text-muted-foreground">{msg("agent.hooks.empty")}</p>
      ) : (
        <ul className="max-h-80 space-y-2 overflow-y-auto edge-fade-y">
          {loaded.hooks.map((hook, index) => (
            <li key={index} className="space-y-0.5">
              {/* The names of the CLI's files and shell lines read left to right in RTL too. */}
              <div dir="ltr" className="flex flex-wrap gap-x-2 text-foreground">
                <span className="font-medium">{hook.event}</span>
                {hook.matcher && <span className="break-all">{hook.matcher}</span>}
                <span className="ms-auto text-muted-foreground">{hook.source}</span>
              </div>
              <div dir="ltr" className="break-all font-mono text-xs text-muted-foreground">
                {hook.runs}
              </div>
              {!hook.enabled && (
                <div className="text-xs text-muted-foreground">{msg("agent.hooks.off")}</div>
              )}
            </li>
          ))}
        </ul>
      )}
    </motion.section>
  );
}
