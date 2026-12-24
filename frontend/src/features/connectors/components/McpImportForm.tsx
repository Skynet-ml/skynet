"use client";

import * as React from "react";
import {
  addLocalMcpServer,
  addMcpConnection,
  getMcpDirectory,
  listLocalMcpServers,
  listMcpConnections,
} from "@/shared/lib/api";
import { useLinkedAccount, wasLinked } from "@/shared/hooks/use-linked-account";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { userErrorMessage } from "@/shared/lib/user-error";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { DownloadSimple } from "@/shared/ui/icons";
import { Label } from "@/shared/ui/primitives/label";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { CONNECTORS_CHANGED_EVENT, mcpClientApp } from "../hooks/use-connectors";
import { isValidMcpUrl, parseMcpConfig, type ImportedServer } from "../lib/mcp-servers";
import { shownCommand, shownUrl, visibleText } from "../lib/shown-command";

/** One server of the preview: where it goes, or why it cannot be added. */
interface PreviewRow {
  server: ImportedServer;
  /** ``account``: the user's account, for every device. ``mac``: this Mac only. */
  target: "account" | "mac" | null;
  /** The preset with the same URL, which the backend knows how to sign in to. */
  preset: string | null;
  note: string | null;
  picked: boolean;
  result: { ok: boolean; text: string } | null;
}

/** The address or command of a server, with each value that can be a secret hidden. */
function shownTarget(server: ImportedServer): string | null {
  if (server.kind === "url") return shownUrl(server.url).text;
  if (server.kind === "command") return shownCommand(server.command, server.args).text;
  return server.kind === "secret" ? server.shown : null;
}

/** Read what already exists and decide for each server where it goes. */
async function preview(servers: ImportedServer[], remoteOpen: boolean): Promise<PreviewRow[]> {
  const local = isLocalMode();
  const [remote, directory, mac] = await Promise.all([
    remoteOpen ? listMcpConnections("hosted").then((res) => res.connections) : [],
    remoteOpen ? getMcpDirectory("hosted").then((res) => res.presets) : [],
    local ? listLocalMcpServers().then((res) => res.servers) : [],
  ]);
  const taken = {
    account: new Set(remote.map((c) => c.name)),
    mac: new Set(mac.map((s) => s.name)),
  };
  return servers.map((server) => {
    const row = { server, target: null, preset: null, picked: false, result: null };
    if (server.kind === "secret") return { ...row, note: msg("connectors.import.has_key") };
    if (server.kind === "unsupported")
      return { ...row, note: msg("connectors.import.unsupported") };
    const remoteUrl = server.kind === "url" && remoteOpen && isValidMcpUrl(server.url);
    const target = remoteUrl ? "account" : local ? "mac" : null;
    if (!target) return { ...row, note: msg("connectors.import.mac_only") };
    const preset = remoteUrl ? (directory.find((p) => p.url === server.url)?.name ?? null) : null;
    const name = preset ?? server.name;
    if (taken[target].has(name)) return { ...row, note: msg("connectors.import.exists") };
    taken[target].add(name);
    return {
      ...row,
      target,
      preset,
      note: server.kind === "command" ? msg("connectors.import.runs_command") : null,
      // The user must pick each command by hand: it runs a program on this Mac.
      picked: server.kind === "url",
    };
  });
}

/** Add one server, and give the text of its result. */
async function addServer({ server, target, preset }: PreviewRow): Promise<string> {
  const { name } = server;
  if (target === "account" && server.kind === "url") {
    const client = mcpClientApp();
    const { authorize_url } = await addMcpConnection(
      preset ? { preset, client } : { name, url: server.url, client },
      "hosted",
    );
    // No sign-in opens here: many tabs at once would be blocked. The row has a Connect button.
    return msg(
      authorize_url === null ? "connectors.import.added" : "connectors.import.needs_sign_in",
    );
  }
  if (server.kind === "command") {
    const { command, args, env } = server;
    await addLocalMcpServer({ name, type: "stdio", command, args, env });
  } else if (server.kind === "url") {
    await addLocalMcpServer({ name, type: "http", url: server.url });
  }
  return msg("connectors.import.added_mac");
}

/**
 * Add many servers from a configuration that the user pastes. Nothing is read
 * from another tool, no key is copied, and nothing is added before the user
 * sees the list and confirms it.
 */
export function McpImportForm({ onClose }: { onClose: () => void }) {
  const local = isLocalMode();
  const account = useLinkedAccount();
  const remoteOpen = !local || (account ? account.linked : wasLinked());
  const [text, setText] = React.useState("");
  const [rows, setRows] = React.useState<PreviewRow[] | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const done = rows?.some((row) => row.result) ?? false;
  const picked = rows?.filter((row) => row.picked).length ?? 0;

  const patch = (index: number, next: Partial<PreviewRow>) =>
    setRows((list) => list?.map((row, i) => (i === index ? { ...row, ...next } : row)) ?? null);

  const check = async () => {
    const servers = parseMcpConfig(text);
    if (!servers) {
      setError(msg("connectors.import.invalid"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      setRows(await preview(servers, remoteOpen));
      // The pasted text can hold keys, so it goes away as soon as it is read.
      setText("");
    } catch (err) {
      setError(userErrorMessage(err, msg("connectors.mcp.error")));
    } finally {
      setBusy(false);
    }
  };

  const add = async () => {
    if (!rows) return;
    setBusy(true);
    for (const [index, row] of rows.entries()) {
      if (!row.picked) continue;
      try {
        patch(index, { result: { ok: true, text: await addServer(row) } });
      } catch (err) {
        const failed = userErrorMessage(err, msg("connectors.toast.failed"));
        patch(index, { result: { ok: false, text: failed } });
      }
    }
    setBusy(false);
    window.dispatchEvent(new Event(CONNECTORS_CHANGED_EVENT));
  };

  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-border/50 px-3 py-2.5">
      {rows === null ? (
        <div className="flex flex-col gap-1">
          <Label htmlFor="mcp-import-text" className="text-xs">
            {msg("connectors.import.label")}
          </Label>
          <Textarea
            id="mcp-import-text"
            dir="ltr"
            rows={6}
            autoFocus
            autoComplete="off"
            spellCheck={false}
            placeholder={'{ "mcpServers": { … } }'}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") onClose();
            }}
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? "mcp-import-error" : "mcp-import-hint"}
            className="font-mono"
          />
          <p id="mcp-import-hint" className="text-xs text-muted-foreground">
            {msg("connectors.import.hint")}
          </p>
          {error && (
            <p id="mcp-import-error" role="alert" className="text-xs text-destructive">
              {error}
            </p>
          )}
        </div>
      ) : (
        <>
          <ul className="flex flex-col gap-2">
            {rows.map(({ server, target, note, picked: on, result }, index) => (
              <li key={`${index}-${server.label}`} data-mcp-import={server.name}>
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={on}
                    disabled={!target || busy || done}
                    onChange={() => patch(index, { picked: !on })}
                    className="mt-1 accent-primary-fill"
                  />
                  <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span dir="auto" className="break-all text-start font-medium">
                      {visibleText(server.label)}
                    </span>
                    {server.kind !== "unsupported" && (
                      <code
                        dir="ltr"
                        className="whitespace-pre-wrap break-all text-start text-xs text-muted-foreground"
                      >
                        {shownTarget(server)}
                      </code>
                    )}
                    {server.kind === "command" && target && server.env.length > 0 && (
                      <span className="text-start text-xs text-muted-foreground">
                        {formatMsg("connectors.import.env", { names: server.env.join(", ") })}
                      </span>
                    )}
                    {result ? (
                      <span
                        role={result.ok ? "status" : "alert"}
                        className={
                          result.ok
                            ? "text-start text-xs text-foreground"
                            : "text-start text-xs text-destructive"
                        }
                      >
                        {result.text}
                      </span>
                    ) : (
                      note && (
                        <span className="text-start text-xs text-muted-foreground">{note}</span>
                      )
                    )}
                  </span>
                </label>
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">
            {msg("connectors.import.keys_not_copied")}
          </p>
        </>
      )}
      <KeyFormActions
        submitLabel={
          done
            ? msg("connectors.import.done")
            : rows
              ? msg("connectors.import.add")
              : msg("connectors.import.check")
        }
        submitIcon={<DownloadSimple className="size-4" aria-hidden="true" />}
        busy={busy}
        disabled={busy || (rows === null ? !text.trim() : !done && picked === 0)}
        onSubmit={() => (done ? onClose() : void (rows ? add() : check()))}
        onCancel={onClose}
      />
    </div>
  );
}
