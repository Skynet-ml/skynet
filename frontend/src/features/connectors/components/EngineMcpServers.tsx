"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type {
  EngineMcpServer,
  EngineMcpSetup,
  FoundMcpServer,
} from "@/features/local-engine/types";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  ArrowSquareOut,
  Check,
  DownloadSimple,
  PencilSimple,
  Plug,
  Plus,
  SignOut,
  Trash,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { PairedFields } from "@/shared/ui/paired-may";

import { EngineMcpImport } from "./EngineMcpImport";
import { EngineMcpProjectSwitches } from "./EngineMcpProjectSwitches";
import { EMPTY_SETUP, EngineMcpServerForm, type ServerFormStart } from "./EngineMcpServerForm";
import { ConnectAction, RowAction } from "./RowAction";
import { ServerLogo } from "./ServerLogo";

/** The time between two looks at the sign-in, which can also end in the browser. */
export const SIGN_IN_POLL_MS = 3000;
const ADDRESS_MAX = 16_384;

const read = () => engineCall<readonly EngineMcpServer[]>("mcp", "servers");
const refOf = ({ name, folder }: EngineMcpServer) => ({ name, folder });
const keyOf = (server: EngineMcpServer) => JSON.stringify([server.folder, server.name]);
const isWebAddress = (text: string) => /^https?:\/\//i.test(text);

/** The state of a row. A server that needs no sign-in has nothing to tell while it is on. */
function stateOf({ on, signIn }: EngineMcpServer) {
  if (!on) return { color: "var(--status-cancelled)", text: msg("connectors.mcp.status.disabled") };
  if (signIn === "signed_in")
    return { color: "var(--status-success)", text: msg("connectors.mcp.status.connected") };
  if (signIn === "signed_out")
    return { color: "var(--status-paused)", text: msg("connectors.mcp.status.needs_auth") };
  if (signIn === "unreachable")
    return { color: "var(--status-failed)", text: msg("connectors.mcp.status.failed") };
  return null;
}

/** The rest of a sign-in that the browser did not bring back by itself. */
function FinishSignIn({
  server,
  url,
  onDone,
  onCancel,
}: {
  server: EngineMcpServer;
  url: string;
  onDone: () => Promise<void>;
  onCancel: () => void;
}) {
  const id = React.useId();
  const [address, setAddress] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const callbackUrl = address.trim();
  const finish = async () => {
    if (busy || !isWebAddress(callbackUrl)) return;
    setBusy(true);
    setFailed(false);
    try {
      await engineCall("mcp", "finishServerSignIn", { ...refOf(server), callbackUrl });
      await onDone();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mt-2 flex flex-col gap-2 border-t border-border/50 pt-2">
      <p className="text-xs text-muted-foreground">
        {msg("localUsage.terminal.pageOpened")}{" "}
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-foreground underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {msg("localUsage.signInLink")}
          <ArrowSquareOut className="size-3" aria-hidden="true" />
        </a>
      </p>
      <Label htmlFor={id} className="text-xs">
        {msg("connectors.engine_mcp.address")}
      </Label>
      <Input
        id={id}
        dir="ltr"
        autoComplete="off"
        spellCheck={false}
        maxLength={ADDRESS_MAX}
        value={address}
        onChange={(event) => setAddress(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") void finish();
        }}
        aria-describedby={`${id}-hint`}
        aria-invalid={failed || undefined}
        className={TOUCH_FIELD_SM}
      />
      <p id={`${id}-hint`} className="text-xs text-muted-foreground">
        {msg("connectors.engine_mcp.address_hint")}
      </p>
      {failed && (
        <p role="alert" className="text-xs text-destructive">
          {msg("connectors.engine_mcp.address_failed")}
        </p>
      )}
      <KeyFormActions
        submitLabel={msg("connectors.engine_mcp.finish")}
        submitIcon={<Check className="size-4" aria-hidden="true" />}
        busy={busy}
        busyName="mcp-connect"
        disabled={busy || !isWebAddress(callbackUrl)}
        onSubmit={() => void finish()}
        onCancel={onCancel}
      />
    </div>
  );
}

/** The servers that the engine gives to the agents of this computer. The user or an agent adds them. */
export function EngineMcpServers() {
  const [signing, setSigning] = React.useState<{ key: string; url: string } | null>(null);
  const { shown, data, failed, refreshing, reload } = useEngineRead(
    read,
    signing ? SIGN_IN_POLL_MS : undefined,
  );
  const policy = useManagedPolicy("mcpServers");
  const startPolicy = useManagedPolicy("eagerMcpServers");
  const [changed, setChanged] = React.useState<readonly EngineMcpServer[] | null>(null);
  const [busy, setBusy] = React.useState<string | null>(null);
  const [importing, setImporting] = React.useState(false);
  // The key of a saved server, or null for a new one.
  const [form, setForm] = React.useState<{ key: string | null; start: ServerFormStart } | null>(
    null,
  );
  const [removing, setRemoving] = React.useState<EngineMcpServer | null>(null);
  React.useEffect(() => {
    setChanged(null);
    // The browser can end the sign-in by itself.
    setSigning((now) =>
      now && data?.some((server) => keyOf(server) === now.key && server.canSignIn) ? now : null,
    );
  }, [data]);
  const servers = changed ?? data ?? [];
  if (!shown || (!failed && !changed && !data)) return null;

  const run = async (
    server: EngineMcpServer,
    action: () => Promise<void>,
    failure = msg("connectors.toast.failed"),
  ) => {
    setBusy(keyOf(server));
    try {
      await action();
    } catch {
      toast.error(failure, { position: "top-center" });
    } finally {
      setBusy(null);
    }
  };
  const signIn = async (server: EngineMcpServer) => {
    const { url } = await engineCall<{ url: string }>("mcp", "startServerSignIn", refOf(server));
    if (!isWebAddress(url)) throw new Error("The sign-in address is not a web address.");
    window.open(url, "_blank", "noopener,noreferrer");
    setSigning({ key: keyOf(server), url });
  };
  const add = (found?: FoundMcpServer) =>
    setForm({
      key: null,
      start: {
        name: found?.newName ?? "",
        isNew: true,
        folder: null,
        on: found?.on ?? true,
        setup: found?.setup ?? EMPTY_SETUP,
        start: { on: false, locked: startPolicy !== null },
      },
    });
  const edit = async (server: EngineMcpServer) => {
    const { startsWithChat, canSetStart, ...setup } = await engineCall<
      EngineMcpSetup & { startsWithChat: boolean; canSetStart: boolean }
    >("mcp", "serverSetup", refOf(server));
    setForm({
      key: keyOf(server),
      start: {
        ...refOf(server),
        isNew: false,
        on: server.on,
        setup,
        start: { on: startsWithChat, locked: !canSetStart },
      },
    });
  };
  const editor = form && (
    <EngineMcpServerForm
      // Another server is another form.
      key={JSON.stringify([form.key, form.start.name])}
      start={form.start}
      onSaved={(list) => {
        setChanged(list);
        setForm(null);
      }}
      onCancel={() => setForm(null)}
    />
  );

  return (
    <section aria-labelledby="engine-mcp-servers" className="flex flex-col gap-2">
      <SettingsHeading icon={Plug} id="engine-mcp-servers">
        {msg("connectors.engine_mcp.title")}
      </SettingsHeading>
      {policy && <ManagedNote policy={policy} />}
      {failed && servers.length === 0 ? (
        <InlineErrorRow
          message={msg("connectors.engine_mcp.failed")}
          action={
            <RetryIconButton
              label={msg("connectors.retry")}
              loading={refreshing}
              onClick={() => void reload()}
            />
          }
        />
      ) : (
        <>
          {servers.length === 0 && (
            <p className="text-xs text-muted-foreground">{msg("connectors.engine_mcp.empty")}</p>
          )}
          <RowList className="flex flex-col gap-2">
            {servers.map((server) => {
              const key = keyOf(server);
              const { name } = server;
              const state = stateOf(server);
              return (
                <RemovableRow key={key} className="rounded-lg border border-border/50 px-3 py-2.5">
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-2.5">
                      <ServerLogo picture={server.icon} />
                      <div className="flex min-w-0 flex-col gap-0.5">
                        <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                          <span dir="ltr" className="text-sm font-medium text-foreground">
                            {name}
                          </span>
                          <span className="text-[0.6875rem] text-muted-foreground">
                            <bdi>
                              {server.folder?.split(/[\\/]/).findLast(Boolean) ??
                                msg("connectors.engine_mcp.every_project")}
                            </bdi>
                          </span>
                          {state && (
                            <span className="inline-flex shrink-0 items-center gap-1 text-[0.6875rem] text-muted-foreground">
                              <span
                                aria-hidden="true"
                                className="size-2"
                                style={{ backgroundColor: state.color }}
                              />
                              {state.text}
                            </span>
                          )}
                        </span>
                        <span
                          dir="ltr"
                          className="min-w-0 break-all text-start font-mono text-xs text-muted-foreground"
                        >
                          {server.address}
                        </span>
                      </div>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
                      <PairedFields call="POST /local/engine/v1/mcp/startServerSignIn">
                        {server.on && server.canSignIn && (
                          <ConnectAction
                            first
                            name={name}
                            busy={busy === key}
                            onClick={() => void run(server, () => signIn(server))}
                          />
                        )}
                      </PairedFields>
                      <PairedFields call="POST /local/engine/v1/mcp/signOutServer">
                        {server.signIn === "signed_in" && (
                          <RowAction
                            label={formatMsg("connectors.local_mcp.sign_out", { name })}
                            disabled={busy !== null}
                            onClick={() =>
                              void run(server, async () => {
                                await engineCall("mcp", "signOutServer", refOf(server));
                                await reload();
                              })
                            }
                          >
                            <SignOut className="size-4 group-hover/btn:translate-x-0.5 rtl:-scale-x-100 rtl:group-hover/btn:-translate-x-0.5" />
                          </RowAction>
                        )}
                      </PairedFields>
                      <PairedFields call="POST /local/engine/v1/mcp/saveServer">
                        <RowAction
                          label={formatMsg("connectors.engine_mcp.edit", { name })}
                          disabled={busy !== null || !!policy}
                          onClick={() =>
                            void run(
                              server,
                              () => edit(server),
                              formatMsg("connectors.engine_mcp.edit_failed", { name }),
                            )
                          }
                        >
                          <PencilSimple className="size-4" />
                        </RowAction>
                      </PairedFields>
                      <PairedFields call="POST /local/engine/v1/mcp/removeServer">
                        <RowAction
                          label={formatMsg("connectors.local_mcp.remove", { name })}
                          disabled={busy !== null || !!policy}
                          onClick={() => setRemoving(server)}
                        >
                          <Trash className="size-4" />
                        </RowAction>
                      </PairedFields>
                      <PairedFields call="POST /local/engine/v1/mcp/setServer">
                        <Switch
                          checked={server.on}
                          disabled={busy !== null || !!policy}
                          onCheckedChange={(on) =>
                            void run(server, async () =>
                              setChanged(
                                await engineCall<readonly EngineMcpServer[]>("mcp", "setServer", {
                                  ...refOf(server),
                                  on,
                                }),
                              ),
                            )
                          }
                          aria-label={formatMsg("connectors.engine_mcp.use", { name })}
                          className="mx-1"
                        />
                      </PairedFields>
                    </div>
                  </div>
                  {form?.key === key && (
                    <div className="mt-2 border-t border-border/50 pt-2">{editor}</div>
                  )}
                  {signing?.key === key && server.on && (
                    <FinishSignIn
                      server={server}
                      url={signing.url}
                      onDone={() => reload()}
                      onCancel={() => setSigning(null)}
                    />
                  )}
                </RemovableRow>
              );
            })}
          </RowList>
          <PairedFields call="POST /local/engine/v1/mcp/setServerInFolder">
            <EngineMcpProjectSwitches
              servers={servers.filter(({ folder }) => folder === null)}
              disabled={busy !== null || !!policy}
              onChange={(server, folder, on) =>
                void run(server, async () =>
                  setChanged(
                    await engineCall<readonly EngineMcpServer[]>("mcp", "setServerInFolder", {
                      name: server.name,
                      folder,
                      on,
                    }),
                  ),
                )
              }
            />
          </PairedFields>
          {importing && (
            <EngineMcpImport
              onPick={(found) => {
                setImporting(false);
                add(found);
              }}
              onClose={() => setImporting(false)}
            />
          )}
          {form?.key === null ? (
            <div className="rounded-lg border border-border/50 px-3 py-2.5">{editor}</div>
          ) : (
            !policy && (
              <PairedFields call="POST /local/engine/v1/mcp/saveServer">
                <div className="flex flex-wrap gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    className={TOUCH_FIELD_SM}
                    onClick={() => add()}
                  >
                    <Plus className="size-4" aria-hidden="true" />
                    {msg("connectors.engine_mcp.add")}
                  </Button>
                  {!importing && (
                    <Button
                      variant="outline"
                      size="sm"
                      className={TOUCH_FIELD_SM}
                      onClick={() => setImporting(true)}
                    >
                      <DownloadSimple className="size-4" aria-hidden="true" />
                      {msg("connectors.engine_mcp.import")}
                    </Button>
                  )}
                </div>
              </PairedFields>
            )
          )}
        </>
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
        variant="danger"
        title={formatMsg("connectors.local_mcp.remove_title", { name: removing?.name ?? "" })}
        description={msg("connectors.engine_mcp.remove_body")}
        cancelLabel={msg("connectors.mcp.cancel")}
        confirmLabel={msg("connectors.local_mcp.remove_button")}
        onConfirm={() => {
          if (!removing) return;
          void run(removing, async () =>
            setChanged(
              await engineCall<readonly EngineMcpServer[]>("mcp", "removeServer", refOf(removing)),
            ),
          ).then(() => setRemoving(null));
        }}
        pending={busy !== null}
      />
    </section>
  );
}
