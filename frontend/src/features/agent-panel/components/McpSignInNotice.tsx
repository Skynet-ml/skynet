"use client";

import * as React from "react";

import { engineCall, signInToMcpServer, useMcpPicture } from "@/features/local-engine";
import type { EngineMcpServer } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { StepRow } from "@/shared/ui/agent/activity-steps";
import type { ProviderNotice } from "@/shared/ui/agent/types";
import { CheckCircle, Plug } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { BusyLabel } from "@/shared/ui/spinner";

import { visibleText } from "../lib/exact-value";

type Target = NonNullable<ProviderNotice["mcpSignIn"]>;

// The CLI does not tell a later view of the chat that this sign-in ended.
const signedInAt = new Map<string, number>();

/** The sign-in to an MCP server that the agent needs. It ends as one quiet line. */
export function McpSignInNotice({ target, at }: { target: Target; at: number }) {
  const { chatId, providerThreadId, server, requested } = target;
  const key = JSON.stringify([chatId, server]);
  // The agent chose the name, so a hidden character in it must show.
  const name = visibleText(server);
  const picture = useMcpPicture(server);
  const [listed, setListed] = React.useState<EngineMcpServer>();
  const [here, setHere] = React.useState(() => (signedInAt.get(key) ?? -1) >= at);
  const [state, setState] = React.useState<"idle" | "busy" | "failed">("idle");
  const mounted = React.useRef(false);

  React.useEffect(() => {
    mounted.current = true;
    if (isLocalMode())
      engineCall<readonly EngineMcpServer[]>("mcp", "servers")
        .then((servers) => {
          if (mounted.current)
            setListed(servers.find((one) => one.name === server && one.folder === null));
        })
        // The card works without the address of the server.
        .catch(() => {});
    return () => {
      mounted.current = false;
    };
  }, [server]);

  const signIn = async () => {
    setState("busy");
    const ended = await signInToMcpServer(
      { chatId, providerThreadId, server },
      () => mounted.current,
    ).catch(() => false);
    if (ended) signedInAt.set(key, Date.now());
    if (!mounted.current) return;
    setHere(ended);
    setState(ended ? "idle" : "failed");
  };

  if (here || listed?.signIn === "signed_in")
    return (
      <StepRow
        icon={CheckCircle}
        picture={picture}
        label={formatMsg("agent.mcp_sign_in.done", { name })}
        status="done"
      />
    );

  const button = (
    <Button
      type="button"
      size="xs"
      variant={requested ? "default" : "outline"}
      disabled={state === "busy"}
      onClick={() => void signIn()}
    >
      <BusyLabel busy={state === "busy"} name="mcp-sign-in">
        {msg("agent.cli.mcp_sign_in")}
      </BusyLabel>
    </Button>
  );
  const failed = state === "failed" && (
    <p role="alert" className="text-xs text-destructive">
      {msg("agent.mcp_sign_in.failed")}
    </p>
  );
  const logo = picture ? (
    <img
      src={picture}
      alt=""
      draggable={false}
      className="size-4 shrink-0 object-contain dark:bg-white dark:scheme-light"
    />
  ) : (
    <Plug className="size-4 shrink-0" aria-hidden="true" />
  );

  if (!requested)
    return (
      <div
        role="status"
        className="flex min-w-0 flex-col gap-1 text-[0.8125rem] text-muted-foreground"
      >
        <div className="flex min-w-0 items-center gap-2">
          {logo}
          <span className="min-w-0 [overflow-wrap:anywhere]">
            {formatMsg("agent.mcp_sign_in.needed", { name })}
          </span>
          {button}
        </div>
        {failed}
      </div>
    );
  return (
    <div
      role="status"
      className="flex min-w-0 flex-col gap-2 border border-border/50 bg-white px-4 py-3 dark:bg-card"
    >
      <div className="flex min-w-0 items-center gap-2.5">
        {logo}
        <div className="min-w-0 flex-1">
          <p className="truncate text-[0.875rem] font-semibold leading-tight">
            {formatMsg("agent.mcp_sign_in.title", { name })}
          </p>
          {listed?.address && (
            <p className="truncate text-xs text-muted-foreground">
              <bdi dir="ltr">{listed.address}</bdi>
            </p>
          )}
        </div>
        {button}
      </div>
      <p className="text-xs text-muted-foreground">{msg("agent.mcp_sign_in.hint")}</p>
      {failed}
    </div>
  );
}
