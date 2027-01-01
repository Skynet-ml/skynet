"use client";

/* The servers that an ACP agent sends its model calls to. The agent itself gives the list. */

import * as React from "react";
import { EngineError, engineCall } from "@/features/local-engine";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Disclosure } from "@/shared/ui/disclosure";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";
import { FieldError } from "./CliSettingsFields";

/** The engine's `ModelServer`. */
interface ModelServer {
  readonly id: string;
  readonly protocols: readonly string[];
  readonly required: boolean;
  readonly current: { readonly protocol: string; readonly address: string } | null;
}

const CODE_FIELD = {
  dir: "ltr" as const,
  autoComplete: "off",
  autoCapitalize: "none",
  spellCheck: false,
  className: "font-mono",
};

/** `Name: value` on each line, or null when a line is something else. */
export function readHeaders(text: string): Record<string, string> | null {
  const headers: Record<string, string> = {};
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const at = line.indexOf(":");
    const [name, value] = [line.slice(0, at).trim(), line.slice(at + 1).trim()];
    if (at < 1 || !value || /\s/.test(name)) return null;
    headers[name] = value;
  }
  return headers;
}

const isAddress = (text: string) => /^https?:\/\/[^\s/]+\S*$/i.test(text);

function ServerForm({
  account,
  server,
  onChanged,
}: {
  account: string;
  server: ModelServer;
  onChanged: () => void;
}) {
  const id = React.useId();
  // One permission covers a saved server and one that is turned off.
  const may = usePairedMay("POST /local/engine/v1/providers/setModelServer");
  const [protocol, setProtocol] = React.useState(server.current?.protocol ?? server.protocols[0] ?? "");
  const [address, setAddress] = React.useState(server.current?.address ?? "");
  const [headers, setHeaders] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [asking, setAsking] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const run = async (change: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await change();
      setHeaders("");
      onChanged();
    } catch {
      setError(msg("local_providers.servers.save_failed"));
    } finally {
      setBusy(false);
      setAsking(false);
    }
  };
  const save = () => {
    const sent = readHeaders(headers);
    if (!isAddress(address.trim())) return setError(msg("local_providers.servers.bad_address"));
    if (!sent) return setError(msg("local_providers.servers.bad_headers"));
    void run(() =>
      engineCall("providers", "setModelServer", {
        account,
        server: server.id,
        protocol,
        address: address.trim(),
        ...(Object.keys(sent).length ? { headers: sent } : {}),
      }),
    );
  };

  return (
    <form
      data-model-server={server.id}
      aria-label={server.id}
      className="flex flex-col gap-2 rounded-lg border border-border/60 p-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!busy) save();
      }}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
        <span dir="ltr" className="break-all font-mono">
          {server.id}
        </span>
        <span className="text-xs text-muted-foreground">
          {msg(server.current ? "local_providers.servers.on" : "local_providers.servers.off")}
          {server.required && ` · ${msg("local_providers.servers.required")}`}
        </span>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-protocol`}>{msg("local_providers.servers.protocol")}</Label>
        <Select value={protocol} onValueChange={setProtocol} disabled={busy || !may}>
          <SelectTrigger id={`${id}-protocol`} size="sm" className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {server.protocols.map((name) => (
              <SelectItem key={name} value={name}>
                {name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-address`}>{msg("local_providers.servers.address")}</Label>
        <Input
          {...CODE_FIELD}
          id={`${id}-address`}
          value={address}
          disabled={busy || !may}
          onChange={(event) => setAddress(event.target.value)}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-headers`}>{msg("local_providers.servers.headers")}</Label>
        <Textarea
          {...CODE_FIELD}
          id={`${id}-headers`}
          rows={2}
          value={headers}
          disabled={busy || !may}
          onChange={(event) => setHeaders(event.target.value)}
        />
        <p className="text-xs text-muted-foreground">{msg("local_providers.servers.headers_help")}</p>
      </div>
      <FieldError id={`${id}-error`}>{error}</FieldError>
      <div className="flex justify-end gap-2">
        {server.current && !server.required && (
          <Button type="button" variant="ghost" size="sm" disabled={busy || !may} onClick={() => setAsking(true)}>
            {msg("local_providers.servers.turn_off")}
          </Button>
        )}
        <Button type="submit" size="sm" disabled={busy || !may || !protocol || !address.trim()}>
          <BusyLabel busy={busy && !asking} name="agent-model-server">
            {msg("local_providers.servers.save")}
          </BusyLabel>
        </Button>
      </div>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={formatMsg("local_providers.servers.turn_off_title", { name: `⁨${server.id}⁩` })}
        description={msg("local_providers.servers.ends_chats")}
        confirmLabel={msg("local_providers.servers.turn_off")}
        cancelLabel={msg("shared.agent.cancel")}
        pending={busy}
        onConfirm={() => void run(() => engineCall("providers", "disableModelServer", account, server.id))}
      />
    </form>
  );
}

/** Reading the list starts the agent, so it waits until the user opens it. */
export function AgentModelServers({ account }: { account: string }) {
  const id = React.useId();
  const [open, setOpen] = React.useState(false);
  const [state, setState] = React.useState<{
    servers: readonly ModelServer[] | null;
    failed: "none" | "failed" | null;
  }>({ servers: null, failed: null });
  const latest = React.useRef(0);
  const load = React.useCallback(async () => {
    const turn = ++latest.current;
    setState((now) => ({ ...now, failed: null }));
    try {
      const servers = await engineCall<ModelServer[]>("providers", "modelServers", account);
      if (turn === latest.current) setState({ servers, failed: null });
    } catch (error) {
      const failed = error instanceof EngineError && error.code === "refused" ? "none" : "failed";
      if (turn === latest.current) setState((now) => ({ ...now, failed }));
    }
  }, [account]);
  React.useEffect(
    () => () => {
      latest.current += 1;
    },
    [],
  );
  const { servers, failed } = state;
  return (
    <Disclosure
      id={`${id}-servers`}
      label={msg("local_providers.servers.title")}
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) void load();
      }}
    >
      <div className="flex flex-col gap-3">
        <p className="text-xs text-muted-foreground">
          {msg("local_providers.servers.help")} {msg("local_providers.servers.ends_chats")}
        </p>
        {failed && (
          <InlineErrorRow
            message={msg(failed === "none" ? "local_providers.servers.none" : "local_providers.servers.load_failed")}
            action={
              <Button type="button" variant="ghost" size="xs" onClick={() => void load()}>
                {msg("local_providers.retry")}
              </Button>
            }
          />
        )}
        {!servers && !failed && (
          <span role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
            <Spinner name="agent-model-servers" idle={null} /> {msg("local_providers.servers.loading")}
          </span>
        )}
        {servers?.length === 0 && (
          <p className="text-xs text-muted-foreground">{msg("local_providers.servers.empty")}</p>
        )}
        {servers?.map((server) => (
          <ServerForm
            // A form starts again only when its own saved values change, so a save keeps the text in the others.
            key={JSON.stringify([server.id, server.current])}
            account={account}
            server={server}
            onChanged={() => void load()}
          />
        ))}
      </div>
    </Disclosure>
  );
}
