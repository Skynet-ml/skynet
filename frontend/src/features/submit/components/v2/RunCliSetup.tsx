"use client";

import * as React from "react";

import { ServerLogo } from "@/features/connectors";
import { listLocalMcpServers } from "@/shared/lib/api";
import { useWait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { Disclosure } from "@/shared/ui/disclosure";
import { HookIcon } from "@/shared/ui/hook-icon";
import { BookOpenText, PencilSimple, Plug } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

import {
  CLI_SETUP_PARTS,
  type CliSetup,
  type CliSetupPart,
  compactSetup,
  type RunCliRow,
} from "../../lib/run-cli";

const PART_ICONS: Record<CliSetupPart, React.ComponentType<{ className?: string }>> = {
  instructions: PencilSimple,
  skills: BookOpenText,
  hooks: HookIcon,
  mcp_servers: Plug,
};

/** The user's MCP servers, each with a switch. The list loads when it first shows. */
function McpServerList({
  off,
  onChange,
}: {
  off: readonly string[];
  onChange: (off: string[]) => void;
}) {
  const [names, setNames] = React.useState<string[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  React.useEffect(() => {
    let cancelled = false;
    setFailed(false);
    listLocalMcpServers()
      .then(({ servers }) => {
        if (!cancelled) setNames([...new Set(servers.map((server) => server.name))]);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  const loading = !names && !failed;
  const wait = useWait({ key: "run-cli-mcp-servers", active: loading, failed });
  useRememberedCount("run-cli-mcp-servers", names && new Set([...names, ...off]).size);
  const bones = useSkeletonRows("run-cli-mcp-servers", 36, 3);
  if (loading)
    return (
      <div className="relative">
        <SkeletonStatus label={msg("share.loading")}>
          {bones === 0 ? (
            <p className="py-3 text-xs">
              <TextBone>{msg("submit.v2.run_cli.setup.servers_empty")}</TextBone>
            </p>
          ) : (
            <div className="max-h-64 overflow-hidden py-1 ps-7">
              {Array.from({ length: bones }, (_, i) => (
                <div key={i} className="flex min-h-11 items-center gap-3 pe-1 lg:min-h-9">
                  <Bone className="size-5" />
                  <Bone className="h-3.5 w-28" />
                  <Bone className="ms-auto h-5 w-9 rounded-full" />
                </div>
              ))}
            </div>
          )}
        </SkeletonStatus>
        <WaitProgress floating wait={wait} label={msg("share.loading")} />
      </div>
    );
  // A server that left the Mac stays listed while it is off, so the user can clear it.
  const shown = [...new Set([...(names ?? []), ...off])];
  return (
    <>
      {failed && (
        <InlineErrorRow
          className="my-3"
          message={msg("submit.v2.run_cli.setup.servers_failed")}
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setAttempt((count) => count + 1)}
            >
              {msg("local_providers.retry")}
            </Button>
          }
        />
      )}
      {!failed && shown.length === 0 && (
        <p className="py-3 text-xs text-muted-foreground">
          {msg("submit.v2.run_cli.setup.servers_empty")}
        </p>
      )}
      {shown.length > 0 && (
        <ul className="max-h-64 overflow-y-auto overscroll-contain py-1 ps-7">
          {shown.map((name) => (
            <li key={name} className="flex min-h-11 items-center gap-3 pe-1 lg:min-h-9">
              <ServerLogo name={name} />
              <bdi className="min-w-0 flex-1 truncate text-start text-sm" title={name}>
                {name}
              </bdi>
              <Switch
                aria-label={name}
                checked={!off.includes(name)}
                onCheckedChange={(on) =>
                  onChange(on ? off.filter((each) => each !== name) : [...off, name])
                }
              />
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * The user's own setup of the picked CLI. Everything is on by default, so the
 * closed row only says "Full setup" or what is off.
 */
export function RunCliSetup({
  can,
  setup,
  onChange,
}: {
  /** The parts that the CLI can turn off. */
  can: RunCliRow["setup"];
  setup: CliSetup;
  onChange: (setup: CliSetup | null) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [opened, setOpened] = React.useState(false);
  // A saved part that is off stays listed, so the user can turn it on again.
  const parts = CLI_SETUP_PARTS.filter((part) => can[part] || setup[part] === false);
  const serversOff = setup.mcp_servers_off ?? [];
  const mcpOn = setup.mcp_servers !== false;
  const listsServers = mcpOn && (can.mcp_servers_off === true || serversOff.length > 0);
  if (parts.length === 0 && !listsServers) return null;

  const off = [
    ...parts
      .filter((part) => setup[part] === false)
      .map((part) => msg(`submit.v2.run_cli.setup.${part}`)),
    ...(mcpOn ? serversOff : []),
  ];
  const summary = off.length
    ? msg("submit.v2.run_cli.setup.off", { parts: off.join(", ") })
    : msg("submit.v2.run_cli.setup.full");

  return (
    <Disclosure
      id="v2-run-cli-setup"
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) setOpened(true);
      }}
      label={
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          {msg("submit.v2.run_cli.setup.title")}
          <span
            className="min-w-0 break-words text-xs font-normal text-muted-foreground"
            dir="auto"
          >
            {summary}
          </span>
        </span>
      }
    >
      <div className="px-1">
        {parts.map((part) => (
          <SettingsRow
            inline
            key={part}
            icon={PART_ICONS[part]}
            label={msg(`submit.v2.run_cli.setup.${part}`)}
            description={msg(`submit.v2.run_cli.setup.${part}_desc`)}
          >
            <Switch
              aria-label={msg(`submit.v2.run_cli.setup.${part}`)}
              checked={setup[part] !== false}
              onCheckedChange={(on) => onChange(compactSetup({ ...setup, [part]: on }))}
            />
          </SettingsRow>
        ))}
        {opened && listsServers && (
          <McpServerList
            off={serversOff}
            onChange={(next) => onChange(compactSetup({ ...setup, mcp_servers_off: next }))}
          />
        )}
      </div>
    </Disclosure>
  );
}
