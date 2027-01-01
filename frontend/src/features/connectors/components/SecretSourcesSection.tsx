"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, EngineError, useEngineRead } from "@/features/local-engine";
import { ReferenceInput } from "@/features/local-engine/secret-place";
import type {
  SecretReference,
  SecretSource,
  SecretSourcesApi,
  SecretUse,
} from "@/features/local-engine/types";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { EmptyState } from "@/shared/ui/empty-state";
import { FieldMessage } from "@/shared/ui/field-error";
import { CheckCircle, Key, PencilSimple, Plus, Trash } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { IconAction } from "@/shared/ui/repo-item";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { Skeleton } from "@/shared/ui/skeleton";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { PairedFields } from "@/shared/ui/paired-may";

type Sources = Awaited<ReturnType<SecretSourcesApi["list"]>>;

const LIST_KEY = "settings:secret-sources";
const readSources = timedRead(LIST_KEY, () => engineCall<Sources>("secretSources", "list"));

const NAME_MAX = 64;

/** Adds a 1Password account as a source, or changes one. No token is part of it. */
function SourceDialog({
  source,
  onClose,
  onSaved,
}: {
  /** Null: a new one. */
  source: SecretSource | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const id = React.useId();
  const [name, setName] = React.useState(source?.name ?? "");
  const [account, setAccount] = React.useState(source?.account ?? "");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const ready = name.trim() !== "" && account.trim() !== "";
  const submit = async () => {
    if (busy || !ready) return;
    setBusy(true);
    setError(null);
    try {
      await engineCall("secretSources", "save", {
        ...(source && { id: source.id }),
        name: name.trim(),
        account: account.trim(),
      });
      onSaved();
    } catch (failure) {
      const reason = failure instanceof EngineError ? failure.reason : undefined;
      setError(
        reason === "name" || reason === "account" || reason === "taken"
          ? msg(`secret_sources.wrong_${reason}`)
          : msg("settings.upkeep.save_failed"),
      );
      setBusy(false);
    }
  };
  const field = {
    disabled: busy,
    autoComplete: "off",
    spellCheck: false,
    className: TOUCH_FIELD_SM,
  } as const;
  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogTitleRow
          title={msg(source ? "secret_sources.edit" : "secret_sources.add")}
          description={msg("secret_sources.dialog_description")}
        />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-name`} className="text-xs">
              {msg("secret_sources.name")}
            </Label>
            <Input
              {...field}
              id={`${id}-name`}
              dir="auto"
              maxLength={NAME_MAX}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-account`} className="text-xs">
              {msg("secret_sources.account")}
            </Label>
            <Input
              {...field}
              id={`${id}-account`}
              dir="ltr"
              placeholder="my-team.1password.com"
              aria-describedby={`${id}-account-hint`}
              value={account}
              onChange={(event) => setAccount(event.target.value)}
            />
            <p id={`${id}-account-hint`} className="text-xs text-muted-foreground">
              {msg("secret_sources.account_hint")}
            </p>
          </div>
          <FieldMessage id={`${id}-error`} message={error} />
          <KeyFormActions
            submitLabel={msg(source ? "project_actions.save" : "connectors.local_mcp.add_button")}
            submitIcon={
              source ? (
                <CheckCircle className="size-4" aria-hidden="true" />
              ) : (
                <Plus className="size-4" aria-hidden="true" />
              )
            }
            busy={busy}
            busyName="secret-source-save"
            disabled={busy || !ready}
            onSubmit={() => void submit()}
            onCancel={() => !busy && onClose()}
          />
        </form>
      </DialogContent>
    </Dialog>
  );
}

function TestDialog({ source, onClose }: { source: SecretSource; onClose: () => void }) {
  const [place, setPlace] = React.useState<SecretReference>({ provider: source.id, reference: "" });
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogTitleRow
          title={formatMsg("secret_sources.test_title", { name: source.name })}
          description={msg("secret_sources.test_description")}
        />
        <ReferenceInput value={place} onChange={setPlace} />
      </DialogContent>
    </Dialog>
  );
}

const placeOf = ({ area, owner, field }: SecretUse) =>
  `${msg(`secret_sources.area_${area}`)}: ${owner} · ${field}`;

function RemoveDialog({
  source,
  onClose,
  onRemoved,
}: {
  source: SecretSource;
  onClose: () => void;
  onRemoved: () => void;
}) {
  const [busy, setBusy] = React.useState(false);
  const remove = async () => {
    setBusy(true);
    try {
      await engineCall("secretSources", "remove", source.id);
      onRemoved();
    } catch {
      toast.error(msg("secret_sources.remove_failed"));
      setBusy(false);
    }
  };
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      variant="danger"
      pending={busy}
      pendingName="secret-source-remove"
      title={formatMsg("secret_sources.remove_title", { name: source.name })}
      description={msg(
        source.uses.length ? "secret_sources.remove_used" : "secret_sources.remove_unused",
      )}
      confirmLabel={msg("secret_sources.remove")}
      cancelLabel={msg("settings.keys.cancel")}
      onConfirm={() => void remove()}
    >
      {source.uses.length > 0 && (
        <ul className="flex max-h-48 list-disc flex-col gap-1 overflow-y-auto ps-5 text-sm">
          {source.uses.map((use) => (
            <li key={`${use.area}:${use.owner}:${use.field}`} className="break-words">
              <bdi>{placeOf(use)}</bdi>
            </li>
          ))}
        </ul>
      )}
    </ConfirmDialog>
  );
}

/** How `op` signs in. The engine reads it from its own file, so this screen can only say what to write there. */
function SignInState({ signIn, environmentFile }: Sources) {
  return (
    <div className="flex flex-col gap-2 text-xs text-pretty text-muted-foreground">
      {signIn === "both" ? (
        <InlineWarningRow message={msg("secret_sources.sign_in_both")} />
      ) : (
        <p>{msg(`secret_sources.sign_in_${signIn === "service-account" ? "account" : (signIn ?? "none")}`)}</p>
      )}
      {signIn !== "service-account" && signIn !== "connect" && environmentFile && (
        <>
          <code dir="ltr" className="break-all text-foreground">
            {environmentFile}
          </code>
          <p>{msg("secret_sources.sign_in_steps")}</p>
          <pre
            dir="ltr"
            className="overflow-x-auto rounded-md border border-border/50 bg-muted/40 p-2 font-mono text-foreground"
          >
            {"OP_SERVICE_ACCOUNT_TOKEN=…\n\nOP_CONNECT_HOST=…\nOP_CONNECT_TOKEN=…"}
          </pre>
        </>
      )}
      <InlineWarningRow message={msg("secret_sources.agents_can_read")} />
    </div>
  );
}

/** Settings → Secrets on the Mac app: the 1Password accounts that settings and chats can read a secret from. */
export function SecretSourcesSection() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(readSources);
  const wait = useFirstLoadWait(LIST_KEY, shown && !data && !failed, failed);
  const [dialog, setDialog] = React.useState<{
    kind: "edit" | "test" | "remove";
    source: SecretSource | null;
  } | null>(null);
  if (!shown) return null;
  const close = () => setDialog(null);
  const done = () => {
    close();
    void reload();
  };
  const add = () => setDialog({ kind: "edit", source: null });
  return (
    <section data-setup="secret-sources" className="mt-6 flex flex-col gap-2.5">
      <div className="flex min-h-8 items-center justify-between gap-2">
        <SettingsHeading icon={Key}>{msg("secret_sources.title")}</SettingsHeading>
        <PairedFields call="POST /local/engine/v1/secretSources/save">
          {data && data.sources.length > 0 && (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="text-muted-foreground hover:text-foreground"
              onClick={add}
              aria-label={msg("secret_sources.add")}
            >
              <Plus aria-hidden="true" />
            </Button>
          )}
        </PairedFields>
      </div>
      <p className="text-xs text-pretty text-muted-foreground">{msg("secret_sources.hint")}</p>
      {failed && (
        <InlineErrorRow
          message={msg("secret_sources.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton
              label={msg("settings.retry")}
              onClick={() => void reload()}
              loading={refreshing}
            />
          }
        />
      )}
      {!data ? (
        !failed && (
          <LoadingArea wait={wait}>
            <div aria-hidden className="rounded-lg border border-border/50 px-3 py-2">
              <Skeleton width="40%" height={14} containerClassName="flex h-5 items-center" />
              <Skeleton width="65%" height={12} containerClassName="flex h-4 items-center" />
            </div>
          </LoadingArea>
        )
      ) : data.sources.length === 0 ? (
        <PairedFields call="POST /local/engine/v1/secretSources/save">
          <EmptyState
            icon={Key}
            iconWrap="tile"
            title={msg("secret_sources.empty")}
            description={msg("secret_sources.empty_description")}
            action={{ label: msg("secret_sources.add"), onClick: add, icon: Plus }}
          />
        </PairedFields>
      ) : (
        <>
          <PairedFields call="POST /local/engine/v1/secretSources/remove">
            <ul className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
              {data.sources.map((source) => (
                <li key={source.id} className="flex items-center justify-between gap-3 px-3 py-2">
                  <div className="flex min-w-0 flex-col">
                    <bdi className="truncate text-sm">{source.name}</bdi>
                    <span className="text-xs break-words text-muted-foreground">
                      {source.account === null ? (
                        msg("secret_sources.unknown_kind")
                      ) : (
                        <>
                          <bdi>{source.account}</bdi>
                          {" · "}
                          {source.uses.length
                            ? formatMsg("secret_sources.used", { count: source.uses.length })
                            : msg("secret_sources.not_used")}
                        </>
                      )}
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center">
                    {source.account !== null && (
                      <>
                        <IconAction
                          label={formatMsg("secret_sources.test_name", { name: source.name })}
                          icon={CheckCircle}
                          onClick={() => setDialog({ kind: "test", source })}
                        />
                        <PairedFields call="POST /local/engine/v1/secretSources/save">
                          <IconAction
                            label={formatMsg("secret_sources.edit_name", { name: source.name })}
                            icon={PencilSimple}
                            onClick={() => setDialog({ kind: "edit", source })}
                          />
                        </PairedFields>
                      </>
                    )}
                    <IconAction
                      label={formatMsg("secret_sources.remove_name", { name: source.name })}
                      icon={Trash}
                      onClick={() => setDialog({ kind: "remove", source })}
                    />
                  </div>
                </li>
              ))}
            </ul>
          </PairedFields>
          <SignInState {...data} />
        </>
      )}
      {dialog?.kind === "edit" && (
        <SourceDialog source={dialog.source} onClose={close} onSaved={done} />
      )}
      {dialog?.kind === "test" && dialog.source && (
        <TestDialog source={dialog.source} onClose={close} />
      )}
      {dialog?.kind === "remove" && dialog.source && (
        <RemoveDialog source={dialog.source} onClose={close} onRemoved={done} />
      )}
    </section>
  );
}
