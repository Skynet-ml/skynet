"use client";

/*
 * Cookie import for the built-in browser: the first-run card, the import dialog
 * (pick a browser profile, consent, pick sites, manage imported sites) and the
 * clear-data confirm. The desktop main process does the reading; this file only
 * talks to it through the preload bridge and never sees a cookie value.
 */

import * as React from "react";

import { toast } from "react-toastify";

import { useWait } from "@/shared/hooks/use-wait";
import { DEFAULT_PROFILE, useBrowserPrefs } from "@/shared/lib/browser-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Fingerprint, Globe, GoogleChromeLogo } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";

import {
  defaultChecked,
  type BrowserBridge,
  type ImportErrorCode,
  type ImportInfo,
  type ImportRecord,
  type ImportSite,
  type ImportSource,
} from "./browser-state";
import { SearchInput } from "@/shared/ui/search-input";

/** The first-run card hides itself after this long on screen. */
const CARD_TIMEOUT_MS = 4 * 60 * 1000;

/** Read what the import needs; `refresh` reads it again after a change. */
export function useImportInfo(bridge: BrowserBridge): [ImportInfo | null, () => void] {
  const [info, setInfo] = React.useState<ImportInfo | null>(null);
  const refresh = React.useCallback(() => {
    if (!bridge.importInfo) return;
    void bridge
      .importInfo()
      .then(setInfo)
      .catch(() => setInfo({ supported: false }));
  }, [bridge]);
  React.useEffect(refresh, [refresh]);
  return [info, refresh];
}

/** A small logo for a browser. Only Chrome has its own icon in the set. */
function BrowserLogo({ browser, className }: { browser: string; className?: string }) {
  const Icon = browser === "chrome" ? GoogleChromeLogo : Globe;
  return <Icon aria-hidden className={cn("size-4 shrink-0", className)} />;
}

/**
 * The first-run card over the browser pane: it offers the import once a browser
 * profile exists. "Not now", or Esc inside the card, snoozes it; it hides itself
 * after 4 minutes. It shows on its own, so it never takes the focus: the user may
 * be typing in the chat.
 */
export function ImportCard({
  onImport,
  onSnooze,
  onTimeout,
}: {
  onImport: () => void;
  onSnooze: () => void;
  onTimeout: () => void;
}) {
  const titleId = React.useId();
  React.useEffect(() => {
    const timer = setTimeout(onTimeout, CARD_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [onTimeout]);
  return (
    <div className="absolute inset-0 z-20 grid place-items-center bg-black/40 p-4">
      <div
        role="dialog"
        aria-labelledby={titleId}
        onKeyDown={(event) => {
          if (event.key === "Escape") onSnooze();
        }}
        className="w-full max-w-[30rem] rounded-xl border border-border bg-background p-6 shadow-[var(--shadow-float)]"
      >
        <h2 id={titleId} className="text-base! font-semibold!">
          {msg("agent.browser.card_title")}
        </h2>
        <p className="mt-1.5 text-sm text-muted-foreground">{msg("agent.browser.card_body")}</p>
        <ul className="mt-3 list-disc space-y-1 ps-5 text-sm text-muted-foreground">
          <li>{msg("agent.browser.card_point_cookies")}</li>
          <li>{msg("agent.browser.card_point_choose")}</li>
          <li>{msg("agent.browser.card_point_local")}</li>
        </ul>
        <div className="mt-5 grid grid-cols-2 gap-2">
          <Button
            type="button"
            variant="outline"
            className="w-full justify-center"
            onClick={onSnooze}
          >
            {msg("agent.browser.card_later")}
          </Button>
          <Button type="button" className="w-full justify-center" onClick={onImport}>
            {msg("agent.browser.card_import")}
          </Button>
        </div>
      </div>
    </div>
  );
}

const SITE_BONES = ["w-2/5", "w-1/2", "w-1/3", "w-3/5", "w-2/5", "w-1/2"];

/** The bones of the sites screen: the search field, the select-all row and the list. */
function SiteBones() {
  return (
    <div className="flex flex-col gap-2">
      <Bone className="h-8 w-full" />
      <div className="flex h-4 items-center justify-between">
        <Bone className="h-3 w-20" />
        <Bone className="h-3 w-12" />
      </div>
      <div dir="ltr" className="rounded-md border border-border">
        {SITE_BONES.map((width, i) => (
          <div key={i} className="flex h-8 items-center gap-2 px-3">
            <Bone className="size-3.5 rounded-sm" />
            <Bone className={cn("h-3.5", width)} />
          </div>
        ))}
      </div>
    </div>
  );
}

/** The message for a failed import, in the user's language. */
function errorText(code: ImportErrorCode, browser: string): string {
  switch (code) {
    case "keychain":
      return formatMsg("agent.browser.error_keychain", { browser });
    case "nostore":
      return formatMsg("agent.browser.error_nostore", { browser });
    case "locked":
      return formatMsg("agent.browser.error_locked", { browser });
    case "eperm":
      return formatMsg("agent.browser.error_eperm", { browser });
    case "timeout":
      return msg("agent.browser.error_timeout");
    case "policy":
      return msg("agent.browser.error_policy");
    default:
      return formatMsg("agent.browser.error_failed", { browser });
  }
}

const KIND_LABEL = {
  bank: "agent.browser.kind_bank",
  email: "agent.browser.kind_email",
  signin: "agent.browser.kind_signin",
} as const;

/** "list" opens straight on the site list of the last-used profile, after its consent. */
export type ImportScreen = "choose" | "list" | "manage";

interface SiteList {
  ticket: string;
  browserName: string;
  profileName: string;
  sites: ImportSite[];
}

/**
 * The import dialog. Screen 1 picks a browser profile; a native consent comes
 * before the site list; screen 2 picks the sites; the manage screen removes them.
 */
export function ImportDialog({
  bridge,
  info,
  open,
  start,
  onOpenChange,
  onChanged,
}: {
  bridge: BrowserBridge;
  info: ImportInfo;
  open: boolean;
  start: ImportScreen;
  onOpenChange: (open: boolean) => void;
  onChanged: () => void;
}) {
  const sources = React.useMemo(() => info.sources ?? [], [info.sources]);
  const [screen, setScreen] = React.useState<"choose" | "loading" | "waiting" | "sites" | "manage">(
    start === "list" ? "loading" : start,
  );
  const [sourceId, setSourceId] = React.useState("");
  const [error, setError] = React.useState<{ code: ImportErrorCode; browser: string } | null>(null);
  const [list, setList] = React.useState<SiteList | null>(null);
  const [picked, setPicked] = React.useState<ReadonlySet<string>>(new Set());
  const [filter, setFilter] = React.useState("");
  const [pending, setPending] = React.useState(false);
  const [records, setRecords] = React.useState<ImportRecord[]>(info.records ?? []);

  const source = sources.find((s) => s.id === sourceId) ?? null;
  const { profiles, defaultProfile } = useBrowserPrefs();
  // The incognito profile keeps nothing, so an import into it would be lost.
  const targets = [
    { id: DEFAULT_PROFILE, name: msg("agent.browser.profile_default") },
    ...(info.profiles ? profiles : []),
  ];
  const [targetId, setTargetId] = React.useState(DEFAULT_PROFILE);
  const target = targets.find((t) => t.id === targetId) ?? targets[0]!;
  const choice = targets.length > 1;
  // The user's answer to the consent dialog is part of this wait, so it teaches nothing.
  const wait = useWait({
    key: "browser-import-sites",
    active: open && screen === "loading",
    failed: true,
  });

  const listSites = async (from: ImportSource | null) => {
    if (!from || !bridge.importSites) {
      setScreen("choose");
      return;
    }
    const browser = from.browserName;
    setError(null);
    setPending(true);
    if (info.touchId) setScreen("waiting");
    try {
      const result = await bridge.importSites(from.id, {
        message: formatMsg("agent.browser.consent_message", { browser }),
        detail: [
          formatMsg("agent.browser.consent_detail", { browser }),
          ...(choice ? [formatMsg("agent.browser.consent_into", { profile: target.name })] : []),
        ].join("\n\n"),
        ok: msg("agent.browser.consent_continue"),
        cancel: msg("shared.agent.cancel"),
        // Touch ID shows only this text.
        reason: choice
          ? formatMsg("agent.browser.consent_reason_into", { browser, profile: target.name })
          : formatMsg("agent.browser.consent_reason", { browser }),
        ...(choice && { profile: target.id }),
      });
      if ("ticket" in result) {
        setList(result);
        setPicked(new Set(result.sites.filter(defaultChecked).map((s) => s.site)));
        setFilter("");
        setScreen("sites");
        return;
      }
      // A "No" to the consent that the card asked for ends the import.
      if ("cancelled" in result && start === "list") {
        onOpenChange(false);
        return;
      }
      if ("error" in result) setError({ code: result.error, browser });
      setScreen("choose");
    } catch {
      setError({ code: "failed", browser });
      setScreen("choose");
    } finally {
      setPending(false);
    }
  };

  React.useEffect(() => {
    if (!open) return;
    setScreen(start === "list" ? "loading" : start);
    setError(null);
    setList(null);
    setFilter("");
    setPending(false);
    setRecords(info.records ?? []);
    const first = sources.find((s) => s.id === info.lastSource) ?? sources[0];
    setSourceId(first?.id ?? "");
    setTargetId(defaultProfile);
    if (start === "list") {
      // With more than one profile, the user picks where the sign-ins go before the consent.
      if (first && !choice) void listSites(first);
      else setScreen("choose");
    }
    // Only a new opening resets the dialog; later info updates keep the screen.
  }, [open, start]);

  const runImport = async () => {
    if (!list || !bridge.importRun) return;
    const browser = list.browserName;
    setPending(true);
    try {
      const result = await bridge.importRun(list.ticket, [...picked]);
      if ("error" in result) {
        // The ticket is spent, so a retry starts again from screen 1.
        setError({ code: result.error, browser });
        setScreen("choose");
        return;
      }
      if (result.sites.length) {
        toast.success(formatMsg("agent.browser.result_done", { count: result.sites.length }));
      } else if (!result.failedSites.length) {
        toast.info(formatMsg("agent.browser.result_none", { browser }));
      }
      if (result.failedSites.length) {
        toast.warning(formatMsg("agent.browser.result_partial", { site: result.failedSites[0]! }));
      }
      onChanged();
      onOpenChange(false);
    } catch {
      setError({ code: "failed", browser });
      setScreen("choose");
    } finally {
      setPending(false);
    }
  };

  const remove = async (sites: Parameters<NonNullable<BrowserBridge["importRemove"]>>[0]) => {
    if (!bridge.importRemove) return;
    setPending(true);
    try {
      setRecords(await bridge.importRemove(sites));
      onChanged();
    } catch {
      toast.error(msg("errors.generic"));
    } finally {
      setPending(false);
    }
  };

  const shownSites = (list?.sites ?? []).filter((s) =>
    s.site.includes(filter.trim().toLowerCase()),
  );
  const allShownPicked = shownSites.length > 0 && shownSites.every((s) => picked.has(s.site));
  const toggle = (site: string) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(site)) next.delete(site);
      else next.add(site);
      return next;
    });
  const toggleShown = () =>
    setPicked((prev) => {
      const next = new Set(prev);
      for (const s of shownSites) {
        if (allShownPicked) next.delete(s.site);
        else next.add(s.site);
      }
      return next;
    });
  const date = new Intl.DateTimeFormat(getActiveIntlLocale(), { dateStyle: "medium" });

  let body: React.ReactNode;
  if (screen === "loading") {
    body = (
      <>
        <DialogHeader>
          <DialogTitle>{msg("agent.browser.import_title")}</DialogTitle>
        </DialogHeader>
        <div className={cn("flex flex-col items-center gap-4", wait && "py-10")}>
          <LoadingState
            wait={wait}
            srLabel={msg("agent.browser.import_loading")}
            skeleton={<SiteBones />}
            className="py-0"
          />
          <WaitProgress wait={wait} label={msg("agent.browser.import_loading")} />
        </div>
      </>
    );
  } else if (screen === "waiting") {
    body = (
      <>
        <DialogHeader>
          <DialogTitle>{msg("agent.browser.import_title")}</DialogTitle>
        </DialogHeader>
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Fingerprint aria-hidden className="size-5" />
          {msg("agent.browser.import_touch_id")}
        </p>
      </>
    );
  } else if (screen === "sites" && list) {
    body = (
      <>
        <DialogHeader>
          <DialogTitle>{msg("agent.browser.sites_title")}</DialogTitle>
          <DialogDescription>
            {formatMsg("agent.browser.sites_description", {
              browser: list.browserName,
              profile: list.profileName,
            })}
            {choice && ` ${formatMsg("agent.browser.consent_into", { profile: target.name })}`}
          </DialogDescription>
        </DialogHeader>
        {list.sites.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {formatMsg("agent.browser.sites_empty", { browser: list.browserName })}
          </p>
        ) : (
          <div className="flex min-w-0 flex-col gap-2">
            <SearchInput
              size="sm"
              onClear={() => setFilter("")}
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
              placeholder={msg("agent.browser.import_filter")}
              aria-label={msg("agent.browser.import_filter")}
            />
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={allShownPicked}
                  disabled={!shownSites.length}
                  onChange={toggleShown}
                  className="accent-primary-fill"
                />
                {msg("agent.browser.sites_select_all")}
              </label>
              <span className="tabular-nums">
                {formatMsg("agent.browser.sites_count", {
                  selected: picked.size,
                  total: list.sites.length,
                })}
              </span>
            </div>
            {shownSites.length === 0 ? (
              <p className="text-sm text-muted-foreground">{msg("agent.browser.sites_no_match")}</p>
            ) : (
              <ul dir="ltr" className="max-h-64 overflow-y-auto rounded-md border border-border">
                {shownSites.map(({ site, kind }) => (
                  <li key={site}>
                    <label className="flex cursor-pointer items-center gap-2 px-3 py-1.5 text-sm hover:bg-accent">
                      <input
                        type="checkbox"
                        checked={picked.has(site)}
                        onChange={() => toggle(site)}
                        className="accent-primary-fill"
                      />
                      <span className="min-w-0 flex-1 truncate">{site}</span>
                      {kind && (
                        <span className="bg-[var(--surface-2)] px-2 py-0.5 text-[11px] text-muted-foreground">
                          {msg(KIND_LABEL[kind])}
                        </span>
                      )}
                    </label>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={() => setScreen("choose")}
            disabled={pending}
          >
            {msg("agent.browser.sites_back")}
          </Button>
          <Button
            type="button"
            onClick={() => void runImport()}
            disabled={pending || picked.size === 0}
            aria-busy={pending || undefined}
          >
            {pending && <Spinner name="browser-import-run" idle={null} className="size-4" />}
            {picked.size === 0
              ? msg("agent.browser.sites_choose")
              : msg("agent.browser.import_action")}
          </Button>
        </DialogFooter>
      </>
    );
  } else if (screen === "manage") {
    body = (
      <>
        <DialogHeader>
          <DialogTitle>{msg("agent.browser.manage_title")}</DialogTitle>
          <DialogDescription>{msg("agent.browser.manage_description")}</DialogDescription>
        </DialogHeader>
        <ul dir="ltr" className="max-h-64 overflow-y-auto rounded-md border border-border">
          {records.map((record) => (
            <li
              key={`${record.profile ?? DEFAULT_PROFILE} ${record.site}`}
              className="flex items-center gap-2 px-3 py-1.5 text-sm"
            >
              <Globe aria-hidden className="size-4 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate">{record.site}</span>
              {choice && (
                <bdi className="max-w-28 truncate text-xs text-muted-foreground">
                  {targets.find((t) => t.id === (record.profile ?? DEFAULT_PROFILE))?.name}
                </bdi>
              )}
              <span className="text-xs text-muted-foreground">
                {formatMsg("agent.browser.manage_imported", {
                  date: date.format(new Date(record.importedAt)),
                })}
              </span>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={pending}
                aria-label={formatMsg("agent.browser.manage_remove_site", { site: record.site })}
                onClick={() =>
                  void remove(
                    info.profiles
                      ? { sites: [record.site], profile: record.profile ?? DEFAULT_PROFILE }
                      : [record.site],
                  )
                }
              >
                {msg("agent.browser.manage_remove")}
              </Button>
            </li>
          ))}
        </ul>
        <DialogFooter>
          {records.length > 1 && (
            <Button
              type="button"
              variant="ghost"
              className="me-auto"
              disabled={pending}
              onClick={() => void remove(null)}
            >
              {msg("agent.browser.manage_remove_all")}
            </Button>
          )}
          <Button type="button" variant="outline" onClick={() => setScreen("choose")}>
            {msg("agent.browser.manage_more")}
          </Button>
          <Button type="button" onClick={() => onOpenChange(false)}>
            {msg("agent.browser.manage_done")}
          </Button>
        </DialogFooter>
      </>
    );
  } else {
    body = (
      <>
        <DialogHeader>
          <DialogTitle>{msg("agent.browser.import_title")}</DialogTitle>
        </DialogHeader>
        <div className="flex flex-col gap-1.5">
          <span className="text-sm font-medium">{msg("agent.browser.import_from")}</span>
          <Select value={sourceId} onValueChange={setSourceId} disabled={pending || !sources.length}>
            <SelectTrigger className="w-full" aria-label={msg("agent.browser.import_from")}>
              <SelectValue placeholder={msg("agent.browser.import_choose_browser")} />
            </SelectTrigger>
            <SelectContent>
              {sources.map((s) => (
                <SelectItem key={s.id} value={s.id}>
                  <BrowserLogo browser={s.browser} />
                  {`${s.browserName} · ${s.profileName}`}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {choice && (
          <div className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{msg("agent.browser.import_into")}</span>
            <Select value={target.id} onValueChange={setTargetId} disabled={pending}>
              <SelectTrigger className="w-full" aria-label={msg("agent.browser.import_into")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {targets.map((t) => (
                  <SelectItem key={t.id} value={t.id}>
                    <bdi>{t.name}</bdi>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
        {error && (
          <div
            role="alert"
            className="rounded-md border border-border bg-[var(--surface-2)] p-3 text-sm"
          >
            {errorText(error.code, error.browser)}
            {error.code === "eperm" && bridge.openPrivacySettings && (
              <button
                type="button"
                className="mt-1 block text-primary underline-offset-2 hover:underline"
                onClick={() => void bridge.openPrivacySettings!()}
              >
                {msg("agent.browser.open_settings")}
              </button>
            )}
          </div>
        )}
        <div className="space-y-1 text-xs text-muted-foreground">
          <p>{msg("agent.browser.import_local")}</p>
          {source && (
            <p>{formatMsg("agent.browser.import_mac_password", { browser: source.browserName })}</p>
          )}
        </div>
        <DialogFooter>
          {records.length > 0 && (
            <button
              type="button"
              className="me-auto text-sm text-muted-foreground underline-offset-2 hover:underline"
              onClick={() => setScreen("manage")}
            >
              {msg("agent.browser.import_manage")}
            </button>
          )}
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
            disabled={pending}
          >
            {msg("shared.agent.cancel")}
          </Button>
          <Button
            type="button"
            onClick={() => void listSites(source)}
            disabled={pending || !source}
            aria-busy={pending || undefined}
          >
            {pending && <Spinner name="browser-import-list" idle={null} className="size-4" />}
            {sources.length
              ? msg("agent.browser.import_action")
              : msg("agent.browser.import_no_browser")}
          </Button>
        </DialogFooter>
      </>
    );
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !pending && onOpenChange(next)}>
      <DialogContent className="sm:max-w-[28rem]">{body}</DialogContent>
    </Dialog>
  );
}

/** Confirm, then delete the built-in browser's cookies, site data and cache. */
export function ClearDataDialog({
  bridge,
  open,
  onOpenChange,
  onCleared,
}: {
  bridge: BrowserBridge;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCleared: () => void;
}) {
  const [pending, setPending] = React.useState(false);
  const clear = async () => {
    setPending(true);
    try {
      await bridge.clearData!();
      toast.success(msg("agent.browser.clear_done"));
      onCleared();
      onOpenChange(false);
    } catch {
      toast.error(msg("errors.generic"));
    } finally {
      setPending(false);
    }
  };
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      variant="danger"
      title={msg("agent.browser.clear_title")}
      description={msg("agent.browser.clear_body")}
      confirmLabel={msg("agent.browser.clear_confirm")}
      cancelLabel={msg("shared.agent.cancel")}
      onConfirm={() => void clear()}
      pending={pending}
    />
  );
}
