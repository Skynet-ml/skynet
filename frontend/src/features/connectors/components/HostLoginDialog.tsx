"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, EngineError } from "@/features/local-engine";
import { isReference, SecretPlace } from "@/features/local-engine/secret-place";
import type {
  AppSignInFailure,
  AppSignInState,
  HostLogin,
  HostLoginField,
  SecretReference,
  SourceControlApi,
  SourceControlHost,
} from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { CopyButton } from "@/shared/ui/copy-button";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { FieldMessage } from "@/shared/ui/field-error";
import { ArrowSquareOut, GithubLogo, Trash } from "@/shared/ui/icons";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { PairedFields } from "@/shared/ui/paired-may";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { IconAction } from "@/shared/ui/repo-item";
import { BusyLabel } from "@/shared/ui/spinner";

type Code = Awaited<ReturnType<SourceControlApi["startAppSignIn"]>>;

const TOKEN_MAX = 16_384;
const POLL_MS = 2_000;
const APPS_PAGE = "https://github.com/settings/apps/authorizations";
const BITBUCKET_TOKENS = "https://id.atlassian.com/manage-profile/security/api-tokens";

/** The names of the fixed fields. A field that a newer engine adds shows its key. */
const FIELD_NAMES = {
  accessToken: "host_login.field_access_token",
  apiToken: "host_login.field_api_token",
  email: "host_login.field_email",
  serverUrl: "host_login.field_server",
  token: "host_login.field_token",
} as const;
const nameOf = (key: string) =>
  Object.hasOwn(FIELD_NAMES, key) ? msg(FIELD_NAMES[key as keyof typeof FIELD_NAMES]) : key;

/** A host as the engine keeps it. A person can paste the address of the web page. */
const hostOf = (typed: string) =>
  typed
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, "")
    .replace(/\/.*$/, "");

function PageLink({ url, children }: { url: string; children: React.ReactNode }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 self-start text-xs underline underline-offset-2"
    >
      {children}
      <ArrowSquareOut className="size-3 rtl:-scale-x-100" aria-hidden="true" />
    </a>
  );
}

/** One token or text of the login: what is saved, a new value, and Save. */
function LoginForm({
  kind,
  field,
  saved,
  secret,
  text,
  reference,
  label,
  children,
  onSaved,
}: {
  kind: string;
  /** Null: not known yet, so nothing can be saved. */
  field: string | null;
  saved: boolean;
  secret: boolean;
  text: string | null;
  reference: SecretReference | null;
  label: string;
  /** Between the label and the input. */
  children?: React.ReactNode;
  onSaved: () => Promise<unknown>;
}) {
  const id = React.useId();
  const [typed, setTyped] = React.useState(text ?? "");
  const [place, setPlace] = React.useState<SecretReference | null>(reference);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const value = place ?? typed.trim();
  const ready = field !== null && (place ? isReference(place) : value !== "" && value !== text);
  const send = async (next: string | SecretReference | null) => {
    if (busy || field === null) return;
    setBusy(true);
    setError(null);
    try {
      await engineCall("sourceControl", "saveLogin", { kind, field, value: next });
      // A secret does not stay in the page after it is saved.
      if (secret || next === null) setTyped("");
      if (next === null) setPlace(null);
      await onSaved();
    } catch (failure) {
      const wrong = failure instanceof EngineError && failure.code === "invalid";
      setError(msg(wrong ? "host_login.invalid" : "settings.upkeep.save_failed"));
    } finally {
      setBusy(false);
    }
  };
  const input = (
    <Input
      id={id}
      type={secret ? "password" : "text"}
      dir="ltr"
      autoComplete={secret ? "new-password" : "off"}
      spellCheck={false}
      maxLength={TOKEN_MAX}
      disabled={busy}
      value={typed}
      placeholder={secret && saved ? msg("host_login.saved") : undefined}
      aria-describedby={error ? `${id}-error` : undefined}
      onChange={(event) => {
        setTyped(event.target.value);
        setError(null);
      }}
      className={secret ? "font-mono" : undefined}
    />
  );
  return (
    <form
      autoComplete="off"
      className="flex flex-col gap-1.5"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) void send(value);
      }}
    >
      <Label htmlFor={id} className="text-xs">
        {label}
      </Label>
      {children}
      {secret ? (
        <SecretPlace value={place} onChange={setPlace} disabled={busy}>
          {input}
        </SecretPlace>
      ) : (
        input
      )}
      <FieldMessage id={`${id}-error`} message={error} />
      <div className="flex justify-end gap-2">
        {saved && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={busy}
            aria-label={formatMsg("host_login.remove", { name: label })}
            onClick={() => void send(null)}
          >
            {msg("host_login.remove_short")}
          </Button>
        )}
        <Button
          type="submit"
          size="sm"
          disabled={busy || !ready}
          aria-label={formatMsg("host_login.save", { name: label })}
        >
          <BusyLabel busy={busy} name="host-login-save">
            {msg("project_actions.save")}
          </BusyLabel>
        </Button>
      </div>
    </form>
  );
}

/** One token for each host: the saved hosts, and a form for a new one. */
function HostTokens({
  kind,
  fields,
  perHost,
  onSaved,
}: {
  kind: string;
  fields: readonly HostLoginField[];
  perHost: NonNullable<HostLogin["perHost"]>;
  onSaved: () => Promise<unknown>;
}) {
  const id = React.useId();
  const [address, setAddress] = React.useState(perHost.defaultHost);
  const [removing, setRemoving] = React.useState<string | null>(null);
  const host = hostOf(address);
  const saved = fields.filter((field) => field.saved);
  const remove = async (field: string) => {
    setRemoving(field);
    try {
      await engineCall("sourceControl", "saveLogin", { kind, field, value: null });
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
    }
    await onSaved();
    setRemoving(null);
  };
  return (
    <div className="flex flex-col gap-3">
      {saved.length > 0 && (
        <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
          {saved.map((field) => (
            <li key={field.key} className="flex items-center justify-between gap-3 px-3 py-2">
              <div className="flex min-w-0 flex-col">
                <bdi className="truncate text-sm">{field.key}</bdi>
                <span className="truncate text-xs text-muted-foreground">
                  {field.reference ? (
                    <bdi>{field.reference.reference}</bdi>
                  ) : (
                    msg("host_login.token_saved")
                  )}
                </span>
              </div>
              <IconAction
                label={formatMsg("host_login.remove", { name: field.key })}
                icon={Trash}
                disabled={removing !== null}
                onClick={() => void remove(field.key)}
              />
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-host`} className="text-xs">
          {msg("host_login.host")}
        </Label>
        <Input
          id={`${id}-host`}
          dir="ltr"
          autoComplete="off"
          spellCheck={false}
          placeholder={perHost.defaultHost}
          value={address}
          onChange={(event) => setAddress(event.target.value)}
        />
      </div>
      <LoginForm
        kind={kind}
        field={host || null}
        saved={false}
        secret
        text={null}
        reference={null}
        label={msg("host_login.field_token")}
        onSaved={onSaved}
      >
        {host && (
          <PageLink url={perHost.newTokenUrl.replaceAll("{host}", host)}>
            {msg("host_login.new_token")}
          </PageLink>
        )}
      </LoginForm>
      <p className="text-xs text-pretty text-muted-foreground">
        {formatMsg("host_login.token_first", {
          variable: perHost.variable,
          program: perHost.program,
        })}
      </p>
    </div>
  );
}

/** Signs in through the GitHub App: the user types a code on the page of the service. */
function AppSignIn({
  kind,
  app,
  tokenSaved,
  onSaved,
}: {
  kind: string;
  app: NonNullable<HostLogin["app"]>;
  /** A saved token of the same host wins over the app. */
  tokenSaved: boolean;
  onSaved: () => Promise<unknown>;
}) {
  const { host, signedIn } = app;
  const [code, setCode] = React.useState<Code | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<AppSignInFailure | null>(null);
  const saved = React.useRef(onSaved);
  React.useEffect(() => {
    saved.current = onSaved;
  });
  const gone = React.useRef(false);
  React.useEffect(() => {
    gone.current = false;
    return () => {
      gone.current = true;
    };
  }, []);

  React.useEffect(() => {
    if (!code) return;
    let ended = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ask = async () => {
      let state: AppSignInState = { status: "waiting" };
      try {
        state = await engineCall<AppSignInState>("sourceControl", "appSignInState", { kind, host });
      } catch {
        // The engine still waits for the service, so the next turn asks again.
      }
      if (ended) return;
      if (state.status === "waiting") {
        timer = setTimeout(() => void ask(), POLL_MS);
        return;
      }
      ended = true;
      if (state.status === "failed") setFailure(state.reason);
      else await saved.current();
      setCode(null);
    };
    timer = setTimeout(() => void ask(), POLL_MS);
    return () => {
      clearTimeout(timer);
      // The user closed the dialog or pressed Cancel.
      if (!ended)
        void engineCall("sourceControl", "cancelAppSignIn", { kind, host }).catch(() => undefined);
      ended = true;
    };
  }, [code, kind, host]);

  const start = async () => {
    setBusy(true);
    setFailure(null);
    try {
      const next = await engineCall<Code>("sourceControl", "startAppSignIn", { kind, host });
      if (gone.current)
        void engineCall("sourceControl", "cancelAppSignIn", { kind, host }).catch(() => undefined);
      else setCode(next);
    } catch {
      setFailure("not-started");
    }
    setBusy(false);
  };
  const signOut = async () => {
    setBusy(true);
    try {
      await engineCall("sourceControl", "appSignOut", { kind, host });
    } catch {
      toast.error(msg("host_login.sign_out_failed"));
    }
    await onSaved();
    setBusy(false);
  };

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border/50 p-3">
      {code ? (
        <>
          <p className="text-sm">{msg("host_login.app_type_code")}</p>
          <div className="flex items-center gap-2">
            <code dir="ltr" className="font-mono text-lg font-semibold tracking-wider">
              {code.code}
            </code>
            <CopyButton
              text={code.code}
              ariaLabel={msg("host_login.app_copy")}
              onCopyError={() => toast.error(msg("clipboard.copy_failed"))}
              size="icon-sm"
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" asChild>
              <a href={code.url} target="_blank" rel="noopener noreferrer">
                {msg("host_login.app_open")}
                <ArrowSquareOut className="rtl:-scale-x-100" aria-hidden="true" />
              </a>
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setCode(null)}>
              {msg("settings.keys.cancel")}
            </Button>
          </div>
          <p role="status" className="text-xs text-muted-foreground">
            {formatMsg("host_login.app_waiting", {
              time: new Intl.DateTimeFormat(getActiveIntlLocale(), { timeStyle: "short" }).format(
                code.expiresAt,
              ),
            })}
          </p>
        </>
      ) : signedIn ? (
        <>
          <div className="flex items-center justify-between gap-3">
            <p className="text-sm">{formatMsg("host_login.app_signed_in", { host })}</p>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void signOut()}
            >
              {msg("host_login.app_sign_out")}
            </Button>
          </div>
          {tokenSaved && <InlineWarningRow message={msg("host_login.app_token_wins")} />}
          <PageLink url={APPS_PAGE}>{msg("host_login.app_manage")}</PageLink>
        </>
      ) : (
        <>
          <Button
            type="button"
            size="sm"
            className="self-start"
            disabled={busy}
            onClick={() => void start()}
          >
            <GithubLogo aria-hidden="true" />
            <BusyLabel busy={busy} name="host-login-app">
              {msg("host_login.app_sign_in")}
            </BusyLabel>
          </Button>
          <p className="text-xs text-pretty text-muted-foreground">{msg("host_login.app_hint")}</p>
        </>
      )}
      {failure && failure !== "cancelled" && (
        <p role="alert" className="text-xs text-destructive">
          {msg(
            failure === "denied" || failure === "expired"
              ? `host_login.app_${failure}`
              : "host_login.app_failed",
          )}
        </p>
      )}
    </div>
  );
}

/** How the user signs in to one Git service inside the app. The engine never sends a saved token back. */
export function HostLoginDialog({
  host,
  login,
  onClose,
  onSaved,
}: {
  host: SourceControlHost;
  login: HostLogin;
  onClose: () => void;
  onSaved: () => Promise<unknown>;
}) {
  const { app, perHost, fields } = login;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-lg">
        <DialogTitleRow
          title={formatMsg("host_login.title", { service: host.label })}
          description={msg("host_login.description")}
        />
        {app && (
          <AppSignIn
            kind={host.kind}
            app={app}
            tokenSaved={fields.some(({ key, saved }) => saved && key === app.host)}
            onSaved={onSaved}
          />
        )}
        <PairedFields call="POST /local/engine/v1/sourceControl/saveLogin">
          {perHost ? (
            <HostTokens kind={host.kind} fields={fields} perHost={perHost} onSaved={onSaved} />
          ) : (
            fields.map((field) => (
              <LoginForm
                // A new key after a save or a removal shows what is saved now.
                key={`${field.key}:${field.saved}:${field.text ?? field.reference?.reference ?? ""}`}
                kind={host.kind}
                field={field.key}
                saved={field.saved}
                secret={field.secret}
                text={field.text}
                reference={field.reference}
                label={nameOf(field.key)}
                onSaved={onSaved}
              >
                {field.key === "apiToken" && host.kind === "bitbucket" && (
                  <PageLink url={BITBUCKET_TOKENS}>{msg("host_login.new_token")}</PageLink>
                )}
              </LoginForm>
            ))
          )}
        </PairedFields>
      </DialogContent>
    </Dialog>
  );
}
