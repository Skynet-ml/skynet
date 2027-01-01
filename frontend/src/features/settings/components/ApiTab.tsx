"use client";

import * as React from "react";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";

import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { generateApiToken, getApiToken, revokeApiToken, type ApiTokenInfo } from "@/shared/lib/api";
import { docsPathForLocale } from "@/shared/lib/locale";
import { msg } from "@/shared/lib/messages";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { userErrorMessage } from "@/shared/lib/user-error";
import { useLocale } from "@/shared/providers";
import {
  ArrowSquareOut,
  BookOpen,
  CalendarBlank,
  Clock,
  Info,
  Key,
  Trash,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { Separator } from "@/shared/ui/primitives/separator";
import { SettingsRow } from "@/shared/ui/settings-row";
import { IconButtonBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { CopyLine } from "./CopyLine";
import { McpServers, prefetchMcpServers } from "./McpServers";

// The token's last four characters and dates only; the full token never comes back after it is made.
const API_TOKEN_KEY = "settings:api-token";
const readApiToken = timedRead(API_TOKEN_KEY, getApiToken);
// With no backend auth the tab reads nothing, under its own key.
const NO_AUTH_KEY = "settings:api-token:no-auth";
const readNoToken = () => Promise.resolve(null);

/** Start the reads of the tab before it opens, so the tab shows them at once. */
export function prefetchApiTab(): void {
  prefetchMcpServers();
  void prefetchResource(API_TOKEN_KEY, readApiToken).catch(() => undefined);
}

function ApiKeyCard() {
  const { data: session } = useSession();
  const { locale } = useLocale();
  const hasAuth = !!session?.backendAccessToken;
  // The kept answer shows at once; the read below joins this hook's read and keeps the error text.
  const { data: cachedInfo, set: setInfo } = useCachedResource<ApiTokenInfo | null>(
    hasAuth ? API_TOKEN_KEY : NO_AUTH_KEY,
    hasAuth ? readApiToken : readNoToken,
  );
  const info = cachedInfo ?? null;
  const [loaded, setLoaded] = React.useState(cachedInfo !== undefined);
  const [busy, setBusy] = React.useState(false);
  const [revealed, setRevealed] = React.useState<string | null>(null);
  const [loadError, setLoadError] = React.useState<string | null>(null);
  const wait = useFirstLoadWait(API_TOKEN_KEY, hasAuth && !loaded, loadError !== null);

  // A failed passive load (most often the backend being unreachable) surfaces as
  // a calm inline banner rather than an error toast — the token panel is not
  // critical enough to interrupt, and a toast on tab-open reads as a bug. Toasts
  // stay reserved for the user-initiated generate/revoke actions below.
  const load = React.useCallback(async () => {
    if (!hasAuth) {
      setLoaded(true);
      return;
    }
    setLoadError(null);
    try {
      await prefetchResource(API_TOKEN_KEY, readApiToken);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoaded(true);
    }
  }, [hasAuth]);

  React.useEffect(() => {
    void load();
  }, [load]);

  const handleGenerate = React.useCallback(async () => {
    setBusy(true);
    try {
      const created = await generateApiToken();
      setRevealed(created.token);
      setInfo({ last4: created.last4, created_at: created.created_at, last_used_at: null });
      toast.success(msg("settings.api.generated_toast"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.api.generate_failed")));
    } finally {
      setBusy(false);
    }
  }, [setInfo]);

  const handleRevoke = React.useCallback(async () => {
    setBusy(true);
    try {
      await revokeApiToken();
      setInfo(null);
      setRevealed(null);
      toast.success(msg("settings.api.revoked_toast"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.api.revoke_failed")));
    } finally {
      setBusy(false);
    }
  }, [setInfo]);

  const formatTimestamp = (iso: string) => new Date(iso).toLocaleString(getActiveIntlLocale());
  const docsUrl = `${getRuntimeEnv().apiUrl}/scalar`;
  // The Mac app shows the API reference in a popup: its window opens only app pages.
  const local = isLocalMode();
  const [referenceOpen, setReferenceOpen] = React.useState(false);

  if (!hasAuth) {
    return <InlineErrorRow message={msg("settings.api.auth_missing")} />;
  }

  return (
    <div className="space-y-1">
      {loadError && <InlineErrorRow message={loadError} />}

      <LoadingArea wait={wait}>
        <SettingsRow inline icon={Key} label={msg("settings.api.title")}>
          {!loaded && (
            <IconButtonBone className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]" />
          )}
          {loaded &&
            !revealed &&
            (info ? (
              <TooltipButton tooltip={msg("settings.api.revoke")}>
                <Button
                  size="icon-sm"
                  variant="plain"
                  disabled={busy}
                  onClick={handleRevoke}
                  className="size-[44px] text-destructive hover:text-destructive sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
                  aria-label={msg("settings.api.revoke")}
                >
                  <Trash className="size-4 group-hover/btn:-rotate-12" />
                </Button>
              </TooltipButton>
            ) : (
              <TooltipButton tooltip={msg("settings.api.generate")}>
                <Button
                  variant="plain"
                  size="icon-sm"
                  disabled={busy}
                  aria-busy={busy || undefined}
                  onClick={handleGenerate}
                  className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
                  aria-label={msg("settings.api.generate")}
                >
                  {busy ? <Spinner name="api-token-generate" idle={<Key className="size-3.5 group-hover/btn:-rotate-45" />} /> : <Key className="size-3.5 group-hover/btn:-rotate-45" />}
                </Button>
              </TooltipButton>
            ))}
        </SettingsRow>
      </LoadingArea>

      {revealed && (
        <div className="mb-3 space-y-2 rounded-md border border-primary-fill/40 bg-background px-3 py-3">
          <div className="flex items-start gap-1.5 text-xs text-[#7A1E13] dark:text-[#ffb2a0]">
            <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
            <span>{msg("settings.api.reveal_warning")}</span>
          </div>
          <CopyLine text={revealed} />
          <Button variant="outline" size="sm" onClick={() => setRevealed(null)} className="w-full">
            {msg("settings.api.done")}
          </Button>
        </div>
      )}

      {loaded && !revealed && info && (
        <div className="mb-3 space-y-2 rounded-md border border-border/50 px-3 py-3 text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="flex shrink-0 items-center gap-1.5 text-muted-foreground">
              <Key className="size-3.5 shrink-0" aria-hidden="true" />
              {msg("settings.api.active_label")}
            </span>
            <code dir="ltr" className="font-mono text-foreground">
              {msg("settings.api.token_masked", { last4: info.last4 })}
            </code>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="flex shrink-0 items-center gap-1.5 text-muted-foreground">
              <CalendarBlank className="size-3.5 shrink-0" aria-hidden="true" />
              {msg("settings.api.created")}
            </span>
            <span dir="ltr">{formatTimestamp(info.created_at)}</span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="flex shrink-0 items-center gap-1.5 text-muted-foreground">
              <Clock className="size-3.5 shrink-0" aria-hidden="true" />
              {msg("settings.api.last_used")}
            </span>
            <span dir="ltr">
              {info.last_used_at
                ? formatTimestamp(info.last_used_at)
                : msg("settings.api.never_used")}
            </span>
          </div>
        </div>
      )}

      <SettingsRow
        inline
        icon={BookOpen}
        label={msg("settings.api.docs_label")}
        description={msg("settings.api.docs_description")}
      >
        <TooltipButton tooltip={msg("settings.api.docs_action")}>
          <Button
            variant="plain"
            size="icon-sm"
            asChild
            className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
            aria-label={msg("settings.api.docs_action")}
            onClick={local ? () => setReferenceOpen(true) : undefined}
          >
            {local ? (
              <button type="button">
                <ArrowSquareOut className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" />
              </button>
            ) : (
              <a href={docsUrl} target="_blank" rel="noopener noreferrer">
                <ArrowSquareOut className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" />
              </a>
            )}
          </Button>
        </TooltipButton>
      </SettingsRow>
      {local && (
        <Dialog open={referenceOpen} onOpenChange={setReferenceOpen}>
          <DialogContent
            aria-describedby={undefined}
            // pt-14 keeps a band for the close X above the page, as in Downloads.
            className="h-[calc(100dvh-4rem)] w-[calc(100vw-2rem)] gap-0 overflow-hidden p-0 pt-14 sm:max-w-6xl"
          >
            <DialogTitle className="sr-only">{msg("settings.api.docs_label")}</DialogTitle>
            {referenceOpen && (
              <iframe src={docsUrl} title={msg("settings.api.docs_label")} className="size-full border-0 border-t border-border" />
            )}
          </DialogContent>
        </Dialog>
      )}

      <SettingsRow
        inline
        icon={BookOpen}
        label={msg("settings.api.guide_label")}
        description={msg("settings.api.guide_description")}
      >
        <TooltipButton tooltip={msg("settings.api.guide_action")}>
          <Button
            variant="plain"
            size="icon-sm"
            asChild
            className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
            aria-label={msg("settings.api.guide_action")}
          >
            <a
              href={docsPathForLocale(locale, "api")}
              target="_blank"
              rel="noopener noreferrer"
            >
              <ArrowSquareOut className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" />
            </a>
          </Button>
        </TooltipButton>
      </SettingsRow>
    </div>
  );
}

/** Settings > API & MCP: everything that an outside program needs to use Skynet. */
export function ApiTab() {
  return (
    <div>
      <ApiKeyCard />
      <Separator className="my-4 bg-border/40" />
      <McpServers />
    </div>
  );
}
