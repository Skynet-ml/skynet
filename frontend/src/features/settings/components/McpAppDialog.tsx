"use client";

import * as React from "react";

import { useCopyToClipboard } from "@/shared/ui/copy-button";
import { msg, formatMsg, type MessageKey } from "@/shared/lib/messages";
import { BrowseCard } from "@/shared/ui/browse";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { ArrowLeft, ArrowSquareOut, Plug } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { Segmented } from "@/shared/ui/segmented";
import {
  MCP_APPS,
  mcpHandoff,
  mcpUrlFor,
  type McpApp,
  type McpAppId,
  type McpServer,
  type McpUrls,
} from "../lib/mcp-apps";
import { CopyLine } from "./CopyLine";
import { IconAction } from "./InstalledSkills";

/** A step or limit of one app that its handoff does not show. */
const APP_NOTES: Partial<Record<McpAppId, MessageKey>> = {
  claude: "settings.mcp.dialog.note.claude",
  chatgpt: "settings.mcp.dialog.note.chatgpt",
  "grok-bot": "settings.mcp.dialog.note.grok_bot",
  hermes: "settings.mcp.dialog.note.hermes",
  other: "settings.mcp.dialog.note.other",
};

const appName = (app: McpApp) => app.name ?? msg("settings.mcp.dialog.other");

function AppMark({ app }: { app: McpApp }) {
  if (app.logo) return <ProviderLogo slug={app.logo} size={20} />;
  return <Plug className="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />;
}

/** Pick an app, then follow its steps. An app that cannot reach the server is off, with the reason. */
export function McpAppGrid({
  urls,
  onPick,
}: {
  urls: McpUrls;
  onPick: (app: McpApp) => void;
}) {
  const blocked = MCP_APPS.some((app) => mcpUrlFor(app, urls) === null);
  return (
    <div className="flex flex-col gap-3">
      <ul className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
        {MCP_APPS.map((app) => (
          <BrowseCard
            key={app.id}
            logo={<AppMark app={app} />}
            title={appName(app)}
            disabled={mcpUrlFor(app, urls) === null}
            onClick={() => onPick(app)}
          />
        ))}
      </ul>
      {blocked && (
        <p className="text-xs text-muted-foreground">{msg("settings.mcp.dialog.cloud_blocked")}</p>
      )}
    </div>
  );
}

/** The steps that connect one app to the server at `url`. */
export function McpAppSteps({
  app,
  server,
  url,
}: {
  app: McpApp;
  server: McpServer;
  url: string;
}) {
  const { copy } = useCopyToClipboard();
  const handoff = mcpHandoff(app.id, server, url);
  const note = APP_NOTES[app.id];
  const name = appName(app);
  return (
    <div className="flex flex-col gap-3 text-sm">
      {handoff.kind === "commands" && (
        <>
          <p>{formatMsg("settings.mcp.dialog.run_commands", { app: name })}</p>
          {handoff.commands.map((command) => (
            <CopyLine key={command} text={command} />
          ))}
        </>
      )}
      {(handoff.kind === "copy" || handoff.kind === "url") && <CopyLine text={handoff.text} />}
      {note && <p>{msg(note)}</p>}
      {(handoff.kind === "copy" || handoff.kind === "open") && (
        <Button asChild className="self-start">
          <a
            href={handoff.link}
            target="_blank"
            rel="noopener noreferrer"
            onClick={handoff.kind === "copy" ? () => void copy(handoff.text) : undefined}
          >
            {formatMsg(
              handoff.kind === "copy"
                ? "settings.mcp.dialog.copy_and_open"
                : "settings.mcp.dialog.open",
              { app: name },
            )}
            <ArrowSquareOut className="size-3.5 rtl:-scale-x-100" aria-hidden="true" />
          </a>
        </Button>
      )}
      <p className="text-xs text-muted-foreground">{msg("settings.mcp.dialog.approve_hint")}</p>
    </div>
  );
}

/** "Use in another app" for both MCP servers. `cliUrls` is null where there is no CLI-control server. */
export function McpAppDialog({
  open,
  onOpenChange,
  server,
  onServerChange,
  optimizationUrls,
  cliUrls,
  cliEnabled,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  server: McpServer;
  onServerChange: (server: McpServer) => void;
  optimizationUrls: McpUrls;
  cliUrls: McpUrls | null;
  cliEnabled: boolean;
}) {
  const [app, setApp] = React.useState<McpApp | null>(null);
  const shown = cliUrls ? server : "optimization";
  const urls = shown === "cli" && cliUrls ? cliUrls : optimizationUrls;
  const off = shown === "cli" && !cliEnabled;
  const url = app && !off ? mcpUrlFor(app, urls) : null;
  const changeOpen = (next: boolean) => {
    if (!next) setApp(null);
    onOpenChange(next);
  };
  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent className="sm:max-w-lg">
        <div className="flex items-start gap-2">
          {url && (
            <IconAction
              label={msg("settings.mcp.dialog.all_apps")}
              className="-ms-2 -mt-1.5 shrink-0"
              onClick={() => setApp(null)}
            >
              <ArrowLeft className="size-4 rtl:rotate-180" />
            </IconAction>
          )}
          <DialogTitleRow
            className="min-w-0 flex-1"
            title={
              app?.name && url
                ? formatMsg("settings.mcp.dialog.connect_title", { app: app.name })
                : msg("settings.mcp.use_in_app")
            }
            description={msg("settings.mcp.dialog.description")}
          />
        </div>
        {cliUrls && (
          <Segmented<McpServer>
            value={shown}
            onChange={onServerChange}
            label={msg("settings.mcp.dialog.server")}
            options={[
              { value: "optimization", label: msg("settings.mcp.server.optimization") },
              { value: "cli", label: msg("settings.mcp.server.cli") },
            ]}
          />
        )}
        {off ? (
          <p className="text-sm text-muted-foreground">{msg("settings.mcp.dialog.cli_off")}</p>
        ) : app && url ? (
          <McpAppSteps app={app} server={shown} url={url} />
        ) : (
          <McpAppGrid urls={urls} onPick={setApp} />
        )}
      </DialogContent>
    </Dialog>
  );
}
