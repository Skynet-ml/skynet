"use client";

import * as React from "react";
import {
  ArrowClockwise,
  Asterisk,
  FloppyDisk,
  Key,
  LockKey,
  Plus,
  SignIn,
  Star,
  Trash,
  type Icon,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { toast } from "react-toastify";
import {
  finishOAuth,
  getByokRouting,
  getProviderKeys,
  startOpenRouterOAuth,
  updateByokKeyRouting,
  type ByokKeyMode,
  type ByokKeyRouting,
  type ByokKeyRoutingChanges,
  type ByokRouting,
} from "@/shared/lib/api";
import { parseOAuthFinish } from "@/shared/lib/oauth-finish";
import { cancelDelete, deleteWithUndo, isDeleteHeld } from "@/shared/ui/undo-delete";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { formatMsg, msg } from "@/shared/lib/messages";
import { invalidateByokModelCatalog } from "@/shared/lib/model-catalog";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Skeleton } from "@/shared/ui/skeleton";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { Switch } from "@/shared/ui/primitives/switch";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { useByokKeys, type ByokKey } from "../providers/byok-provider";
import { BYOK_PROVIDERS, heldKeyId, type ByokProviderInfo } from "../lib/byok";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { SETTINGS_DESCRIPTION_CLASS } from "@/shared/ui/settings-row";
import { ByokJsonImport } from "./ByokJsonImport";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { cn } from "@/shared/lib/utils";

/**
 * Consume a ``?byok_error=<code>`` left by the OpenRouter OAuth callback redirect:
 * toast the translated message once and strip the param so a reload stays quiet.
 */
function useByokErrorParam() {
  React.useEffect(() => {
    const url = new URL(window.location.href);
    const code = url.searchParams.get("byok_error");
    if (!code) return;
    toast.error(knownErrorCodeMessage(code) ?? msg("settings.keys.save_failed_toast"));
    url.searchParams.delete("byok_error");
    window.history.replaceState(
      window.history.state,
      "",
      `${url.pathname}${url.search}${url.hash}`,
    );
  }, []);
}

/**
 * Save a key behind one toast: it shows while the provider checks the key,
 * then turns into `success` or the translated error. The backend stores only
 * a key that the provider accepts, except a "Continue with OpenRouter" key:
 * that key is minted once, so it is stored unverified when the check gets no
 * answer.
 *
 * Returns true when the key is saved.
 */
async function checkKeyWithToast(
  save: () => Promise<unknown>,
  success = msg("settings.keys.verified_toast"),
): Promise<boolean> {
  const id = toast.loading(msg("settings.keys.checking_toast"));
  try {
    await save();
    toast.update(id, {
      render: success,
      type: "success",
      isLoading: false,
      autoClose: 5000,
    });
    return true;
  } catch (err) {
    toast.update(id, {
      render: userErrorMessage(err, msg("settings.keys.save_failed_toast")),
      type: "error",
      isLoading: false,
      autoClose: 5000,
    });
    return false;
  }
}

/**
 * Finish "Continue with OpenRouter" from the
 * ``#oauth_flow=openrouter&oauth_state=..&oauth_code=..`` fragment of the
 * callback redirect. The backend saves the key only for the user who started
 * the sign-in. The fragment is cleared first, so the code is sent once.
 * Returns true until the saved keys show the new key, so the OpenRouter row
 * shows a spinner and not a stale "no key" row.
 */
function useOpenRouterFinishFragment(): boolean {
  const { reload, loading } = useByokKeys();
  const [finishing, setFinishing] = React.useState(false);
  const [finished, setFinished] = React.useState(false);
  React.useEffect(() => {
    const finish = parseOAuthFinish(window.location.hash);
    if (finish?.flow !== "openrouter") return;
    const url = new URL(window.location.href);
    window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}`);
    setFinishing(true);
    // The finish answers with no key status, and the key can be stored
    // unverified, so the toast only says it is saved. The card shows the status.
    void checkKeyWithToast(
      () => finishOAuth(finish.path, finish),
      msg("settings.keys.saved_toast"),
    ).then((saved) => {
      if (saved) setFinished(true);
      else setFinishing(false);
    });
    // Runs once on mount: the fragment is read and cleared in the same pass.
  }, []);
  React.useEffect(() => {
    // The provider's mount fetch can hold the list from before the key was
    // saved. Reload only after it settles, so it cannot land after the reload.
    if (!finished || loading) return;
    setFinished(false);
    void reload().finally(() => setFinishing(false));
  }, [finished, loading, reload]);
  return finishing;
}

const KEY_MODES: ByokKeyMode[] = ["prefer", "required", "exclusive"];
const KEY_MODE_ICONS: Record<ByokKeyMode, Icon> = {
  prefer: Star,
  required: Asterisk,
  exclusive: LockKey,
};

interface ByokRoutingValue {
  routing: ByokRouting | null;
  changeKey: (id: string, changes: ByokKeyRoutingChanges) => Promise<void>;
}

const ByokRoutingContext = React.createContext<ByokRoutingValue | null>(null);

/** Load the account's BYOK routing again each time the set of saved keys changes. */
function useByokRoutingState(): ByokRoutingValue {
  const { keys } = useByokKeys();
  const [routing, setRouting] = React.useState<ByokRouting | null>(null);
  const keyIds = keys.map((key) => key.id).join(",");
  React.useEffect(() => {
    let live = true;
    getByokRouting()
      .then((next) => {
        if (live) setRouting(next);
      })
      // The key list still works without routing; the routing controls stay hidden.
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [keyIds]);
  const changeKey = React.useCallback(async (id: string, changes: ByokKeyRoutingChanges) => {
    const next = await updateByokKeyRouting(id, changes);
    setRouting(
      (prev) => prev && { ...prev, keys: prev.keys.map((key) => (key.id === id ? next : key)) },
    );
    // A key's mode can turn off the managed route, so the picker's models can change.
    invalidateByokModelCatalog();
  }, []);
  return { routing, changeKey };
}

/** One key's routing mode. */
function KeyRoutingControls({
  keyRouting,
  nameId,
}: {
  keyRouting: ByokKeyRouting;
  nameId: string;
}) {
  const { changeKey } = React.useContext(ByokRoutingContext)!;
  const [busy, setBusy] = React.useState(false);

  const handleMode = async (mode: ByokKeyMode) => {
    if (busy) return;
    setBusy(true);
    try {
      await changeKey(keyRouting.id, { mode });
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.keys.update_failed_toast")));
    } finally {
      setBusy(false);
    }
  };

  const label = `${msg("settings.keys.routing")}: ${msg(`settings.keys.mode.${keyRouting.mode}`)}`;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild disabled={busy}>
        <Button
          variant="ghost"
          size="xs"
          className="-me-2 text-foreground"
          aria-label={label}
          aria-describedby={nameId}
        >
          {msg(`settings.keys.mode.${keyRouting.mode}`)}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {KEY_MODES.map((mode) => {
          const selected = mode === keyRouting.mode;
          const ModeIcon = KEY_MODE_ICONS[mode];
          return (
            <DropdownMenuItem
              key={mode}
              role="menuitemradio"
              aria-checked={selected}
              onSelect={() => void handleMode(mode)}
            >
              <ModeIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <span className={cn("flex-1", selected && "font-medium text-foreground")}>{msg(`settings.keys.mode.${mode}`)}</span>
            </DropdownMenuItem>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The dialog that adds a key: the secret and an optional custom endpoint. */
function AddKeyDialog({
  provider,
  open,
  onOpenChange,
  onSubmit,
}: {
  provider: ByokProviderInfo;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSubmit: (secret: string, apiBase: string | null) => Promise<void>;
}) {
  const [secret, setSecret] = React.useState("");
  const [baseUrl, setBaseUrl] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const secretId = React.useId();
  const baseId = React.useId();

  React.useEffect(() => {
    // A reopened dialog starts empty: the last secret never stays in the form.
    if (!open) {
      setSecret("");
      setBaseUrl("");
    }
  }, [open]);

  const handleSave = async () => {
    const trimmed = secret.trim();
    if (!trimmed || saving) return;
    setSaving(true);
    try {
      await onSubmit(trimmed, baseUrl.trim() || null);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !saving && onOpenChange(next)}>
      <DialogContent
        data-settings-text-buttons
        className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
      >
        <DialogTitleRow
          title={
            <span className="flex items-center gap-2.5">
              <ProviderLogo slug={provider.slug} size={20} />
              {msg("settings.keys.add_dialog_title", { provider: provider.label })}
            </span>
          }
          description={msg("settings.keys.add_dialog_description")}
        />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void handleSave();
          }}
          className="flex flex-col gap-4"
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={secretId} className="text-xs text-muted-foreground">
              {msg("settings.keys.field.key")}
            </Label>
            <Input
              id={secretId}
              dir="ltr"
              type="password"
              autoFocus
              autoComplete="new-password"
              placeholder={provider.placeholder}
              value={secret}
              onChange={(e) => setSecret(e.target.value)}
              className={cn(TOUCH_FIELD, "font-mono")}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={baseId} className="text-xs text-muted-foreground">
              {msg("settings.keys.field.endpoint")}
            </Label>
            <Input
              id={baseId}
              dir="ltr"
              type="url"
              autoComplete="off"
              placeholder={msg("settings.keys.base_url_placeholder")}
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              className={cn(TOUCH_FIELD, "text-xs")}
            />
          </div>
          <KeyFormActions
            submitLabel={msg("settings.keys.save")}
            submitIcon={<FloppyDisk className="size-4" aria-hidden="true" />}
            busy={saving}
            disabled={!secret.trim() || saving}
            onSubmit={() => void handleSave()}
            onCancel={() => onOpenChange(false)}
          />
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** One label and value line of a key card, as in the API token card. */
function KeyDetail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-h-7 items-center justify-between gap-3">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <div className="flex min-w-0 items-center justify-end gap-1.5">{children}</div>
    </div>
  );
}

/**
 * The badge and re-check action of a key that is not verified. New saves keep
 * only verified keys, but older keys and a "Continue with OpenRouter" key can
 * be unverified or invalid, and runs refuse such a key.
 */
function KeyStatusRow({ saved, nameId }: { saved: ByokKey; nameId: string }) {
  const { verifyKey } = useByokKeys();
  const [checking, setChecking] = React.useState(false);
  const invalid = saved.status === "invalid";

  const handleVerify = async () => {
    if (checking) return;
    setChecking(true);
    try {
      const status = await verifyKey(saved.id);
      if (status === "verified") toast.success(msg("settings.keys.verified"));
      else if (status === "invalid") toast.error(msg("settings.keys.invalid_toast"));
      else toast.error(msg("settings.keys.verify_failed_toast"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.keys.verify_failed_toast")));
    } finally {
      setChecking(false);
    }
  };

  return (
    <div className="flex min-h-7 items-center justify-between gap-3">
      <span
        className={cn(
          "rounded-sm px-1.5 py-0.5 font-medium",
          invalid
            ? "bg-destructive/[0.04] text-destructive ring-1 ring-inset ring-destructive/20"
            : "bg-amber-500/10 text-amber-700 dark:text-amber-300",
        )}
      >
        {msg(invalid ? "settings.keys.invalid" : "settings.keys.unverified")}
      </span>
      <Button
        variant="ghost"
        size="xs"
        onClick={() => void handleVerify()}
        disabled={checking}
        aria-busy={checking}
        aria-describedby={nameId}
      >
        {checking ? (
          <Spinner className="size-3.5" />
        ) : (
          <ArrowClockwise className="size-3.5 text-muted-foreground" aria-hidden />
        )}
        {msg("settings.keys.verify")}
      </Button>
    </div>
  );
}

/** One saved key of a provider, shown as a card like the API token card. */
function SavedKeyCard({
  saved,
  onRemoved,
}: {
  saved: ByokKey;
  /** Moves the focus off the removed card. */
  onRemoved: () => void;
}) {
  const { updateKey, removeKey, reload } = useByokKeys();
  const keyRouting = React.useContext(ByokRoutingContext)?.routing?.keys.find(
    (key) => key.id === saved.id,
  );
  const [busy, setBusy] = React.useState(false);
  // Names the key for each control, so a screen reader can tell two keys of
  // one provider apart.
  const nameId = React.useId();

  const handleToggle = async (enabled: boolean) => {
    if (busy) return;
    setBusy(true);
    try {
      await updateKey(saved.id, { disabled: !enabled });
    } catch {
      toast.error(msg("settings.keys.update_failed_toast"));
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = (event: React.MouseEvent) => {
    const id = heldKeyId(saved);
    const gone = deleteWithUndo({
      id,
      message: formatMsg("settings.keys.remove_undo", {
        key: `${saved.label ? `${saved.label} · ` : ""}••••${saved.last4}`,
      }),
      failed: msg("settings.keys.remove_failed_toast"),
      send: async () => {
        const now = (await getProviderKeys()).keys.find((key) => key.id === saved.id);
        if (!isDeleteHeld(id)) return;
        if (now && heldKeyId(now) === id) return removeKey(saved.id);
        // A new secret took the place of this one meanwhile: it stays.
        if (now) cancelDelete(id);
        await reload();
      },
      event,
      focusAfter: onRemoved,
    });
    if (gone) onRemoved();
  };

  return (
    <RemovableRow
      data-key-id={saved.id}
      className="space-y-1 rounded-md border border-border/50 px-3 py-2 text-xs"
    >
      <KeyDetail label={msg("settings.keys.field.key")}>
        <code id={nameId} dir="ltr" className="truncate font-mono text-foreground">
          {saved.label ? `${saved.label} · ` : ""}••••{saved.last4}
        </code>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={handleRemove}
          className="size-[44px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
          aria-label={msg("settings.keys.remove")}
          aria-describedby={nameId}
        >
          <Trash className="size-4 group-hover/btn:-rotate-12" />
        </Button>
      </KeyDetail>
      {saved.status !== "verified" && <KeyStatusRow saved={saved} nameId={nameId} />}
      {saved.apiBase && (
        <KeyDetail label={msg("settings.keys.field.endpoint")}>
          <code dir="ltr" className="truncate font-mono text-foreground" title={saved.apiBase}>
            {saved.apiBase}
          </code>
        </KeyDetail>
      )}
      <KeyDetail label={msg("settings.keys.field.added")}>
        <span dir="ltr">{new Date(saved.addedAt).toLocaleString(getActiveIntlLocale())}</span>
      </KeyDetail>
      {keyRouting && (
        <KeyDetail label={msg("settings.keys.routing")}>
          <KeyRoutingControls keyRouting={keyRouting} nameId={nameId} />
        </KeyDetail>
      )}
      <KeyDetail label={msg("settings.keys.enable_toggle")}>
        <Switch
          checked={!saved.disabled}
          // aria-disabled, not disabled: a disabled button drops keyboard focus.
          aria-disabled={busy}
          onCheckedChange={(on) => void handleToggle(on)}
          aria-label={msg("settings.keys.enable_toggle")}
          aria-describedby={nameId}
          className="aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
        />
      </KeyDetail>
    </RemovableRow>
  );
}

const ROW_ICON_BUTTON =
  "text-muted-foreground hover:text-foreground size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]";

/** About the height of a saved key's card: it is 111 to 148 px. */
const KEY_CARD_HEIGHT = 130;

function ProviderKeyRow({
  provider,
  finishingOAuth = false,
}: {
  provider: ByokProviderInfo;
  /** True while a "Continue with OpenRouter" sign-in finishes for this row. */
  finishingOAuth?: boolean;
}) {
  const { keysFor, addKey, openrouterOAuthAvailable, loading, failed } = useByokKeys();
  const saved = keysFor(provider.slug);
  const hasKeys = saved.length > 0;
  const countKey = `settings:byok:${provider.slug}`;
  const bones = useSkeletonRows(countKey, KEY_CARD_HEIGHT, 0);
  useRememberedCount(countKey, loading || failed ? null : saved.length);

  const [adding, setAdding] = React.useState(false);
  // A removed key's controls leave the DOM; focus goes here instead of to the page.
  const addRef = React.useRef<HTMLButtonElement>(null);
  const [startingOAuth, setStartingOAuth] = React.useState(false);
  const offerOAuth = provider.slug === "openrouter" && (openrouterOAuthAvailable || finishingOAuth);
  const oauthBusy = startingOAuth || finishingOAuth;

  const handleOAuth = async () => {
    setStartingOAuth(true);
    try {
      const { authorize_url } = await startOpenRouterOAuth();
      window.location.assign(authorize_url);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.keys.save_failed_toast")));
      setStartingOAuth(false);
    }
  };

  const handleAdd = async (secret: string, apiBase: string | null) => {
    // On failure the dialog stays open, so the user can fix the key.
    if (await checkKeyWithToast(() => addKey(provider.slug, secret, { apiBase }))) {
      setAdding(false);
    }
  };

  const addLabel = msg(hasKeys ? "settings.keys.add_another" : "settings.keys.add");

  return (
    // The key cards and their bones start (ps-7) on the text line of the provider name.
    <div className="border-b border-border/40 py-3 last:border-b-0">
      <div className="flex items-center justify-between gap-4">
        <div className="flex min-w-0 items-center gap-2">
          <ProviderLogo slug={provider.slug} size={20} />
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="text-sm font-medium text-foreground">{provider.label}</span>
            {saved.length > 1 && (
              <span className={SETTINGS_DESCRIPTION_CLASS}>
                {msg("settings.keys.order_hint")}
              </span>
            )}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {offerOAuth && !hasKeys && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={handleOAuth}
                  disabled={oauthBusy}
                  aria-busy={oauthBusy}
                  className={ROW_ICON_BUTTON}
                  aria-label={msg("settings.keys.openrouter_oauth")}
                >
                  {oauthBusy ? (
                    <Spinner className="size-3.5" />
                  ) : (
                    <SignIn className="size-3.5 group-hover/btn:translate-x-0.5 rtl:group-hover/btn:-translate-x-0.5" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">{msg("settings.keys.openrouter_oauth")}</TooltipContent>
            </Tooltip>
          )}
          {!finishingOAuth && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  ref={addRef}
                  variant="ghost"
                  size="icon-sm"
                  onClick={() => setAdding(true)}
                  className={ROW_ICON_BUTTON}
                  aria-label={addLabel}
                >
                  {hasKeys ? (
                    <Plus className="size-3.5" />
                  ) : (
                    <Key className="size-3.5 group-hover/btn:-rotate-45" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="top">{addLabel}</TooltipContent>
            </Tooltip>
          )}
        </div>
      </div>

      {loading && !hasKeys && bones > 0 && (
        <div aria-hidden="true" className="mt-2.5 flex flex-col gap-2 ps-7">
          {Array.from({ length: bones }, (_, bone) => (
            <Skeleton key={bone} height={KEY_CARD_HEIGHT} borderRadius={6} className="block" />
          ))}
        </div>
      )}

      {hasKeys && (
        <RowList className="mt-2.5 flex flex-col gap-2 ps-7">
          {saved.map((key) => (
            <SavedKeyCard key={key.id} saved={key} onRemoved={() => addRef.current?.focus()} />
          ))}
        </RowList>
      )}

      <AddKeyDialog
        provider={provider}
        open={adding}
        onOpenChange={setAdding}
        onSubmit={handleAdd}
      />
    </div>
  );
}

/**
 * BYOK provider-key manager — lives in the Settings "Providers" tab.
 *
 * Each major provider gets a row with all its saved keys, in key order. A key
 * can be added, turned off, or removed (to change a key, remove it and add a new one); runs use the
 * provider's first key that is on. The secret is entered once and never shown again (only its masked tail),
 * and the privacy line states the encrypt-at-rest guarantee up front. This is
 * the in-app home referenced by the model picker's BYOK mode.
 */
export function ByokKeysSection() {
  useByokErrorParam();
  const finishingOpenRouter = useOpenRouterFinishFragment();
  const routing = useByokRoutingState();
  const { loading, failed, reload } = useByokKeys();
  const [retrying, setRetrying] = React.useState(false);
  const retry = () => {
    setRetrying(true);
    void reload().finally(() => setRetrying(false));
  };
  return (
    <ByokRoutingContext.Provider value={routing}>
      <div data-setup="model-keys" className="space-y-3">
        {!isLocalMode() && (
          <p className="text-pretty text-xs text-muted-foreground">{msg("settings.keys.description")}</p>
        )}

        {/* The rows stay below the error, so a key can still be added. */}
        {failed && (
          <InlineErrorRow
            message={msg("settings.keys.load_failed")}
            className="items-center py-2"
            action={
              <RetryIconButton label={msg("settings.retry")} onClick={retry} loading={retrying} />
            }
          />
        )}

        <div className="flex flex-col" aria-busy={loading || undefined}>
          {loading && (
            <span role="status" className="sr-only">
              {msg("share.loading")}
            </span>
          )}
          {BYOK_PROVIDERS.map((p) => (
            <ProviderKeyRow
              key={p.slug}
              provider={p}
              finishingOAuth={p.slug === "openrouter" && finishingOpenRouter}
            />
          ))}
        </div>

        <ByokJsonImport />
      </div>
    </ByokRoutingContext.Provider>
  );
}
