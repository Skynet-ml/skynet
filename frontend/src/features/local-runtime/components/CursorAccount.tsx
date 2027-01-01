"use client";

/* Cursor's own account of the local engine. Cursor has no CLI on this computer, so it has no row in the list. */

import * as React from "react";
import {
  type EngineSession,
  EngineError,
  engineCall,
  openEngineSession,
  useEngineRead,
} from "@/features/local-engine";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { formatMsg, msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";
import { PairedFields } from "@/shared/ui/paired-may";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import type { EngineAccountInfo } from "../lib/engine-accounts";
import { CURSOR } from "../lib/local-models";

/** The engine asks Cursor in the background after a change. */
const CHECK_MS = 5_000;

type SignInStep = { type: string; url?: string };

const isWebPage = (url: string) => /^https?:\/\//i.test(url);

async function readCursor() {
  const accounts = await engineCall<EngineAccountInfo[]>("providers", "list");
  const account = accounts.find((each) => each.account === CURSOR);
  if (!account?.cursor) return null;
  const models =
    account.signIn === "signed_in"
      ? await engineCall<Array<{ name: string }>>("models", "list", CURSOR).catch(() => null)
      : null;
  return { account, cursor: account.cursor, models: models?.map(({ name }) => name) ?? [] };
}

/** The sign-in, the models and the sign-out of Cursor. Shows nothing without the engine. */
export function CursorAccount() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readCursor, CHECK_MS);
  const id = React.useId();
  const [key, setKey] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [page, setPage] = React.useState<string | null>(null);
  const [waiting, setWaiting] = React.useState(false);
  const session = React.useRef<EngineSession | null>(null);
  React.useEffect(() => () => session.current?.detach(), []);
  // The model lists of the app wait for this event.
  const signedIn = data?.account.signIn === "signed_in";
  const models = data?.models.join("\n") ?? "";
  const last = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (!data) return;
    const now = `${signedIn}\n${models}`;
    if (last.current !== null && last.current !== now) window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
    last.current = now;
  }, [data, signedIn, models]);

  if (!shown) return null;
  if (!data) {
    if (!failed) return null;
    return (
      <InlineErrorRow
        message={msg("local_providers.cursor.load_failed")}
        action={
          <Button type="button" variant="outline" size="xs" disabled={refreshing} onClick={() => void reload()}>
            {msg("local_providers.retry")}
          </Button>
        }
      />
    );
  }
  const { account, cursor } = data;

  const run = async (change: () => Promise<unknown>, failure: string) => {
    setBusy(true);
    setError(null);
    try {
      await change();
      setKey("");
      await reload();
    } catch (caught) {
      setError(caught instanceof EngineError && caught.code === "invalid" ? msg("local_providers.cursor.bad_key") : failure);
    } finally {
      setBusy(false);
    }
  };
  const endSignIn = () => {
    session.current = null;
    setWaiting(false);
    setPage(null);
  };
  const signIn = () => {
    setError(null);
    setWaiting(true);
    const opened = openEngineSession<SignInStep>("providers", "signIn", [CURSOR], (event) => {
      // A sign-in that the user cancelled can still answer.
      if (session.current !== opened) return;
      if (event.type === "value" && event.value.type === "browser") return setPage(event.value.url ?? null);
      const wrong = event.type === "end" ? event.error !== null : event.value.type === "failed";
      if (event.type !== "end" && !wrong && event.value.type !== "done") return;
      endSignIn();
      if (wrong) setError(msg("local_providers.cursor.sign_in_failed"));
      void reload();
    });
    session.current = opened;
  };
  const cancel = () => {
    const opened = session.current;
    endSignIn();
    void opened?.cancel().catch(() => {});
  };

  return (
    <section
      aria-labelledby={`${id}-title`}
      className="flex flex-col gap-3 rounded-lg border border-border/60 p-3 text-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={`${id}-title`} className="font-medium">
          {runCliLabel(CURSOR)}
        </h3>
        <span role="status" className="text-xs text-muted-foreground">
          {signedIn
            ? account.email
              ? formatMsg("local_providers.cursor.signed_in_as", { email: `⁨${account.email}⁩` })
              : msg("local_providers.cursor.signed_in")
            : msg(
                account.signIn === "unknown" && cursor.usesKey
                  ? "local_providers.cursor.checking"
                  : "local_providers.cursor.signed_out",
              )}
        </span>
      </div>
      {cursor.sdkMissing && (
        <p className="text-xs text-muted-foreground">{msg("local_providers.cursor.no_sdk")}</p>
      )}
      {cursor.usesKey && account.signIn === "signed_out" && (
        <InlineErrorRow message={msg("local_providers.cursor.key_refused")} />
      )}
      {data.models.length > 0 && (
        <p className="break-words text-xs text-muted-foreground">
          {formatMsg("local_providers.cursor.models", { models: `⁨${data.models.join(", ")}⁩` })}
        </p>
      )}
      <PairedFields call="POST /local/engine/v1/providers/setApiKey">
        {cursor.usesKey || signedIn ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="self-start"
            disabled={busy}
            onClick={() =>
              void run(() => engineCall("providers", "signOut", CURSOR), msg("local_providers.cursor.sign_out_failed"))
            }
          >
            <BusyLabel busy={busy} name="cursor-account">
              {msg(cursor.usesKey ? "local_providers.cursor.remove_key" : "local_providers.cursor.sign_out")}
            </BusyLabel>
          </Button>
        ) : waiting ? (
          <div className="flex flex-col gap-2 text-xs text-muted-foreground">
            <div className="flex flex-wrap items-center gap-2">
              <Spinner name="cursor-sign-in" idle={null} />
              <span className="min-w-0 flex-1">{msg("local_providers.cursor.waiting")}</span>
              {page && isWebPage(page) && (
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => window.open(page, "_blank", "noopener,noreferrer")}
                >
                  {msg("local_providers.address.open")}
                </Button>
              )}
              <Button type="button" variant="ghost" size="xs" onClick={cancel}>
                {msg("shared.agent.cancel")}
              </Button>
            </div>
            {page && (
              <p dir="ltr" className="break-all text-start font-mono">
                {page}
              </p>
            )}
          </div>
        ) : (
          <>
            <form
              className="flex flex-col gap-1.5"
              onSubmit={(event) => {
                event.preventDefault();
                if (!busy && key.trim())
                  void run(
                    () => engineCall("providers", "setApiKey", CURSOR, key.trim()),
                    msg("local_providers.cursor.save_failed"),
                  );
              }}
            >
              <Label htmlFor={`${id}-key`}>{msg("local_providers.cursor.key")}</Label>
              <div className="flex flex-wrap gap-2">
                <Input
                  id={`${id}-key`}
                  type="password"
                  dir="ltr"
                  autoComplete="off"
                  spellCheck={false}
                  className="min-w-0 flex-1 font-mono"
                  aria-describedby={`${id}-help`}
                  value={key}
                  disabled={busy}
                  onChange={(event) => setKey(event.target.value)}
                />
                <Button type="submit" size="sm" disabled={busy || !key.trim()}>
                  <BusyLabel busy={busy} name="cursor-account">{msg("local_providers.cursor.save_key")}</BusyLabel>
                </Button>
              </div>
              <p id={`${id}-help`} className="text-xs text-muted-foreground">
                {msg("local_providers.cursor.key_help")}
              </p>
            </form>
            {!cursor.sdkMissing && (
              <Button type="button" variant="outline" size="sm" className="self-start" disabled={busy} onClick={signIn}>
                {msg("local_providers.cursor.browser")}
              </Button>
            )}
          </>
        )}
      </PairedFields>
      {error && <InlineErrorRow message={error} />}
    </section>
  );
}
