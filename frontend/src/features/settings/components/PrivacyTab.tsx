"use client";

import { clearAllDrafts } from "@/shared/lib/composer-draft-storage";
import { endSession } from "@/shared/lib/end-session";
import { useWait } from "@/shared/hooks/use-wait";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import * as React from "react";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";
import { Popover as PopoverPrimitive } from "radix-ui";
import {
  At,
  BracketsCurly,
  ChartBar,
  Database,
  DownloadSimple,
  Eraser,
  Feather,
  FileCsv,
  Globe,
  Lock,
  Package,
  ShieldCheck,
  Stack,
  Table,
  Trash,
  User,
  type Icon,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";

import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { userErrorMessage } from "@/shared/lib/user-error";
import {
  deleteAccount,
  type AccountExportFormat,
  getModelPrivacy,
  invalidateCache,
  updateModelPrivacy,
} from "@/shared/lib/api";
import type { ModelDataPolicy } from "@/shared/types/api";
import { isTelemetryOptedOut, setTelemetryOptOut } from "@/shared/lib/telemetry/client";
import { SETTINGS_DESCRIPTION_CLASS, SettingsRow } from "@/shared/ui/settings-row";
import { CopyButton } from "@/shared/ui/copy-button";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { Segmented, type SegmentedOption } from "@/shared/ui/segmented";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import { Separator } from "@/shared/ui/primitives/separator";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import { SETUP_SETTING_EVENT, type SetupSettingDetail } from "@/features/experience";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { BroadcastModeRow } from "@/features/broadcast-mode";
import { ManagedRow } from "@/features/managed-policy";
import { TelemetryRow } from "@/features/telemetry";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useLinkedAccount } from "@/shared/hooks/use-linked-account";
import { hostedFeaturesAvailable } from "@/shared/lib/hosted-features";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useAccountExport } from "../hooks/use-account-export";
import { accountDeletionConfirmed } from "../lib/account-delete-confirmation";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { LoadingArea } from "@/shared/ui/loading-area";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";

/** Localize a data-action failure: semantic backend codes when present. */
function describeError(err: unknown, fallback: string): string {
  return userErrorMessage(err, fallback);
}

const MODEL_POLICY_KEYS = {
  allow: {
    label: "settings.model_privacy.allow.label",
    description: "settings.model_privacy.allow.description",
    icon: Globe,
  },
  deny: {
    label: "settings.model_privacy.deny.label",
    description: "settings.model_privacy.deny.description",
    icon: ShieldCheck,
  },
  zdr: {
    label: "settings.model_privacy.zdr.label",
    description: "settings.model_privacy.zdr.description",
    icon: Lock,
  },
} as const satisfies Record<
  ModelDataPolicy,
  { label: MessageKey; description: MessageKey; icon: React.ComponentType<{ className?: string }> }
>;

/** A monospace value with the app-standard animated copy button. */
function CopyValueRow({
  icon,
  label,
  value,
  signedOut,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  value: string;
  signedOut: boolean;
}) {
  return (
    <SettingsRow icon={icon} label={label}>
      <span className="text-sm font-mono text-foreground" dir="ltr">
        {signedOut ? msg("settings.account.signed_out") : value}
      </span>
      <CopyButton text={value} ariaLabel={label} disabled={signedOut} />
    </SettingsRow>
  );
}

/**
 * The account export's formats, in the table export menu's order plus Pickle.
 * The extension shows what arrives: CSV, Parquet and Feather come as a ZIP with
 * one file per table.
 */
const ACCOUNT_EXPORT_FORMATS: ReadonlyArray<{
  format: AccountExportFormat;
  label: string;
  ext: string;
  Icon: Icon;
}> = [
  { format: "json", label: "JSON", ext: ".json", Icon: BracketsCurly },
  { format: "csv", label: "CSV", ext: ".zip", Icon: FileCsv },
  { format: "xlsx", label: "Excel", ext: ".xlsx", Icon: Table },
  { format: "pkl", label: "Pickle", ext: ".pkl", Icon: Package },
  { format: "parquet", label: "Parquet", ext: ".zip", Icon: Stack },
  { format: "feather", label: "Feather", ext: ".zip", Icon: Feather },
];

const MODEL_PRIVACY_KEY = "settings:model-privacy";
const readModelPrivacy = timedRead(MODEL_PRIVACY_KEY, getModelPrivacy);
// A signed-out tab reads nothing, under its own key, so it never shows an account's policy.
const SIGNED_OUT_KEY = "settings:model-privacy:signed-out";
const readNothing = () => Promise.resolve(null);

/** Start the model policy read before the tab opens, so the tab shows it at once. */
export function prefetchModelPrivacy(): void {
  void prefetchResource(MODEL_PRIVACY_KEY, readModelPrivacy).catch(() => undefined);
}

/** Privacy & data settings: telemetry opt-out, cache clearing, data export, and account deletion. */
export function PrivacyTab() {
  const { data: session } = useSession();
  // Seed once on mount; the switch is the inverse — ON means analytics are sent.
  const [optedOut, setOptedOut] = React.useState(() => isTelemetryOptedOut());
  const [deleteOpen, setDeleteOpen] = React.useState(false);
  const [confirmation, setConfirmation] = React.useState("");
  const [deleting, setDeleting] = React.useState(false);
  const signedOut = !session?.user;
  const accountExport = useAccountExport(signedOut);
  const exportState = accountExport.status?.state;
  const exportExpiry = accountExport.status?.expires_at;
  const exporting = accountExport.busy || exportState === "building";
  const exportWait = useWait({
    // Only a build that began here has a known start, so only that one has an estimate and teaches it.
    key: accountExport.started ? "account-export" : "account-export:joined",
    active: exportState === "building",
    failed: exportState !== "ready" || !accountExport.started,
  });
  const {
    data: modelPolicyRead,
    failed: modelPolicyLoadError,
    loading: modelPolicyLoading,
    reload: loadModelPolicy,
    set: setModelPolicyRead,
  } = useCachedResource<{ data_policy: ModelDataPolicy } | null>(
    signedOut ? SIGNED_OUT_KEY : MODEL_PRIVACY_KEY,
    signedOut ? readNothing : readModelPrivacy,
  );
  const modelPolicyWait = useFirstLoadWait(
    MODEL_PRIVACY_KEY,
    !signedOut && modelPolicyRead === undefined && !modelPolicyLoadError,
    modelPolicyLoadError,
  );
  const [modelPolicy, setModelPolicy] = React.useState<ModelDataPolicy | null>(
    modelPolicyRead?.data_policy ?? null,
  );
  const [modelPolicySaving, setModelPolicySaving] = React.useState(false);
  React.useEffect(() => {
    if (modelPolicyRead !== undefined) setModelPolicy(modelPolicyRead?.data_policy ?? null);
  }, [modelPolicyRead]);

  const email = session?.user?.email ?? "";
  // The Mac app's local user is a placeholder, so the copy rows show the linked hosted account.
  const local = isLocalMode();
  const prefs = useDevicePrefs();
  const linkedAccount = useLinkedAccount();
  const linked = linkedAccount?.linked ? linkedAccount : null;
  const copyName = local ? (linked?.name ?? linked?.email ?? "") : (session?.user?.name ?? "");
  const copyEmail = local ? (linked?.email ?? "") : email;
  const copySignedOut = local ? !linked : signedOut;

  const saveModelPolicy = React.useCallback(
    async (policy: ModelDataPolicy) => {
      setModelPolicySaving(true);
      try {
        const updated = await updateModelPrivacy({ data_policy: policy });
        setModelPolicyRead(updated);
        toast.success(msg("settings.model_privacy.saved"));
      } catch (err) {
        toast.error(describeError(err, msg("settings.model_privacy.save_error")));
      } finally {
        setModelPolicySaving(false);
      }
    },
    [setModelPolicyRead],
  );

  // The first-login setup asks the model policy from its own card while this
  // tab is open behind it; its answer lands here and saves at once, since the
  // setup closes the tab right after.
  React.useEffect(() => {
    const onSetupAnswer = (event: Event) => {
      const { privacy } = (event as CustomEvent<SetupSettingDetail>).detail;
      setModelPolicy(privacy);
      void saveModelPolicy(privacy);
    };
    window.addEventListener(SETUP_SETTING_EVENT, onSetupAnswer);
    return () => window.removeEventListener(SETUP_SETTING_EVENT, onSetupAnswer);
  }, [saveModelPolicy]);

  const modelPolicyDisabled = signedOut || modelPolicy === null || modelPolicySaving;
  const modelPolicyOptions: Array<SegmentedOption<ModelDataPolicy>> = (
    Object.keys(MODEL_POLICY_KEYS) as ModelDataPolicy[]
  ).map((policy) => {
    const { label, description, icon: PolicyIcon } = MODEL_POLICY_KEYS[policy];
    return {
      value: policy,
      label: msg(label),
      icon: <PolicyIcon className="size-4" aria-hidden="true" />,
      // Icon-only, so the tip names the option before it explains it.
      tip: `${msg(label)}: ${msg(description)}`,
      disabled: modelPolicyDisabled,
    };
  });

  const handleClearCache = React.useCallback(() => {
    invalidateCache();
    toast.success(msg("settings.privacy.clear_cache.success"));
  }, []);

  function openDeleteDialog() {
    setConfirmation("");
    setDeleteOpen(true);
  }

  async function handleDelete(e: React.FormEvent) {
    e.preventDefault();
    if (!canDelete || deleting) return;
    setDeleting(true);
    try {
      await deleteAccount();
      // The account is gone; drop the local session and land on the sign-in page.
      setDeleteOpen(false);
      // Its drafts go now: they must not stay when the sign-out fails.
      clearAllDrafts();
      // The account is deleted, so this failure must not say that it is not.
      await endSession("/").catch(() => toast.error(msg("local_identity.sign_out_failed")));
    } catch (err) {
      toast.error(describeError(err, msg("settings.privacy.delete.error")));
    } finally {
      setDeleting(false);
    }
  }

  const canDelete = !signedOut && accountDeletionConfirmed(confirmation);

  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <SettingsRow
          inline
          icon={ChartBar}
          label={msg("settings.privacy.analytics.label")}
          description={msg("settings.privacy.analytics.description")}
        >
          <Switch
            checked={!optedOut}
            onCheckedChange={(on) => {
              setTelemetryOptOut(!on);
              setOptedOut(!on);
            }}
          />
        </SettingsRow>
        {local && (
          <BroadcastModeRow
            on={prefs.coverPrivate}
            onChange={(coverPrivate) => setDevicePrefs({ coverPrivate })}
          />
        )}
        {local && (
          <ManagedRow paths={["limits.telemetry"]}>
            <TelemetryRow
              level={prefs.localUsageData}
              onChange={(localUsageData) => setDevicePrefs({ localUsageData })}
            />
          </ManagedRow>
        )}
      </div>

      <Separator className="bg-border/40" />

      <div className="space-y-2">
        {modelPolicyLoadError && (
          <InlineErrorRow
            message={msg("settings.model_privacy.load_error")}
            className="items-center py-2"
            action={
              <RetryIconButton
                label={msg("settings.model_privacy.retry")}
                onClick={loadModelPolicy}
                loading={modelPolicyLoading}
              />
            }
          />
        )}
        <LoadingArea wait={modelPolicyWait}>
          <div data-setup="model-privacy" className="flex items-start gap-3 pt-3">
            <ShieldCheck
              className="size-4 mt-0.5 text-muted-foreground shrink-0"
              aria-hidden="true"
            />
            <div className="flex min-w-0 flex-1 flex-col gap-2">
              <div className="flex flex-col gap-0.5">
                <span className="text-sm font-medium text-foreground">
                  {msg("settings.model_privacy.label")}
                </span>
                <span className={SETTINGS_DESCRIPTION_CLASS}>
                  {msg("settings.model_privacy.description")}
                </span>
              </div>
              <Segmented<ModelDataPolicy>
                value={modelPolicy}
                onChange={(policy) => {
                  if (policy !== modelPolicy) void saveModelPolicy(policy);
                }}
                options={modelPolicyOptions}
                label={msg("settings.model_privacy.label")}
                size="sm"
                iconOnly
                segmentClassName="px-4"
                className="w-auto"
              />
            </div>
          </div>
        </LoadingArea>
      </div>

      <Separator className="bg-border/40" />

      <div className="space-y-1">
        <SettingsRow
          inline
          icon={Database}
          label={msg("settings.privacy.clear_cache.label")}
          description={msg("settings.privacy.clear_cache.description")}
        >
          <Button
            variant="ghost"
            size="icon-sm" className="text-muted-foreground hover:text-foreground"
            onClick={handleClearCache}
            aria-label={msg("settings.privacy.clear_cache.action")}
          >
            <Eraser className="size-3.5" aria-hidden="true" />
          </Button>
        </SettingsRow>

        {hostedFeaturesAvailable(local, linkedAccount?.linked) && (
          <>
            <CopyValueRow
              icon={User}
              label={msg("settings.privacy.copy_username.label")}
              value={copyName}
              signedOut={copySignedOut}
            />

            <CopyValueRow
              icon={At}
              label={msg("settings.privacy.copy_email.label")}
              value={copyEmail}
              signedOut={copySignedOut}
            />
          </>
        )}
      </div>

      <Separator className="bg-border/40" />

      <div className="space-y-1">
        <SettingsRow
          inline
          icon={DownloadSimple}
          label={msg("settings.privacy.export.label")}
          description={
            <span role="status">
              {exportState === "building"
                ? msg("settings.privacy.export.building")
                : exportState === "ready" && exportExpiry
                  ? formatMsg("settings.privacy.export.ready", {
                      p1: new Date(exportExpiry).toLocaleString(getActiveIntlLocale(), {
                        weekday: "long",
                        hour: "numeric",
                        minute: "2-digit",
                      }),
                    })
                  : msg("settings.privacy.export.description")}
            </span>
          }
        >
          {exportState === "ready" && (
            <Button
              variant="outline"
              size="sm"
              disabled={accountExport.busy}
              onClick={() => void accountExport.download()}
            >
              {msg("shared.file.download")}
            </Button>
          )}
          <PopoverPrimitive.Root>
            <PopoverPrimitive.Trigger asChild>
              <Button
                variant="ghost"
                size="icon-sm" className="text-muted-foreground hover:text-foreground"
                disabled={signedOut || exporting}
                aria-label={msg("settings.privacy.export.action")}
              >
                {exporting ? (
                  <Spinner name="account-export" className="size-3.5" idle={<DownloadSimple className="size-3.5" aria-hidden="true" />} />
                ) : (
                  <DownloadSimple className="size-3.5" aria-hidden="true" />
                )}
              </Button>
            </PopoverPrimitive.Trigger>
            <PopoverPrimitive.Portal>
              <PopoverPrimitive.Content
                align="end"
                side="bottom"
                sideOffset={6}
                className={COMPACT_POPOVER_PANEL_CLASS}
                onKeyDown={moveByMenuKeys}
              >
                <SlidingHighlight />
                {ACCOUNT_EXPORT_FORMATS.map(({ format, label, ext, Icon }) => (
                  <div key={format}>
                    {format === "parquet" && (
                      <div className="mx-3.5 mt-1.5 mb-1 border-t border-border/40 pt-1.5 text-[0.625rem] font-medium uppercase tracking-wide text-muted-foreground">
                        {msg("export.table.columnar")}
                      </div>
                    )}
                    <PopoverPrimitive.Close asChild>
                      <button
                        type="button"
                        onClick={() => void accountExport.start(format)}
                        className={COMPACT_POPOVER_ITEM_CLASS}
                      >
                        <Icon className={COMPACT_POPOVER_ICON_CLASS} />
                        <span className="flex-1 text-start">{label}</span>
                        {/* The muted color is 4.3:1 on the dark lit row. */}
                        <span className="ms-auto font-mono text-[0.625rem] text-muted-foreground in-[.bui-menu-row:is(:hover,:focus-visible)]:text-foreground/70">
                          {ext}
                        </span>
                      </button>
                    </PopoverPrimitive.Close>
                  </div>
                ))}
              </PopoverPrimitive.Content>
            </PopoverPrimitive.Portal>
          </PopoverPrimitive.Root>
        </SettingsRow>
        <WaitProgress wait={exportWait} label={msg("settings.privacy.export.progress")} />
        {exportState === "failed" && !exporting && (
          <InlineErrorRow message={msg("settings.privacy.export.error")} />
        )}

        <SettingsRow
          inline
          icon={Trash}
          label={msg("settings.privacy.delete.label")}
          description={msg("settings.privacy.delete.description")}
        >
          <TooltipButton tooltip={msg("settings.privacy.delete.action")}>
            <Button
              variant="ghost"
              size="icon-sm"
              disabled={signedOut}
              onClick={openDeleteDialog}
              className="text-destructive hover:text-destructive"
              aria-label={msg("settings.privacy.delete.action")}
              autoTooltip={false}
            >
              <Trash className="size-4" aria-hidden="true" />
            </Button>
          </TooltipButton>
        </SettingsRow>
      </div>

      <Dialog open={deleteOpen} onOpenChange={setDeleteOpen}>
        <DialogContent
          data-settings-text-buttons
          className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md [&_[data-slot=button]]:min-h-[44px] [&_[data-slot=button]]:min-w-[44px] sm:[&_[data-slot=button]]:min-h-0 sm:[&_[data-slot=button]]:min-w-0 [@media(hover:none)_and_(pointer:coarse)]:[&_[data-slot=button]]:min-h-[44px] [@media(hover:none)_and_(pointer:coarse)]:[&_[data-slot=button]]:min-w-[44px]"
        >
          <DialogHeader>
            <DialogTitle>{msg("settings.privacy.delete.dialog.title")}</DialogTitle>
            <DialogDescription>{msg("settings.privacy.delete.dialog.hint")}</DialogDescription>
          </DialogHeader>
          <form onSubmit={handleDelete} className="space-y-3">
            <div>
              <Label
                htmlFor="delete-confirm"
                className="mb-1.5 block text-xs font-medium text-muted-foreground"
              >
                {msg("settings.privacy.delete.dialog.type_delete")}
              </Label>
              <Input
                id="delete-confirm"
                value={confirmation}
                onChange={(e) => setConfirmation(e.target.value)}
                autoComplete="off"
                autoCapitalize="off"
                spellCheck={false}
                autoFocus
                dir="ltr"
                className={TOUCH_FIELD}
              />
            </div>
            <Button
              type="submit"
              variant="destructive"
              disabled={deleting || !canDelete}
              className="w-full gap-2"
            >
              {deleting && <Spinner name="account-delete" idle={null} />}
              {msg("settings.privacy.delete.dialog.confirm")}
            </Button>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
