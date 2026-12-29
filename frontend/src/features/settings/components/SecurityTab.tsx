"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  Check,
  DeviceMobile,
  Fingerprint,
  PencilSimple,
  Plus,
  Shield,
  ShieldCheck,
  Trash,
  X,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { IconBone, IconButtonBone, TextBone } from "@/shared/ui/skeleton";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { CardRowsSkeleton } from "./CardRowsSkeleton";
import { QRCodeSVG } from "qrcode.react";
import { browserSupportsWebAuthn, startRegistration } from "@simplewebauthn/browser";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { SettingsRow } from "@/shared/ui/settings-row";
import { CopyButton } from "@/shared/ui/copy-button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg, formatMsg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import {
  ApiError,
  deletePasskey,
  disableTotp,
  enableTotp,
  getPasskeyRegistrationOptions,
  getSecurityStatus,
  registerPasskey,
  renamePasskey,
  setupTotp,
  type SecurityStatus,
  type TotpSetup,
} from "@/shared/lib/api";
import { FieldMessage, useFieldError } from "@/shared/ui/field-error";
import { TOUCH_FIELD, TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { cn } from "@/shared/lib/utils";
import { PairedPhonesSection, prefetchPairedPhones } from "@/features/desktop-link";
import { ConnectedAccounts } from "./ConnectedAccounts";
import { LoadingArea } from "@/shared/ui/loading-area";
import { PhoneControlSection } from "./PhoneControlSection";
import { LinkedMacsSection, prefetchLinkedMacs } from "./LinkedMacsSection";

/** Whether the server refused the typed authenticator or recovery code itself. */
function isWrongCode(err: unknown): boolean {
  return err instanceof ApiError && err.code === "accounts.invalid_second_factor";
}

/** Localize a security API failure: semantic backend codes when present. */
function describeError(err: unknown): string {
  return userErrorMessage(err, msg("settings.security.error"));
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString(getActiveIntlLocale(), {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

const SECURITY_KEY = "settings:security";
const readSecurity = timedRead(SECURITY_KEY, getSecurityStatus);

/** Start the security read before the tab opens, so the tab shows it at once. */
export function prefetchSecurity(): void {
  if (isLocalMode()) return;
  void prefetchResource(SECURITY_KEY, readSecurity).catch(() => undefined);
  prefetchLinkedMacs();
  prefetchPairedPhones();
}

/**
 * Settings → Security. The local user of the desktop app is a placeholder with no
 * sign-in of its own, so there the tab holds only phone control.
 */
export function SecurityTab() {
  return isLocalMode() ? <PhoneControlSection formatDate={formatDate} /> : <AccountSecurity />;
}

/** Authenticator-app two-factor enrollment and passkey management. */
function AccountSecurity() {
  const {
    data: status,
    failed: loadFailed,
    loading,
    reload: refresh,
  } = useCachedResource(SECURITY_KEY, readSecurity);
  const wait = useFirstLoadWait(SECURITY_KEY, !status && !loadFailed, loadFailed);
  const [totpSetup, setTotpSetup] = React.useState<TotpSetup | null>(null);
  const [totpCode, setTotpCode] = React.useState("");
  const [recoveryCodes, setRecoveryCodes] = React.useState<string[] | null>(null);
  const [disableOpen, setDisableOpen] = React.useState(false);
  const [disableCode, setDisableCode] = React.useState("");
  const totpError = useFieldError();
  const disableError = useFieldError();
  const passkeyRows = useSkeletonRows("settings:passkeys", 56, 1);
  useRememberedCount("settings:passkeys", status ? status.passkeys.length : null);
  const [passkeyOpen, setPasskeyOpen] = React.useState(false);
  const [passkeyName, setPasskeyName] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [deleting, setDeleting] = React.useState<string | null>(null);
  const [editingPasskey, setEditingPasskey] = React.useState<string | null>(null);
  const [editingPasskeyName, setEditingPasskeyName] = React.useState("");
  const [renaming, setRenaming] = React.useState<string | null>(null);
  const passkeysSupported = React.useMemo(() => browserSupportsWebAuthn(), []);

  async function beginTotpSetup() {
    setBusy(true);
    try {
      const setup = await setupTotp();
      setTotpCode("");
      totpError.clear();
      setRecoveryCodes(null);
      setTotpSetup(setup);
    } catch (err) {
      toast.error(describeError(err));
    } finally {
      setBusy(false);
    }
  }

  async function confirmTotp(e: React.FormEvent) {
    e.preventDefault();
    if (!totpCode.trim()) return;
    const isCurrent = totpError.begin();
    setBusy(true);
    try {
      const result = await enableTotp(totpCode.trim());
      setRecoveryCodes(result.recovery_codes);
      toast.success(msg("settings.security.totp_enabled_toast"));
      refresh();
    } catch (err) {
      if (isWrongCode(err) && isCurrent()) totpError.refuse(describeError(err));
      else toast.error(describeError(err));
    } finally {
      setBusy(false);
    }
  }

  async function confirmDisable(e: React.FormEvent) {
    e.preventDefault();
    if (!disableCode.trim()) return;
    const isCurrent = disableError.begin();
    setBusy(true);
    try {
      await disableTotp(disableCode.trim());
      toast.success(msg("settings.security.totp_disabled_toast"));
      setDisableOpen(false);
      setDisableCode("");
      refresh();
    } catch (err) {
      if (isWrongCode(err) && isCurrent()) disableError.refuse(describeError(err));
      else toast.error(describeError(err));
    } finally {
      setBusy(false);
    }
  }

  async function addPasskey(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const options = await getPasskeyRegistrationOptions();
      const credential = await startRegistration(
        options as unknown as Parameters<typeof startRegistration>[0],
      );
      await registerPasskey(credential, passkeyName.trim());
      toast.success(msg("settings.security.passkeys.added"));
      setPasskeyOpen(false);
      setPasskeyName("");
      refresh();
    } catch (err) {
      // Dismissing the platform prompt is a cancel, not an error.
      if ((err as Error)?.name !== "NotAllowedError") toast.error(describeError(err));
    } finally {
      setBusy(false);
    }
  }

  async function removePasskey(credentialId: string) {
    setDeleting(credentialId);
    try {
      await deletePasskey(credentialId);
      toast.success(msg("settings.security.passkeys.deleted"));
      refresh();
    } catch (err) {
      toast.error(describeError(err));
    } finally {
      setDeleting(null);
    }
  }

  function beginPasskeyRename(passkey: SecurityStatus["passkeys"][number]) {
    setEditingPasskey(passkey.credential_id);
    setEditingPasskeyName(passkey.nickname);
  }

  function cancelPasskeyRename() {
    setEditingPasskey(null);
    setEditingPasskeyName("");
  }

  async function savePasskeyRename(credentialId: string) {
    const nickname = editingPasskeyName.trim();
    if (!nickname) return;
    setRenaming(credentialId);
    try {
      await renamePasskey(credentialId, nickname);
      toast.success(msg("settings.security.passkeys.renamed"));
      if (editingPasskey === credentialId) cancelPasskeyRename();
      refresh();
    } catch (err) {
      toast.error(describeError(err));
    } finally {
      setRenaming(null);
    }
  }

  function closeTotpDialog() {
    setTotpSetup(null);
    setTotpCode("");
    setRecoveryCodes(null);
    refresh();
  }

  const loadError = loadFailed && (
    <InlineErrorRow
      message={msg("settings.security.load_failed")}
      className="items-center py-2"
      action={
        <RetryIconButton label={msg("settings.retry")} onClick={refresh} loading={loading} />
      }
    />
  );
  // The key keeps these sections, with the data they read, when the status comes.
  const sections = (
    <React.Fragment key="sections">
      <ConnectedAccounts
        identities={status ? (status.identities ?? []) : null}
        onChange={refresh}
      />
      <LinkedMacsSection formatDate={formatDate} />
      <PairedPhonesSection formatDate={formatDate} />
    </React.Fragment>
  );
  if (!status) {
    return (
      loadError || (
        <div className="space-y-1">
          <LoadingArea wait={wait}>
            <div className="space-y-1">
              <SkeletonStatus>
                <div className="space-y-1">
                  <SettingsRow
                    inline
                    icon={IconBone}
                    label={<TextBone>{msg("settings.security.totp.label")}</TextBone>}
                    description={<TextBone>{msg("settings.security.totp.description")}</TextBone>}
                  >
                    <IconButtonBone />
                  </SettingsRow>
                  <SettingsRow
                    inline
                    icon={IconBone}
                    label={<TextBone>{msg("settings.security.passkeys.label")}</TextBone>}
                    description={
                      <TextBone>
                        {passkeysSupported
                          ? msg("settings.security.passkeys.description")
                          : msg("settings.security.passkeys.unsupported")}
                      </TextBone>
                    }
                  >
                    <IconButtonBone />
                  </SettingsRow>
                </div>
              </SkeletonStatus>
              {passkeyRows > 0 && <CardRowsSkeleton rows={passkeyRows} buttons={2} stacked />}
            </div>
          </LoadingArea>
          {sections}
        </div>
      )
    );
  }

  return (
    <div className="space-y-1">
      {/* The rows stay under the error: they hold the open recovery codes dialog. */}
      {loadError}
      <SettingsRow
        inline
        icon={DeviceMobile}
        label={msg("settings.security.totp.label")}
        description={msg("settings.security.totp.description")}
      >
        {status.totp_enabled ? (
          <TooltipButton tooltip={msg("settings.security.disable")}>
            <Button
              variant="plain"
              size="icon-sm"
              onClick={() => {
                setDisableCode("");
                disableError.clear();
                setDisableOpen(true);
              }}
              className="text-destructive hover:text-destructive"
              aria-label={msg("settings.security.disable")}
            >
              <Shield className="size-3.5 group-hover/btn:scale-110" aria-hidden="true" />
            </Button>
          </TooltipButton>
        ) : (
          <TooltipButton tooltip={msg("settings.security.enable")}>
            <Button
              variant="plain"
              size="icon-sm"
              disabled={busy}
              onClick={() => void beginTotpSetup()}
              aria-label={msg("settings.security.enable")}
            >
              <ShieldCheck className="size-3.5 group-hover/btn:scale-110" aria-hidden="true" />
            </Button>
          </TooltipButton>
        )}
      </SettingsRow>

      <SettingsRow
        inline
        icon={Fingerprint}
        label={msg("settings.security.passkeys.label")}
        description={
          passkeysSupported
            ? msg("settings.security.passkeys.description")
            : msg("settings.security.passkeys.unsupported")
        }
      >
        <Button
          variant="plain"
          size="icon-sm"
          disabled={!passkeysSupported || busy}
          onClick={() => {
            setPasskeyName("");
            setPasskeyOpen(true);
          }}
          aria-label={msg("settings.security.passkeys.add")}
        >
          <Plus className="size-3.5" aria-hidden="true" />
        </Button>
      </SettingsRow>

      {status.passkeys.length > 0 && (
        <RowList className="flex flex-col gap-2.5 ps-7">
          {status.passkeys.map((passkey) => (
            <RemovableRow
              key={passkey.credential_id}
              className="flex flex-col items-stretch gap-3 rounded-lg border border-border/50 px-3 py-2.5 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="flex min-w-0 flex-1 flex-col items-start">
                {editingPasskey === passkey.credential_id ? (
                  <form
                    className="flex w-full min-w-0 flex-wrap items-center gap-1.5"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void savePasskeyRename(passkey.credential_id);
                    }}
                  >
                    <Input
                      value={editingPasskeyName}
                      onChange={(event) => setEditingPasskeyName(event.target.value)}
                      aria-label={msg("settings.security.passkeys.name_label")}
                      maxLength={64}
                      autoFocus
                      className={cn(TOUCH_FIELD_SM, "min-w-0 flex-1 text-sm")}
                    />
                    <Button
                      type="submit"
                      variant="ghost"
                      size="icon-sm"
                      aria-label={msg("settings.security.passkeys.rename_save")}
                      disabled={!editingPasskeyName.trim() || renaming === passkey.credential_id}
                      className="text-muted-foreground hover:text-foreground"
                    >
                      {renaming === passkey.credential_id ? (
                        <Spinner />
                      ) : (
                        <Check className="size-4" />
                      )}
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label={msg("settings.security.passkeys.rename_cancel")}
                      disabled={renaming === passkey.credential_id}
                      onClick={cancelPasskeyRename}
                      className="text-muted-foreground hover:text-foreground"
                    >
                      <X className="size-4" />
                    </Button>
                  </form>
                ) : (
                  <p
                    dir="auto"
                    title={passkey.nickname}
                    className="max-w-full truncate text-sm font-medium text-foreground"
                  >
                    {passkey.nickname}
                  </p>
                )}
                <p className="text-xs text-muted-foreground">
                  {formatMsg("settings.security.passkeys.created", {
                    date: formatDate(passkey.created_at),
                  })}
                  {" · "}
                  {passkey.last_used_at
                    ? formatMsg("settings.security.passkeys.last_used", {
                        date: formatDate(passkey.last_used_at),
                      })
                    : msg("settings.security.passkeys.never_used")}
                </p>
              </div>
              <div className="flex shrink-0 items-center justify-end gap-1">
                {editingPasskey !== passkey.credential_id && (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label={msg("settings.security.passkeys.rename")}
                    disabled={renaming !== null}
                    onClick={() => beginPasskeyRename(passkey)}
                    className="text-muted-foreground hover:text-foreground"
                  >
                    <PencilSimple className="size-4" />
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={msg("settings.security.passkeys.delete_aria")}
                  disabled={
                    deleting === passkey.credential_id || renaming === passkey.credential_id
                  }
                  onClick={() => void removePasskey(passkey.credential_id)}
                  className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                >
                  {deleting === passkey.credential_id ? <Spinner /> : <Trash className="size-4" />}
                </Button>
              </div>
            </RemovableRow>
          ))}
        </RowList>
      )}

      {sections}

      <Dialog open={totpSetup !== null} onOpenChange={(open) => !open && closeTotpDialog()}>
        <DialogContent
          data-settings-text-buttons
          className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
        >
          {recoveryCodes ? (
            <>
              <DialogHeader>
                <DialogTitle>{msg("settings.security.totp_dialog.recovery_title")}</DialogTitle>
                <DialogDescription>
                  {msg("settings.security.totp_dialog.recovery_hint")}
                </DialogDescription>
              </DialogHeader>
              <div
                className="grid grid-cols-2 gap-2 rounded-lg bg-accent/40 p-3 font-mono text-sm"
                dir="ltr"
              >
                {recoveryCodes.map((code) => (
                  <span key={code}>{code}</span>
                ))}
              </div>
              <div className="flex items-center justify-between">
                <CopyButton
                  text={recoveryCodes.join("\n")}
                  ariaLabel={msg("settings.security.copy_recovery_aria")}
                />
                <Button onClick={closeTotpDialog}>
                  {msg("settings.security.totp_dialog.done")}
                </Button>
              </div>
            </>
          ) : (
            totpSetup && (
              <>
                <DialogHeader>
                  <DialogTitle>{msg("settings.security.totp_dialog.title")}</DialogTitle>
                  <DialogDescription>{msg("settings.security.totp_dialog.scan")}</DialogDescription>
                </DialogHeader>
                <div className="flex flex-col items-center gap-3">
                  <div className="rounded-lg bg-white p-3">
                    <QRCodeSVG value={totpSetup.otpauth_url} size={168} />
                  </div>
                  <div
                    dir="ltr"
                    className="flex items-center gap-2 rounded-lg bg-muted/40 py-1 ps-3 pe-1"
                  >
                    {/* Groups of four are easy to type by hand. The gaps are margins, so a copy has no spaces. */}
                    <code className="-me-1.5 min-w-0 flex-1 font-mono text-xs text-balance text-foreground">
                      {totpSetup.secret.match(/.{1,4}/g)?.map((group, index) => (
                        <span key={index} className="me-1.5 inline-block">
                          {group}
                        </span>
                      ))}
                    </code>
                    <CopyButton
                      text={totpSetup.secret}
                      ariaLabel={msg("settings.security.copy_secret_aria")}
                      className="shrink-0"
                    />
                  </div>
                </div>
                <form onSubmit={confirmTotp} className="space-y-1">
                  <div>
                    <Label
                      htmlFor="totp-confirm-code"
                      className="mb-1.5 block text-xs font-medium text-muted-foreground"
                    >
                      {msg("settings.security.totp_dialog.code_label")}
                    </Label>
                    <Input
                      id="totp-confirm-code"
                      {...totpError.field}
                      value={totpCode}
                      onChange={(e) => {
                        setTotpCode(e.target.value);
                        totpError.clear();
                      }}
                      placeholder="123456"
                      autoFocus
                      autoComplete="one-time-code"
                      inputMode="numeric"
                      dir="ltr"
                      className={cn(TOUCH_FIELD, "text-left")}
                    />
                    <FieldMessage
                      id={totpError.messageId}
                      message={totpError.message}
                      className="mt-1"
                    />
                  </div>
                  <Button
                    type="submit"
                    disabled={busy || !totpCode.trim()}
                    className="w-full gap-2"
                  >
                    {busy && <Spinner />}
                    {msg("settings.security.totp_dialog.verify")}
                  </Button>
                </form>
              </>
            )
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={disableOpen} onOpenChange={setDisableOpen}>
        <DialogContent
          data-settings-text-buttons
          className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
        >
          <DialogHeader>
            <DialogTitle>{msg("settings.security.disable_dialog.title")}</DialogTitle>
            <DialogDescription>{msg("settings.security.disable_dialog.hint")}</DialogDescription>
          </DialogHeader>
          <form onSubmit={confirmDisable} className="space-y-1">
            <Input
              {...disableError.field}
              value={disableCode}
              onChange={(e) => {
                setDisableCode(e.target.value);
                disableError.clear();
              }}
              placeholder="123456"
              autoFocus
              autoComplete="one-time-code"
              dir="ltr"
              className={cn(TOUCH_FIELD, "text-left")}
              aria-label={msg("settings.security.totp_dialog.code_label")}
            />
            <FieldMessage id={disableError.messageId} message={disableError.message} />
            <Button
              type="submit"
              variant="destructive"
              disabled={busy || !disableCode.trim()}
              className="w-full gap-2"
            >
              {busy && <Spinner />}
              {msg("settings.security.disable")}
            </Button>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={passkeyOpen} onOpenChange={setPasskeyOpen}>
        <DialogContent
          data-settings-text-buttons
          className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
        >
          <DialogHeader>
            <DialogTitle>{msg("settings.security.passkeys.add")}</DialogTitle>
            <DialogDescription>{msg("settings.security.passkeys.description")}</DialogDescription>
          </DialogHeader>
          <form onSubmit={addPasskey} className="space-y-3">
            <div>
              <Label
                htmlFor="passkey-name"
                className="mb-1.5 block text-xs font-medium text-muted-foreground"
              >
                {msg("settings.security.passkeys.name_label")}
              </Label>
              <Input
                id="passkey-name"
                value={passkeyName}
                onChange={(e) => setPasskeyName(e.target.value)}
                placeholder={msg("settings.security.passkeys.name_placeholder")}
                autoFocus
                maxLength={64}
                className={TOUCH_FIELD}
              />
            </div>
            <Button type="submit" disabled={busy} className="w-full gap-2">
              {busy && <Spinner />}
              {msg("settings.security.passkeys.create")}
            </Button>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
