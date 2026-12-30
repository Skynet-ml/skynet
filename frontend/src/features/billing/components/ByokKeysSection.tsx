"use client";

import * as React from "react";
import {
  ArrowClockwise,
  ArrowsSplit,
  Asterisk,
  CalendarBlank,
  CaretDown,
  Key,
  LinkSimple,
  Lock,
  LockKey,
  Plus,
  Power,
  SignIn,
  Star,
  Tag,
  Trash,
  X,
  type Icon,
} from "@/shared/ui/icons";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";
import { StatusPill } from "@/shared/ui/status-badge";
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
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { formatMsg, msg } from "@/shared/lib/messages";
import { invalidateByokModelCatalog } from "@/shared/lib/model-catalog";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { LoadingArea } from "@/shared/ui/loading-area";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone, Skeleton } from "@/shared/ui/skeleton";
import { useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { useWait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { Switch } from "@/shared/ui/primitives/switch";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { BYOK_KEYS_KEY, useByokKeys, type ByokKey } from "../providers/byok-provider";
import {
  BYOK_PROVIDERS,
  CUSTOM_PROVIDER_SLUG,
  heldKeyId,
  MASKED_KEY_LENGTH,
  type ByokProviderInfo,
} from "../lib/byok";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { SETTINGS_DESCRIPTION_CLASS } from "@/shared/ui/settings-row";
import { ByokJsonImport } from "./ByokJsonImport";
import { MaskedKey } from "./MaskedKey";
import { TOUCH_FIELD } from "@/shared/ui/touch";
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

/** The longest label the backend accepts. */
const LABEL_MAX_LENGTH = 120;

const KEY_MODES: ByokKeyMode[] = ["prefer", "required", "exclusive"];
const KEY_MODE_ICONS: Record<ByokKeyMode, Icon> = {
  prefer: Star,
  required: Asterisk,
  exclusive: LockKey,
};

interface ByokRoutingValue {
  routing: ByokRouting | null;
  /** True until the routing of the current set of keys loads or fails. */
  loading: boolean;
  changeKey: (id: string, changes: ByokKeyRoutingChanges) => Promise<void>;
}

const ByokRoutingContext = React.createContext<ByokRoutingValue | null>(null);

/** Load the account's BYOK routing again each time the set of saved keys changes. */
function useByokRoutingState(): ByokRoutingValue {
  const { keys } = useByokKeys();
  const [routing, setRouting] = React.useState<ByokRouting | null>(null);
  const keyIds = keys.map((key) => key.id).join(",");
  const [settledFor, setSettledFor] = React.useState<string | null>(null);
  React.useEffect(() => {
    let live = true;
    getByokRouting()
      .then((next) => {
        if (live) setRouting(next);
      })
      // The key list still works without routing; the routing controls stay hidden.
      .catch(() => undefined)
      .finally(() => {
        if (live) setSettledFor(keyIds);
      });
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
  return { routing, loading: settledFor !== keyIds, changeKey };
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

  const CurrentIcon = KEY_MODE_ICONS[keyRouting.mode];
  const label = `${msg("settings.keys.routing")}: ${msg(`settings.keys.mode.${keyRouting.mode}`)}`;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild disabled={busy}>
        <Button
          variant="outline"
          size="xs"
          className="text-foreground"
          aria-label={label}
          aria-describedby={nameId}
        >
          <CurrentIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          {msg(`settings.keys.mode.${keyRouting.mode}`)}
          <CaretDown
            className="size-3 shrink-0 text-muted-foreground transition-transform group-data-[state=open]/btn:rotate-180"
            aria-hidden="true"
          />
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

/**
 * Keeps a field's text at the label's side. `text-start` follows the text's own
 * direction, so it would jump when a name in the other direction is typed.
 */
const fieldAlign = () =>
  getActiveDir() === "rtl"
    ? "text-right placeholder:text-right"
    : "text-left placeholder:text-left";

/** One line of the add form: the icon and name of the field, then its input. */
function KeyField({
  icon: RowIcon,
  label,
  ...input
}: { icon: Icon; label: string } & React.ComponentProps<typeof Input>) {
  const id = React.useId();
  return (
    <div className="grid grid-cols-[7rem_1fr] items-center gap-2 px-3 py-1.5 [&:not(:last-child)]:border-b [&:not(:last-child)]:border-border/40">
      <Label htmlFor={id} className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <RowIcon className="size-3.5 shrink-0" aria-hidden="true" />
        {label}
      </Label>
      <Input
        id={id}
        {...input}
        className={cn(
          TOUCH_FIELD,
          "rounded-none border-border/60 bg-transparent px-3 text-xs md:text-xs dark:bg-transparent",
          // `!` beats the unlayered red focus rule for inputs in globals.css.
          "focus:border-foreground/50! focus:shadow-none! focus-visible:ring-0",
          fieldAlign(),
          input.className,
        )}
      />
    </div>
  );
}

/** The form that adds one key. The secret goes when it closes. */
function AddKeyForm({
  provider,
  onSubmit,
  onCancel,
}: {
  provider: ByokProviderInfo;
  onCancel: () => void;
  onSubmit: (
    secret: string,
    opts: { label: string | null; apiBase: string | null },
  ) => Promise<void>;
}) {
  const [secret, setSecret] = React.useState("");
  const [label, setLabel] = React.useState("");
  const [baseUrl, setBaseUrl] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const custom = provider.slug === CUSTOM_PROVIDER_SLUG;
  const title = custom
    ? msg("settings.keys.custom_add_title")
    : formatMsg("settings.keys.add_dialog_title", { provider: provider.label });
  // A model server on the user's own machine, such as Ollama, has no key.
  const keyOptional = custom && isLocalMode();
  // A custom provider has no address of its own, so the user must give one.
  const ready = Boolean((keyOptional || secret.trim()) && (!custom || baseUrl.trim()));

  const handleSave = async () => {
    const trimmed = secret.trim();
    if (!ready || saving) return;
    const base = baseUrl.trim();
    // A saved address marks the key as a custom endpoint, so the provider's own address is not one.
    const ownAddress = !custom && base.replace(/\/+$/, "") === provider.baseUrl;
    setSaving(true);
    try {
      await onSubmit(trimmed, {
        label: label.trim() || null,
        apiBase: ownAddress ? null : base || null,
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      aria-label={title}
      onSubmit={(e) => {
        e.preventDefault();
        void handleSave();
      }}
      className="mt-2.5 flex flex-col gap-2.5 ps-7 animate-in fade-in-0 slide-in-from-top-1 motion-reduce:animate-none"
    >
      <div className="border border-border/60">
        <div className="flex items-center gap-1.5 border-b border-border-subtle bg-muted px-3 py-1.5 text-[0.6875rem] font-semibold tracking-wide text-[var(--text-2)]">
          <ProviderLogo slug={provider.slug} size={14} />
          {title}
        </div>
        <KeyField
          icon={Key}
          label={msg("settings.keys.field.key")}
          dir="ltr"
          type="password"
          autoFocus
          autoComplete="new-password"
          placeholder={
            keyOptional
              ? msg("settings.keys.key_optional_placeholder")
              : provider.keyPrefix + "•".repeat(MASKED_KEY_LENGTH)
          }
          value={secret}
          onChange={(e) => setSecret(e.target.value)}
          className="font-mono"
        />
        <KeyField
          icon={Tag}
          label={msg("settings.keys.json_col_label")}
          dir="auto"
          autoComplete="off"
          maxLength={LABEL_MAX_LENGTH}
          placeholder={msg("settings.keys.label_placeholder")}
          data-tab-fill
          value={label}
          onChange={(e) => setLabel(e.target.value)}
        />
        <KeyField
          icon={LinkSimple}
          label={msg("settings.keys.field.endpoint")}
          dir="ltr"
          type="url"
          autoComplete="off"
          required={custom}
          placeholder={provider.baseUrl}
          data-tab-fill
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
        />
      </div>
      <div className="flex gap-2">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="flex-1"
          disabled={saving}
          onClick={onCancel}
        >
          {msg("settings.keys.cancel")}
        </Button>
        <Button
          type="submit"
          variant="outline"
          size="sm"
          className="flex-1"
          disabled={!ready || saving}
          aria-busy={saving}
        >
          <BusyLabel busy={saving} name="byok-key-save">{msg("settings.keys.save")}</BusyLabel>
        </Button>
      </div>
    </form>
  );
}

/** The name of a saved key. It saves when the field loses focus or on Enter. */
function KeyLabelInput({ saved, nameId }: { saved: ByokKey; nameId: string }) {
  const { updateKey } = useByokKeys();
  const current = saved.label ?? "";
  const [draft, setDraft] = React.useState(current);
  React.useEffect(() => setDraft(current), [current]);

  const handleSave = async () => {
    const next = draft.trim();
    setDraft(next);
    if (next === current) return;
    try {
      await updateKey(saved.id, { label: next });
    } catch (err) {
      setDraft(current);
      toast.error(userErrorMessage(err, msg("settings.keys.update_failed_toast")));
    }
  };

  return (
    <Input
      dir="auto"
      value={draft}
      maxLength={LABEL_MAX_LENGTH}
      placeholder={msg("settings.keys.label_placeholder")}
      data-tab-fill
      aria-label={msg("settings.keys.json_col_label")}
      aria-describedby={nameId}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => void handleSave()}
      onKeyDown={(e) => {
        // Enter during IME composition picks a candidate; it does not finish the name.
        if (e.key === "Enter" && !e.nativeEvent.isComposing) e.currentTarget.blur();
      }}
      className={cn(
        "h-7 w-56 max-w-[calc(100%+0.5rem)] border-transparent bg-transparent px-2 text-xs font-medium shadow-none placeholder:font-normal hover:bg-muted/60 md:text-xs dark:bg-transparent",
        // The value side. `text-end` and `-me-2` follow the text's own direction, so they would jump.
        getActiveDir() === "rtl"
          ? "-ml-2 text-left placeholder:text-left"
          : "-mr-2 text-right placeholder:text-right",
      )}
    />
  );
}

/** One label and value line of a key card. The values share one end edge. */
function KeyDetail({
  icon: RowIcon,
  label,
  children,
}: {
  icon: Icon;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex min-h-7 items-center justify-between gap-3">
      <span className="flex shrink-0 items-center gap-1.5 text-muted-foreground">
        <RowIcon className="size-3.5 shrink-0" aria-hidden="true" />
        {label}
      </span>
      <div className="flex min-w-0 items-center gap-1.5">{children}</div>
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
      <StatusPill tone={checking ? "running" : invalid ? "failed" : "paused"}>
        {msg(invalid ? "settings.keys.invalid" : "settings.keys.unverified")}
      </StatusPill>
      <Button
        variant="ghost"
        size="icon-xs"
        className="-me-1.5 text-muted-foreground hover:text-foreground"
        onClick={() => void handleVerify()}
        disabled={checking}
        aria-busy={checking}
        aria-label={msg("settings.keys.verify")}
        aria-describedby={nameId}
      >
        {checking ? (
          <Spinner name="byok-key-verify" className="size-3.5" idle={<ArrowClockwise className="size-3.5 text-muted-foreground" aria-hidden />} />
        ) : (
          <ArrowClockwise className="size-3.5 text-muted-foreground" aria-hidden />
        )}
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
  const routing = React.useContext(ByokRoutingContext);
  const keyRouting = routing?.routing?.keys.find((key) => key.id === saved.id);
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
        // A custom server can have no key; its address then names it.
        key: [saved.label, saved.last4 ? `••••${saved.last4}` : saved.apiBase]
          .filter(Boolean)
          .join(" · "),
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
      <KeyDetail icon={Key} label={msg("settings.keys.field.key")}>
        <div id={nameId} className="flex min-w-0 items-center gap-2">
          {saved.label && (
            // The label has its own row; here it only names the key for a screen reader.
            <span className="sr-only">{saved.label}</span>
          )}
          {saved.last4 ? (
            <MaskedKey tail={saved.last4} length={saved.shownLength} />
          ) : (
            <span className="text-muted-foreground">{msg("settings.keys.no_key")}</span>
          )}
        </div>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={handleRemove}
          className="-me-2 size-[44px] text-muted-foreground hover:bg-destructive/10 hover:text-destructive sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
          aria-label={msg("settings.keys.remove")}
          aria-describedby={nameId}
        >
          <Trash className="size-4 group-hover/btn:-rotate-12" />
        </Button>
      </KeyDetail>
      <KeyDetail icon={Tag} label={msg("settings.keys.json_col_label")}>
        <KeyLabelInput saved={saved} nameId={nameId} />
      </KeyDetail>
      {saved.status !== "verified" && <KeyStatusRow saved={saved} nameId={nameId} />}
      {saved.apiBase && (
        <KeyDetail icon={LinkSimple} label={msg("settings.keys.field.endpoint")}>
          <code dir="ltr" className="truncate font-mono text-foreground" title={saved.apiBase}>
            {saved.apiBase}
          </code>
        </KeyDetail>
      )}
      <KeyDetail icon={CalendarBlank} label={msg("settings.keys.field.added")}>
        <span dir="ltr">{new Date(saved.addedAt).toLocaleString(getActiveIntlLocale())}</span>
      </KeyDetail>
      {(keyRouting || routing?.loading) && (
        <KeyDetail icon={ArrowsSplit} label={msg("settings.keys.routing")}>
          {keyRouting ? (
            <KeyRoutingControls keyRouting={keyRouting} nameId={nameId} />
          ) : (
            <Bone className="h-8 w-20 any-pointer-coarse:h-[44px]" />
          )}
        </KeyDetail>
      )}
      <KeyDetail icon={Power} label={msg("settings.keys.enable_toggle")}>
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

/** The usual card of a saved key: 32 px key and routing rows and three 28 px rows, with gaps, padding and border. */
const KEY_CARD_HEIGHT = 182;
/** The same height in rem, as the text scales; on touch the key, label and routing rows are 44px. */
const KEY_CARD_CLASS = "h-[calc(11.25rem+2px)] any-pointer-coarse:h-[calc(5.5rem+134px)]";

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
  const hint =
    saved.length > 1
      ? msg("settings.keys.order_hint")
      : provider.slug === CUSTOM_PROVIDER_SLUG &&
        (isLocalMode() ? msg("settings.keys.custom_hint_local") : msg("settings.keys.custom_hint"));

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

  const handleAdd = async (
    secret: string,
    opts: { label: string | null; apiBase: string | null },
  ) => {
    // On failure the form stays open, so the user can fix the key.
    if (await checkKeyWithToast(() => addKey(provider.slug, secret, opts))) {
      setAdding(false);
      addRef.current?.focus();
    }
  };

  const addLabel = msg(
    adding ? "settings.keys.cancel" : hasKeys ? "settings.keys.add_another" : "settings.keys.add",
  );

  return (
    // The key cards and their bones start (ps-7) on the text line of the provider name.
    <div className="border-b border-border/40 py-3 last:border-b-0">
      <div className="flex items-center justify-between gap-4">
        <div className="flex min-w-0 items-center gap-2">
          <ProviderLogo slug={provider.slug} size={20} />
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="text-sm font-medium text-foreground">{provider.label}</span>
            {hint && <span className={SETTINGS_DESCRIPTION_CLASS}>{hint}</span>}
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
                    <Spinner name={finishingOAuth ? "openrouter-key-finish" : "openrouter-key-start"} className="size-3.5" idle={<SignIn className="size-3.5 group-hover/btn:translate-x-0.5 rtl:group-hover/btn:-translate-x-0.5" />} />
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
                  onClick={() => setAdding((v) => !v)}
                  aria-expanded={adding}
                  className={ROW_ICON_BUTTON}
                  aria-label={addLabel}
                >
                  {adding ? (
                    <X className="size-3.5" />
                  ) : hasKeys ? (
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
            <Skeleton
              key={bone}
              borderRadius={0}
              className={KEY_CARD_CLASS}
              containerClassName="flex"
            />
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

      {adding && (
        <AddKeyForm
          provider={provider}
          onSubmit={handleAdd}
          onCancel={() => {
            setAdding(false);
            addRef.current?.focus();
          }}
        />
      )}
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
  const { loading, failed, reload, keys } = useByokKeys();
  const keysWait = useFirstLoadWait(BYOK_KEYS_KEY, loading, failed);
  const routingWait = useWait({
    key: "byok-routing",
    active: !loading && keys.length > 0 && routing.loading && routing.routing === null,
    subject: keys.map((key) => key.id).join(),
    failed: routing.routing === null,
  });
  const [retrying, setRetrying] = React.useState(false);
  const retry = () => {
    setRetrying(true);
    void reload().finally(() => setRetrying(false));
  };
  // Only the desktop app runs the models of a custom endpoint. Saved keys stay in reach everywhere.
  // The row also stays after the last key goes: the focus is in it then.
  const hasCustom = keys.some((key) => key.provider === CUSTOM_PROVIDER_SLUG);
  const [hadCustom, setHadCustom] = React.useState(hasCustom);
  if (hasCustom && !hadCustom) setHadCustom(true);
  const showCustom = isLocalMode() || hasCustom || hadCustom;
  return (
    <ByokRoutingContext.Provider value={routing}>
      <div data-setup="model-keys" className="space-y-3">
        {!isLocalMode() && (
          <p className="text-pretty text-xs text-muted-foreground">{msg("settings.keys.description")}</p>
        )}
        <p className="flex items-start gap-1.5 text-xs text-foreground">
          <Lock className="mt-px size-3.5 shrink-0" aria-hidden="true" />
          <span>{msg("settings.keys.json_security")}</span>
        </p>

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

        <LoadingArea wait={keysWait ?? routingWait}>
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
            {showCustom && (
              <ProviderKeyRow
                provider={{
                  slug: CUSTOM_PROVIDER_SLUG,
                  label: msg("settings.keys.custom_provider"),
                  keyPrefix: "sk-",
                  baseUrl: isLocalMode() ? "http://localhost:11434/v1" : "https://api.example.com/v1",
                }}
              />
            )}
          </div>
        </LoadingArea>

        <ByokJsonImport />
      </div>
    </ByokRoutingContext.Provider>
  );
}
