"use client";

import * as React from "react";
import {
  ArrowDown,
  ArrowUp,
  CircleNotch,
  FloppyDisk,
  Key,
  PencilSimple,
  Plus,
  SealCheck,
  SignIn,
  Trash,
  X,
} from "@/shared/ui/icons";
import { toast } from "react-toastify";
import {
  finishOAuth,
  getByokRouting,
  startOpenRouterOAuth,
  updateByokKeyRouting,
  updateByokOnly,
  type ByokKeyMode,
  type ByokKeyRouting,
  type ByokKeyRoutingChanges,
  type ByokRouting,
} from "@/shared/lib/api";
import { parseOAuthFinish } from "@/shared/lib/oauth-finish";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { msg, formatMsg } from "@/shared/lib/messages";
import { knownErrorCodeMessage, userErrorMessage } from "@/shared/lib/user-error";
import { useLocale } from "@/shared/providers";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Switch } from "@/shared/ui/primitives/switch";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { useByokKeys, type ByokKey } from "../providers/byok-provider";
import { formatResetDate } from "../lib/wallet";
import {
  BYOK_PROVIDERS,
  swapWithNeighbour,
  type ByokProviderInfo,
  type KeyStatus,
} from "../lib/byok";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { StatusPill, type StatusTone } from "@/shared/ui/status-badge";
import { ByokJsonImport } from "./ByokJsonImport";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { cn } from "@/shared/lib/utils";

/** The status pill next to a saved key. */
function KeyStatusPill({ status }: { status: KeyStatus }) {
  const map: Record<KeyStatus, { label: string; tone: StatusTone }> = {
    verified: { label: msg("settings.keys.verified"), tone: "success" },
    unverified: { label: msg("settings.keys.unverified"), tone: "pending" },
    invalid: { label: msg("settings.keys.invalid"), tone: "failed" },
  };
  const { label, tone } = map[status];
  return <StatusPill tone={tone}>{label}</StatusPill>;
}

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
    finishOAuth(finish.path, finish)
      .then(() => setFinished(true))
      .catch((err) => {
        setFinishing(false);
        toast.error(userErrorMessage(err, msg("settings.keys.save_failed_toast")));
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

const KEY_MODES: ByokKeyMode[] = ["prefer", "required", "byok_only", "exclusive"];
const MAX_ALLOWED_MODELS = 100;
const MAX_MODEL_ID_LENGTH = 255;

/** True when the mode forbids the managed route, so the key cannot be a fallback. */
function blocksFallback(mode: ByokKeyMode): boolean {
  return mode === "byok_only" || mode === "exclusive";
}

/**
 * Read an allowed-models field: ids split on commas or new lines, cleaned as
 * the server's `_model_id` does (spaces, then "/" at both ends), without
 * repeats. Empty means every model (`null`); `undefined` means the list
 * breaks the server's limits, for example an id that is only "/".
 */
function parseAllowedModels(text: string): string[] | null | undefined {
  const cleaned = text
    .split(/[,\n]/)
    .map((id) => id.trim())
    .filter(Boolean)
    .map((id) => id.replace(/^\/+|\/+$/g, ""));
  if (cleaned.length === 0) return null;
  const ids = [...new Set(cleaned)];
  if (
    ids.length > MAX_ALLOWED_MODELS ||
    ids.some((id) => id.length === 0 || [...id].length > MAX_MODEL_ID_LENGTH)
  ) {
    return undefined;
  }
  return ids;
}

interface ByokRoutingValue {
  routing: ByokRouting | null;
  setByokOnly: (on: boolean) => Promise<void>;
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
  const setByokOnly = React.useCallback(async (on: boolean) => {
    setRouting(await updateByokOnly(on));
  }, []);
  const changeKey = React.useCallback(async (id: string, changes: ByokKeyRoutingChanges) => {
    const next = await updateByokKeyRouting(id, changes);
    setRouting(
      (prev) => prev && { ...prev, keys: prev.keys.map((key) => (key.id === id ? next : key)) },
    );
  }, []);
  return { routing, setByokOnly, changeKey };
}

/** The account's BYOK only switch: no run of the account uses the managed route. */
function AccountByokOnlySwitch() {
  const value = React.useContext(ByokRoutingContext);
  const [busy, setBusy] = React.useState(false);
  const hintId = React.useId();
  if (!value?.routing) return null;
  const { routing, setByokOnly } = value;

  const handleChange = async (on: boolean) => {
    if (busy) return;
    setBusy(true);
    try {
      await setByokOnly(on);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.keys.update_failed_toast")));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex items-start justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="text-sm font-medium text-foreground">
          {msg("settings.keys.byok_only")}
        </span>
        <span id={hintId} className="text-[0.6875rem] text-muted-foreground/70">
          {msg("settings.keys.byok_only_hint")}
        </span>
      </div>
      <Switch
        checked={routing.byok_only}
        aria-disabled={busy}
        onCheckedChange={(on) => void handleChange(on)}
        aria-label={msg("settings.keys.byok_only")}
        aria-describedby={hintId}
        className="mt-0.5 shrink-0 aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
      />
    </div>
  );
}

/** One key's routing: its mode, fallback flag and allowed models. */
function KeyRoutingControls({
  keyRouting,
  nameId,
}: {
  keyRouting: ByokKeyRouting;
  nameId: string;
}) {
  const { changeKey } = React.useContext(ByokRoutingContext)!;
  const [busy, setBusy] = React.useState(false);
  const saved = (keyRouting.allowed_models ?? []).join(", ");
  const [models, setModels] = React.useState(saved);
  React.useEffect(() => setModels(saved), [saved]);
  const modelsId = React.useId();
  const fallbackHintId = React.useId();
  const parsed = parseAllowedModels(models);
  const fallbackBlocked = blocksFallback(keyRouting.mode);

  const save = async (changes: ByokKeyRoutingChanges, toastSuccess = false) => {
    if (busy) return;
    setBusy(true);
    try {
      await changeKey(keyRouting.id, changes);
      if (toastSuccess) toast.success(msg("settings.keys.routing_saved_toast"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.keys.update_failed_toast")));
    } finally {
      setBusy(false);
    }
  };

  const handleMode = (mode: ByokKeyMode) => {
    // A fallback key cannot also be BYOK only or exclusive, so the switch to
    // such a mode turns the fallback off in the same change.
    const changes: ByokKeyRoutingChanges = { mode };
    if (blocksFallback(mode) && keyRouting.is_fallback) changes.is_fallback = false;
    void save(changes);
  };

  const saveModels = () => {
    if (parsed === undefined || (parsed ?? []).join(", ") === saved) return;
    void save({ allowed_models: parsed }, true);
  };

  return (
    <div className="mt-2 flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Select
          value={keyRouting.mode}
          onValueChange={(v) => handleMode(v as ByokKeyMode)}
          disabled={busy}
        >
          <SelectTrigger
            size="sm"
            className={cn(TOUCH_FIELD_SM, "min-w-0 text-xs")}
            aria-label={msg("settings.keys.routing")}
            aria-describedby={nameId}
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {KEY_MODES.map((mode) => (
              <SelectItem key={mode} value={mode}>
                {msg(`settings.keys.mode.${mode}`)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <Switch
            checked={keyRouting.is_fallback && !fallbackBlocked}
            disabled={busy || fallbackBlocked}
            onCheckedChange={(on) => void save({ is_fallback: on })}
            aria-describedby={fallbackBlocked ? fallbackHintId : nameId}
          />
          {msg("settings.keys.fallback")}
        </label>
      </div>
      {fallbackBlocked && (
        <span id={fallbackHintId} className="text-[0.6875rem] text-muted-foreground/70">
          {msg("settings.keys.fallback_blocked")}
        </span>
      )}
      <div className="flex flex-col gap-1">
        <label htmlFor={modelsId} className="text-[0.6875rem] text-muted-foreground">
          {msg("settings.keys.allowed_models")}
        </label>
        <Input
          id={modelsId}
          dir="ltr"
          autoComplete="off"
          placeholder={msg("settings.keys.allowed_models_placeholder")}
          value={models}
          disabled={busy}
          aria-invalid={parsed === undefined}
          aria-describedby={nameId}
          onChange={(e) => setModels(e.target.value)}
          onBlur={saveModels}
          onKeyDown={(e) => {
            if (e.key === "Enter") saveModels();
            if (e.key === "Escape") setModels(saved);
          }}
          className={cn(TOUCH_FIELD_SM, "text-xs")}
        />
        {parsed === undefined && (
          <span role="alert" className="text-[0.6875rem] text-destructive">
            {msg("settings.keys.allowed_models_invalid")}
          </span>
        )}
      </div>
    </div>
  );
}

/** Toast the verdict of a key that was just saved or re-verified. */
function toastSaved(status: KeyStatus) {
  // The vault verifies on entry, so a saved key can already come back
  // rejected; surface that honestly rather than a blanket "saved".
  if (status === "invalid") {
    toast.error(msg("settings.keys.invalid_toast"));
  } else {
    toast.success(msg("settings.keys.saved_toast"));
  }
}

/** The secret and custom endpoint fields for a new or replaced key. */
function KeyForm({
  placeholder,
  initialBaseUrl = "",
  onSubmit,
  onCancel,
}: {
  placeholder: string;
  initialBaseUrl?: string;
  onSubmit: (secret: string, apiBase: string | null) => Promise<void>;
  onCancel: () => void;
}) {
  const [secret, setSecret] = React.useState("");
  const [baseUrl, setBaseUrl] = React.useState(initialBaseUrl);
  const [saving, setSaving] = React.useState(false);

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

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") void handleSave();
    if (e.key === "Escape") onCancel();
  };

  return (
    <div className="mt-2.5 flex flex-col gap-2 animate-in fade-in-0 slide-in-from-top-1">
      <Input
        dir="ltr"
        type="password"
        autoFocus
        autoComplete="new-password"
        placeholder={placeholder}
        value={secret}
        onChange={(e) => setSecret(e.target.value)}
        onKeyDown={onKeyDown}
        className={TOUCH_FIELD_SM}
      />
      <Input
        dir="ltr"
        type="url"
        autoComplete="off"
        placeholder={msg("settings.keys.base_url_placeholder")}
        value={baseUrl}
        onChange={(e) => setBaseUrl(e.target.value)}
        onKeyDown={onKeyDown}
        className={cn(TOUCH_FIELD_SM, "text-xs")}
      />
      <p className="text-[0.6875rem] text-muted-foreground/70">
        {msg("settings.keys.base_url_hint")}
      </p>
      <KeyFormActions
        submitLabel={msg("settings.keys.save")}
        submitIcon={<FloppyDisk className="size-4" aria-hidden="true" />}
        busy={saving}
        disabled={!secret.trim() || saving}
        onSubmit={() => void handleSave()}
        onCancel={onCancel}
      />
    </div>
  );
}

/** One saved key of a provider: its tail, status, on/off switch, order and actions. */
function SavedKeyItem({
  provider,
  saved,
  canMoveUp,
  canMoveDown,
  onMove,
  onRemoved,
}: {
  provider: ByokProviderInfo;
  saved: ByokKey;
  canMoveUp: boolean;
  canMoveDown: boolean;
  onMove: (key: ByokKey, step: -1 | 1) => Promise<void>;
  /** Called after the key is removed, so focus can move off the removed item. */
  onRemoved: () => void;
}) {
  const { updateKey, verifyKey, removeKey, reordering } = useByokKeys();
  const keyRouting = React.useContext(ByokRoutingContext)?.routing?.keys.find(
    (key) => key.id === saved.id,
  );
  const { locale } = useLocale();
  const [editing, setEditing] = React.useState(false);
  const [verifying, setVerifying] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  // Names the key for each control, so a screen reader can tell two keys of
  // one provider apart.
  const nameId = React.useId();
  const upRef = React.useRef<HTMLButtonElement>(null);
  const downRef = React.useRef<HTMLButtonElement>(null);
  // The arrow to focus again once the move commits. The list moves this item
  // in the DOM in that commit, which can drop focus.
  const refocus = React.useRef<-1 | 1 | null>(null);
  React.useLayoutEffect(() => {
    const step = refocus.current;
    if (step === null) return;
    refocus.current = null;
    (step < 0 ? upRef : downRef).current?.focus();
  }, [saved.sortOrder]);
  // A move that did not change the order must not steal focus later.
  React.useLayoutEffect(() => {
    if (!busy) refocus.current = null;
  }, [busy]);

  const handleReplace = async (secret: string, apiBase: string | null) => {
    try {
      toastSaved(await updateKey(saved.id, { secret, apiBase }));
      setEditing(false);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.keys.save_failed_toast")));
    }
  };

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

  const moveLocked = busy || reordering;

  const handleMove = async (step: -1 | 1) => {
    if (moveLocked || !(step < 0 ? canMoveUp : canMoveDown)) return;
    setBusy(true);
    refocus.current = step;
    try {
      await onMove(saved, step);
    } catch {
      toast.error(msg("settings.keys.update_failed_toast"));
    } finally {
      setBusy(false);
    }
  };

  const handleVerify = async () => {
    setVerifying(true);
    try {
      const status = await verifyKey(saved.id);
      if (status === "verified") {
        toast.success(msg("settings.keys.verified_toast"));
      } else if (status === "invalid") {
        toast.error(msg("settings.keys.invalid_toast"));
      } else {
        toast.info(msg("settings.keys.unverified_toast"));
      }
    } catch {
      toast.error(msg("settings.keys.verify_failed_toast"));
    } finally {
      setVerifying(false);
    }
  };

  const handleRemove = async () => {
    try {
      await removeKey(saved.id);
      onRemoved();
      toast.success(msg("settings.keys.removed_toast"));
    } catch {
      toast.error(msg("settings.keys.remove_failed_toast"));
    }
  };

  return (
    <li
      data-key-id={saved.id}
      className={cn("rounded-md bg-muted/30 px-2.5 py-2", saved.disabled && "opacity-70")}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span id={nameId} className="flex flex-wrap items-center gap-2">
            {saved.label && (
              <span className="text-xs font-medium text-foreground">{saved.label}</span>
            )}
            <code dir="ltr" className="font-mono text-xs text-muted-foreground">
              ••••&nbsp;{saved.last4}
            </code>
            <KeyStatusPill status={saved.status} />
            {saved.disabled && (
              <StatusPill tone="pending">{msg("settings.keys.disabled")}</StatusPill>
            )}
          </span>
          {saved.apiBase && (
            <code
              dir="ltr"
              className="min-w-0 break-all font-mono text-[0.6875rem] text-muted-foreground/70"
            >
              {saved.apiBase}
            </code>
          )}
          {!editing && (
            <span className="text-[0.6875rem] text-muted-foreground/70">
              {formatMsg("settings.keys.added", { date: formatResetDate(saved.addedAt, locale) })}
            </span>
          )}
        </div>

        {!editing && (
          <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
            <Switch
              checked={!saved.disabled}
              // aria-disabled, not disabled: a disabled button drops keyboard focus.
              aria-disabled={busy}
              onCheckedChange={(on) => void handleToggle(on)}
              aria-label={msg("settings.keys.enable_toggle")}
              aria-describedby={nameId}
              className="me-1 aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
            />
            {/* aria-disabled, not disabled, and always shown: a focused arrow
                keeps focus when the key reaches the end of the list. */}
            <Button
              ref={upRef}
              variant="ghost"
              size="icon-sm"
              aria-disabled={moveLocked || !canMoveUp}
              onClick={() => void handleMove(-1)}
              className="text-muted-foreground hover:text-foreground aria-disabled:cursor-not-allowed aria-disabled:opacity-40"
              aria-label={msg("settings.keys.move_up")}
              aria-describedby={nameId}
            >
              <ArrowUp className="size-4" />
            </Button>
            <Button
              ref={downRef}
              variant="ghost"
              size="icon-sm"
              aria-disabled={moveLocked || !canMoveDown}
              onClick={() => void handleMove(1)}
              className="text-muted-foreground hover:text-foreground aria-disabled:cursor-not-allowed aria-disabled:opacity-40"
              aria-label={msg("settings.keys.move_down")}
              aria-describedby={nameId}
            >
              <ArrowDown className="size-4" />
            </Button>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  disabled={verifying}
                  onClick={handleVerify}
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("settings.keys.verify")}
                  aria-describedby={nameId}
                >
                  {verifying ? (
                    <CircleNotch
                      className="animate-spin motion-reduce:animate-none"
                      aria-hidden="true"
                    />
                  ) : (
                    <SealCheck className="size-4" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent>
                {verifying ? msg("settings.keys.verifying") : msg("settings.keys.verify")}
              </TooltipContent>
            </Tooltip>
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={() => setEditing(true)}
              className="text-muted-foreground hover:text-foreground"
              autoTooltip={false}
              aria-label={msg("settings.keys.replace")}
              aria-describedby={nameId}
            >
              <PencilSimple className="size-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              onClick={handleRemove}
              className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
              autoTooltip={false}
              aria-label={msg("settings.keys.remove")}
              aria-describedby={nameId}
            >
              <Trash className="size-4" />
            </Button>
          </div>
        )}
      </div>

      {!editing && keyRouting && <KeyRoutingControls keyRouting={keyRouting} nameId={nameId} />}

      {editing && (
        <KeyForm
          placeholder={provider.placeholder}
          initialBaseUrl={saved.apiBase ?? ""}
          onSubmit={handleReplace}
          onCancel={() => setEditing(false)}
        />
      )}
    </li>
  );
}

function ProviderKeyRow({
  provider,
  finishingOAuth = false,
}: {
  provider: ByokProviderInfo;
  /** True while a "Continue with OpenRouter" sign-in finishes for this row. */
  finishingOAuth?: boolean;
}) {
  const { keys, keysFor, addKey, reorderKeys, openrouterOAuthAvailable } = useByokKeys();
  const saved = keysFor(provider.slug);
  const hasKeys = saved.length > 0;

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
    try {
      toastSaved(await addKey(provider.slug, secret, { apiBase }));
      setAdding(false);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.keys.save_failed_toast")));
    }
  };

  const handleMove = async (key: ByokKey, step: -1 | 1) => {
    const ids = swapWithNeighbour(keys, key.id, step);
    if (ids) await reorderKeys(ids);
  };

  const addLabel = msg(hasKeys ? "settings.keys.add_another" : "settings.keys.add");

  return (
    <div className="rounded-lg border border-border/50 px-3 py-2.5">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <ProviderLogo slug={provider.slug} size={24} />
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="text-sm font-medium text-foreground">{provider.label}</span>
            {saved.length > 1 && (
              <span className="text-[0.6875rem] text-muted-foreground/70">
                {msg("settings.keys.order_hint")}
              </span>
            )}
          </div>
        </div>

        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          {offerOAuth && !hasKeys && !adding && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon-sm"
                  onClick={handleOAuth}
                  disabled={oauthBusy}
                  aria-busy={oauthBusy}
                  className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
                  aria-label={msg("settings.keys.openrouter_oauth")}
                >
                  {oauthBusy ? (
                    <CircleNotch className="size-3.5 animate-spin" />
                  ) : (
                    <SignIn className="size-3.5" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent>{msg("settings.keys.openrouter_oauth")}</TooltipContent>
            </Tooltip>
          )}
          {!adding && !finishingOAuth && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  ref={addRef}
                  variant="ghost"
                  size="icon-sm"
                  onClick={() => setAdding(true)}
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={addLabel}
                >
                  {hasKeys ? <Plus className="size-4" /> : <Key className="size-4" />}
                </Button>
              </TooltipTrigger>
              <TooltipContent>{addLabel}</TooltipContent>
            </Tooltip>
          )}
        </div>
      </div>

      {hasKeys && (
        <ul className="mt-2 flex flex-col gap-1.5">
          {saved.map((key, i) => (
            <SavedKeyItem
              key={key.id}
              provider={provider}
              saved={key}
              canMoveUp={i > 0}
              canMoveDown={i < saved.length - 1}
              onMove={handleMove}
              onRemoved={() => addRef.current?.focus()}
            />
          ))}
        </ul>
      )}

      {adding && (
        <KeyForm
          placeholder={provider.placeholder}
          onSubmit={handleAdd}
          onCancel={() => setAdding(false)}
        />
      )}
    </div>
  );
}

/**
 * BYOK provider-key manager — lives in the Settings "Providers" tab.
 *
 * Each major provider gets a row with all its saved keys, in key order. A key
 * can be added, verified, replaced, turned off, moved, or removed; runs use the
 * provider's first key that is on. The secret is entered once and never shown again (only its masked tail),
 * and the privacy line states the encrypt-at-rest guarantee up front. This is
 * the in-app home referenced by the model picker's BYOK mode.
 */
export function ByokKeysSection() {
  useByokErrorParam();
  const finishingOpenRouter = useOpenRouterFinishFragment();
  const routing = useByokRoutingState();
  return (
    <ByokRoutingContext.Provider value={routing}>
      <div data-setup="model-keys" className="space-y-3">
        <p className="text-xs text-muted-foreground">
          {/* The local backend runs models only on a saved OpenRouter key and bills no Skynet balance for them. */}
          {msg(isLocalMode() ? "settings.keys.description_local" : "settings.keys.description")}
        </p>

        <AccountByokOnlySwitch />

        <div className="flex flex-col gap-2">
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
