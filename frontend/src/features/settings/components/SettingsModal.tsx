"use client";

import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { cn } from "@/shared/lib/utils";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { EmptyState } from "@/shared/ui/empty-state";
import { StorageUsageBar } from "@/shared/ui/progress-bar";
import * as React from "react";
import Link from "next/link";
import { useTableSort } from "@/shared/hooks/use-table-sort";
import { useWait } from "@/shared/hooks/use-wait";
import { useAfterPaint } from "@/shared/lib/use-after-paint";
import {
  prefetchResource,
  useCachedResource,
  useResourceAccount,
} from "@/shared/hooks/use-cached-resource";
import { sessionIdentity } from "@/shared/lib/session-identity";
import { createPortal } from "react-dom";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";
import { motion, useReducedMotion } from "motion/react";
import {
  ArrowUpRight,
  BookOpen,
  CalendarBlank,
  CaretRight,
  Clock,
  Columns,
  FastForward,
  GithubLogo,
  Scroll,
  Key,
  ArrowSquareOut,
  HardDrive,
  Translate,
  PencilSimple,
  Plus,
  ShieldCheck,
  Sparkle,
  Table as TableIcon,
  Trash,
  User,
  Info,
  X,
} from "@/shared/ui/icons";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/shared/ui/primitives/tabs";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Button } from "@/shared/ui/primitives/button";
import { CopyButton } from "@/shared/ui/copy-button";
import { WalletTab, UsageTab, ByokKeysSection } from "@/features/billing";
import { ConnectorsTab, SavedSecretsSection, prefetchSavedSecrets } from "@/features/connectors";
import { CliSettingsTab } from "@/features/local-runtime";
import { LocalCliUsagePanel } from "@/features/local-usage";
import { AdminDashboard } from "@/features/dashboard";
import { ExperienceLevelControl } from "@/features/experience";
import { Input } from "@/shared/ui/primitives/input";
import { NumberInput } from "@/shared/ui/number-input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableInline,
  TableRow,
} from "@/shared/ui/primitives/table";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/shared/ui/primitives/sheet";
import {
  ColumnHeader,
  ResetColumnsButton,
  ResetFiltersButton,
  useColumnFilters,
  useColumnResize,
} from "@/shared/ui/excel-filter";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { ExportTableMenu } from "@/shared/ui/export-table-menu";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { formatStorageSize } from "@/shared/lib/formatters";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { useLocale } from "@/shared/providers";
import { docsPathForLocale } from "@/shared/lib/locale";
import { SOURCE_CODE_URL } from "@/features/legal/legal-config";
import { LegalDialog, type LegalDialogKind } from "@/features/legal/LegalDialog";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { LanguageSwitcher } from "@/shared/ui/language-switcher";
import { HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";
import {
  deleteStorageQuotaOverride,
  generateApiToken,
  getApiToken,
  getStorageQuotaOverrides,
  revokeApiToken,
  searchAdminUsers,
  setStorageQuotaOverride,
  type ApiTokenInfo,
  type DirectoryUserMatch,
  type StorageQuotaOverride,
} from "@/shared/lib/api";

import { cancelHeldDeletes } from "@/shared/ui/undo-delete";
import { useSettingsModal } from "../hooks/use-settings-modal";
import { AdminMetricsCard } from "./AdminMetricsCard";
import { NotificationsTab, prefetchNotifications } from "./NotificationsTab";
import { ChatTab } from "./ChatTab";
import { CodeTab } from "./CodeTab";
import { PrivacyTab, prefetchModelPrivacy } from "./PrivacyTab";
import { ColorThemeControl } from "./ColorThemeControl";
import { CustomThemeNote } from "./CustomThemeNote";
import { PrefSwitch } from "./PrefRows";
import { useHiddenColors } from "../lib/color-removal";
import { prefetchAccountSkills } from "../lib/account-skills-resource";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { prefetchMods } from "../lib/mods-resource";
import { LoadingArea } from "@/shared/ui/loading-area";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { ModsTab } from "./ModsTab";
import { InstalledPlugins, prefetchPlugins } from "./InstalledPlugins";
import { LocalSkills, prefetchInstalledSkills } from "./InstalledSkills";
import { SkillsTab } from "./SkillsTab";
import { OptimizationDefaults } from "./OptimizationDefaults";
import { SecurityTab, prefetchSecurity } from "./SecurityTab";
import { SetupBillingSetting } from "./SetupBillingSetting";
import {
  SETTINGS_TABS,
  settingsSearchEntries,
  visibleSettingsTabs,
  type SettingsTab,
} from "../lib/tabs";
import { fuzzyScoreEntry } from "@/shared/lib/fuzzy-score";
import { SearchInput } from "@/shared/ui/search-input";
import { SETTINGS_SELECT_CLASS, SettingsRow } from "@/shared/ui/settings-row";
import { IconButtonBone, TextBone } from "@/shared/ui/skeleton";
import { Separator } from "@/shared/ui/primitives/separator";
import { Spinner } from "@/shared/ui/spinner";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { linkedUsername, useLinkedAccount } from "@/shared/hooks/use-linked-account";
import { useHostedFeaturesAvailable } from "@/shared/hooks/use-hosted-features";
import { hostedFeaturesAvailable } from "@/shared/lib/hosted-features";

function WizardTab() {
  return (
    <div className="space-y-1">
      <OptimizationDefaults />
      {/* Local budgets are uncapped and check no balance, so the setting changes nothing there. */}
      {!isLocalMode() && (
        <div className="border-t border-border/40">
          <SetupBillingSetting />
        </div>
      )}
    </div>
  );
}

function AccountTab() {
  const { data: session } = useSession();
  const { setOpen } = useSettingsModal();
  const account = useLinkedAccount();
  // The Mac app's session user is an internal placeholder; show the linked hosted account instead.
  const username = isLocalMode() ? linkedUsername(account) : (session?.user?.name ?? "");
  const role = (session?.user as Record<string, unknown> | undefined)?.role;
  const isAdmin = role === "admin";
  const { reduceMotion } = useDevicePrefs();

  return (
    <div className="space-y-1">
      {hostedFeaturesAvailable(isLocalMode(), account?.linked) && (
        <SettingsRow icon={User} label={msg("settings.account.username.label")}>
          <span className="text-sm font-mono text-foreground" dir="ltr">
            {username || msg("settings.account.signed_out")}
          </span>
        </SettingsRow>
      )}

      <SettingsRow icon={ShieldCheck} label={msg("settings.account.role.label")}>
        <span className="text-xs uppercase tracking-wide font-semibold text-muted-foreground">
          {isAdmin ? msg("settings.account.role.admin") : msg("settings.account.role.user")}
        </span>
      </SettingsRow>

      <SettingsRow icon={Translate} label={msg("shared.language.switch_aria")}>
        <LanguageSwitcher
          className={cn(TOUCH_FIELD_SM, SETTINGS_SELECT_CLASS, "min-h-0 px-3 lg:min-w-[180px]")}
        />
      </SettingsRow>

      <ColorThemeControl />
      <CustomThemeNote />
      <PrefSwitch
        icon={FastForward}
        label={msg("settings.motion.label")}
        description={msg("settings.motion.description")}
        checked={reduceMotion === "on"}
        onChange={(on) => setDevicePrefs({ reduceMotion: on ? "on" : "system" })}
      />

      <ExperienceLevelControl onRerun={() => setOpen(false)} />

      <HelpRows onLeave={() => setOpen(false)} />
    </div>
  );
}

/** Docs and the AGPL source link as Account rows. A link that stays in the app closes settings first. */
function HelpRows({ onLeave }: { onLeave: () => void }) {
  const { locale } = useLocale();
  // The Mac app opens the docs in the browser; the web app keeps them in its own tab.
  const docsExternal = isLocalMode();
  return (
    <>
      <HelpRow
        icon={BookOpen}
        label={msg("app.shell.account.docs")}
        href={docsPathForLocale(locale)}
        target={docsExternal ? "_blank" : undefined}
        rel={docsExternal ? "noopener noreferrer" : undefined}
        onLeave={onLeave}
      />
      <HelpRow
        icon={GithubLogo}
        label={msg("legal.source_link")}
        href={SOURCE_CODE_URL}
        target="_blank"
        rel="noopener noreferrer"
        onLeave={onLeave}
      />
    </>
  );
}

/** Terms and Privacy as Privacy & data rows. Each opens as a popup over Settings, so reading never leaves the app. */
function LegalRows() {
  const [legal, setLegal] = React.useState<LegalDialogKind | null>(null);
  const rows = [
    { kind: "terms", icon: Scroll, label: msg("legal.terms_link") },
    { kind: "privacy", icon: ShieldCheck, label: msg("legal.privacy_link") },
  ] as const;
  return (
    <div className="space-y-1">
      {rows.map(({ kind, icon, label }) => (
        <SettingsRow inline key={kind} icon={icon} label={label}>
          <Button variant="plain" size="icon-sm" onClick={() => setLegal(kind)} aria-label={label}>
            <ArrowUpRight
              className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5"
              aria-hidden="true"
            />
          </Button>
        </SettingsRow>
      ))}
      <LegalDialog kind={legal} onClose={() => setLegal(null)} />
    </div>
  );
}

/** One help row: a settings row whose button opens the link. */
function HelpRow({
  icon,
  label,
  href,
  target,
  rel,
  onLeave,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  href: string;
  target?: "_blank";
  rel?: string;
  onLeave: () => void;
}) {
  const external = target === "_blank";
  const Trail = external ? ArrowSquareOut : CaretRight;
  return (
    <SettingsRow inline icon={icon} label={label}>
      <Button variant="plain" size="icon-sm" aria-label={label} asChild>
        <Link href={href} target={target} rel={rel} onClick={external ? undefined : onLeave}>
          <Trail
            className={cn(
              "size-3.5 rtl:-scale-x-100",
              external
                ? "group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5"
                : "group-hover/btn:translate-x-0.5 rtl:group-hover/btn:-translate-x-0.5",
            )}
            aria-hidden="true"
          />
          {external && <span className="sr-only">{msg("agent.tool.new_tab")}</span>}
        </Link>
      </Button>
    </SettingsRow>
  );
}

function UsernameCombobox({
  value,
  onChange,
  onSelect,
  disabled,
  placeholder,
}: {
  value: string;
  onChange: (value: string) => void;
  onSelect: (entry: DirectoryUserMatch) => void;
  disabled?: boolean;
  placeholder?: string;
}) {
  const [results, setResults] = React.useState<DirectoryUserMatch[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const wait = useWait({
    key: "admin-user-search",
    active: loading,
    subject: value.trim(),
    failed,
  });
  const [open, setOpen] = React.useState(false);
  const [pos, setPos] = React.useState<{
    top: number;
    left: number;
    width: number;
    maxH: number;
  } | null>(null);
  const anchorRef = React.useRef<HTMLDivElement | null>(null);
  const debounceRef = React.useRef<ReturnType<typeof setTimeout> | null>(null);

  React.useEffect(() => {
    const trimmed = value.trim();
    if (!trimmed) {
      setResults([]);
      setLoading(false);
      return;
    }
    if (debounceRef.current) clearTimeout(debounceRef.current);
    // The answer for an older text must not replace the newer one or end its wait.
    let current = true;
    setLoading(true);
    setFailed(false);
    debounceRef.current = setTimeout(() => {
      searchAdminUsers(trimmed, 10)
        .then((data) => {
          if (current) setResults(data.matches);
        })
        .catch(() => {
          if (!current) return;
          setResults([]);
          setFailed(true);
        })
        .finally(() => {
          if (current) setLoading(false);
        });
    }, 250);
    return () => {
      current = false;
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [value]);

  const dropdownOpen = open && value.trim().length > 0;

  // Render the suggestion list in a body portal with fixed positioning: the
  // cell sits inside the table's overflow-auto scroller, which clips an in-flow
  // absolute popup. Mirrors the column-filter dropdowns in this same table.
  React.useLayoutEffect(() => {
    if (!dropdownOpen) return;
    const updatePos = () => {
      const el = anchorRef.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      const top = rect.bottom + 4;
      setPos({
        top,
        left: rect.left,
        width: rect.width,
        maxH: Math.max(120, window.innerHeight - top - 8),
      });
    };
    updatePos();
    window.addEventListener("scroll", updatePos, true);
    window.addEventListener("resize", updatePos);
    return () => {
      window.removeEventListener("scroll", updatePos, true);
      window.removeEventListener("resize", updatePos);
    };
  }, [dropdownOpen]);

  return (
    <div className="relative" ref={anchorRef}>
      <Input
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => {
          // Defer so click on a suggestion can register before the popup unmounts.
          window.setTimeout(() => setOpen(false), 150);
        }}
        placeholder={placeholder}
        disabled={disabled}
        dir="ltr"
        // Suppress Chrome's native email-autofill popup: the field has its own
        // suggestion list, and the email-shaped placeholder otherwise triggers it.
        autoComplete="off"
        autoCorrect="off"
        autoCapitalize="none"
        spellCheck={false}
        data-1p-ignore
        data-lpignore="true"
        name="storage-quota-username-search"
        className="h-8 text-xs"
      />
      {dropdownOpen &&
        pos &&
        createPortal(
          <div
            // pointer-events-auto: the parent Sheet sets pointer-events:none on
            // <body>, which this body-portaled popup would otherwise inherit,
            // leaving the suggestions unclickable.
            className="pointer-events-auto fixed z-[9999] overflow-auto rounded-md border border-border/70 bg-popover shadow-[var(--shadow-float)]"
            style={{
              top: pos.top,
              left: pos.left,
              width: pos.width,
              maxHeight: Math.min(192, pos.maxH),
            }}
          >
            <WaitProgress
              wait={wait}
              label={msg("settings.admin.storage.searching")}
              className="px-3 py-2"
            />
            {wait && results.length === 0 ? null : loading && results.length === 0 ? (
              <div className="px-3 py-2 text-xs text-muted-foreground">
                {msg("settings.admin.storage.searching")}
              </div>
            ) : results.length === 0 ? (
              <div className="px-3 py-2 text-xs text-muted-foreground">
                {msg("settings.admin.storage.no_suggestions")}
              </div>
            ) : (
              <ul role="listbox" className="py-1">
                {results.map((entry) => (
                  <li key={`${entry.source}:${entry.username}`}>
                    <button
                      type="button"
                      onMouseDown={(event) => {
                        event.preventDefault();
                        onSelect(entry);
                        setOpen(false);
                      }}
                      className="flex min-h-[44px] w-full items-center justify-between gap-2 px-3 py-1.5 text-start text-xs hover:bg-accent/60 lg:min-h-0"
                      dir="ltr"
                    >
                      <span className="font-semibold text-foreground">{entry.username}</span>
                      {entry.source === "directory" && (
                        <span className="text-[0.6875rem] text-muted-foreground">
                          {msg("settings.admin.storage.source_directory")}
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>,
          document.body,
        )}
    </div>
  );
}

const BYTES_PER_MB = 1024 * 1024;

function EditableBudgetCell({
  bytes,
  onSave,
  disabled,
}: {
  bytes: number;
  onSave: (nextBytes: number) => Promise<void>;
  disabled?: boolean;
}) {
  const toMb = React.useCallback((value: number) => String(Math.round(value / BYTES_PER_MB)), []);
  const [editing, setEditing] = React.useState(false);
  const [draft, setDraft] = React.useState<string>(toMb(bytes));
  const [saving, setSaving] = React.useState(false);
  const [dirty, setDirty] = React.useState(false);
  const fieldRef = React.useRef<HTMLSpanElement | null>(null);

  React.useEffect(() => {
    if (!editing) {
      setDraft(toMb(bytes));
      setDirty(false);
    }
  }, [bytes, editing, toMb]);

  React.useEffect(() => {
    if (editing) fieldRef.current?.querySelector("input")?.select();
  }, [editing]);

  const cancel = React.useCallback(() => {
    setDraft(toMb(bytes));
    setEditing(false);
  }, [bytes, toMb]);

  const commit = React.useCallback(async () => {
    // An untouched draft is the rounded MB of an API-set value; saving it would silently change the override.
    // A typed draft with the same digits is a deliberate round-down and still saves.
    if (!dirty) {
      setEditing(false);
      return;
    }
    const parsedMb = Number.parseInt(draft, 10);
    if (!Number.isFinite(parsedMb) || parsedMb < 1) {
      toast.error(msg("settings.admin.storage.budget_invalid"));
      return;
    }
    const nextBytes = parsedMb * BYTES_PER_MB;
    if (nextBytes === bytes) {
      setEditing(false);
      return;
    }
    setSaving(true);
    try {
      await onSave(nextBytes);
      setEditing(false);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.admin.storage.save_failed")));
      cancel();
    } finally {
      setSaving(false);
    }
  }, [bytes, cancel, dirty, draft, onSave]);

  if (editing) {
    return (
      <span
        ref={fieldRef}
        className="inline-flex items-center justify-center gap-1"
        dir="ltr"
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            void commit();
          } else if (event.key === "Escape") {
            event.preventDefault();
            cancel();
          }
        }}
        onBlur={(event) => {
          // Moving between the field and its own +/- buttons is not leaving it.
          if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
          cancel();
        }}
      >
        <NumberInput
          min={1}
          value={draft === "" ? "" : Number(draft)}
          onChange={(value) => {
            setDraft(String(value));
            setDirty(true);
          }}
          onClear={() => {
            setDraft("");
            setDirty(true);
          }}
          disabled={saving}
          className="h-7 w-28 rounded-md [&_button]:size-7 [&_input]:text-xs"
        />
        <span className="text-[0.6875rem] text-muted-foreground">MB</span>
      </span>
    );
  }

  return (
    <button
      type="button"
      onClick={() => !disabled && setEditing(true)}
      disabled={disabled}
      title={msg("settings.admin.storage.edit_hint")}
      className="group inline-flex items-center gap-1.5 rounded px-2 py-1 text-xs tabular-nums text-muted-foreground hover:bg-accent/40 hover:text-foreground disabled:cursor-not-allowed disabled:opacity-60"
    >
      {/* MB from 1 MB up, the unit the editor uses. An API-set value that is not a whole MB shows
          one decimal instead of rounding; under 1 MB it shows KB or B so it does not read as 0. */}
      <span dir="ltr">
        {bytes % BYTES_PER_MB === 0
          ? `${toMb(bytes)} MB`
          : bytes < BYTES_PER_MB
            ? formatStorageSize(bytes)
            : `${(bytes / BYTES_PER_MB).toFixed(1)} MB`}
      </span>
      <PencilSimple
        className="size-3 opacity-0 transition group-hover:opacity-50"
        aria-hidden="true"
      />
    </button>
  );
}

function UsageMeter({ used, budget }: { used: number; budget: number }) {
  const pct = budget > 0 ? Math.min(100, (used / budget) * 100) : 0;
  const over = budget > 0 && used > budget;
  return (
    <div className="flex flex-col items-center gap-1" dir="ltr">
      <span
        className={`font-mono text-xs tabular-nums ${over ? "text-destructive" : "text-muted-foreground"}`}
      >
        {formatStorageSize(used)}
      </span>
      <StorageUsageBar
        value={pct}
        over={over}
        size="sm"
        className="w-16"
        aria-label={formatMsg("storage.quota.usage", {
          used: formatStorageSize(used),
          total: formatStorageSize(budget),
        })}
      />
    </div>
  );
}

/** Admin tab: the compact admin dashboard, then storage budgets. */
function AdminTab() {
  const { data: session } = useSession();
  const isRtl = getActiveDir() === "rtl";
  const [overrides, setOverrides] = React.useState<StorageQuotaOverride[]>([]);
  const [defaultBytes, setDefaultBytes] = React.useState<number | null>(null);
  const [loadFailed, setLoadFailed] = React.useState(false);
  // The open list reads again every few seconds; only the first read is a wait.
  const loading = defaultBytes === null && !loadFailed;
  const wait = useWait({
    key: "first-load:admin-storage",
    active: loading && !!session?.backendAccessToken,
    failed: loadFailed,
  });
  const [busy, setBusy] = React.useState(false);
  const [tableOpen, setTableOpen] = React.useState(false);
  const [pendingUsername, setPendingUsername] = React.useState("");
  const [pendingBudgetMb, setPendingBudgetMb] = React.useState<number | "">("");
  const colFilters = useColumnFilters();
  const colResize = useColumnResize();
  const { sortKey, sortDir, toggleSort } = useTableSort<string>("username");

  const filterOptions = React.useMemo(() => {
    const unique = (key: keyof StorageQuotaOverride) => {
      const vals = [...new Set(overrides.map((o) => String(o[key] ?? "")).filter(Boolean))].sort();
      return vals.map((v) => ({ value: v, label: v }));
    };
    return {
      username: unique("username"),
      updated_by: unique("updated_by"),
    };
  }, [overrides]);

  const filteredOverrides = React.useMemo(() => {
    const items = overrides.filter((o) => {
      for (const [col, allowed] of Object.entries(colFilters.filters)) {
        const val = String((o as unknown as Record<string, unknown>)[col] ?? "");
        if (!allowed.has(val)) return false;
      }
      return true;
    });
    const collLocale = getActiveIntlLocale();
    items.sort((a, b) => {
      const av = (a as unknown as Record<string, unknown>)[sortKey];
      const bv = (b as unknown as Record<string, unknown>)[sortKey];
      const aMissing = av == null || av === "";
      const bMissing = bv == null || bv === "";
      let cmp = 0;
      if (aMissing && bMissing) cmp = 0;
      else if (aMissing) cmp = -1;
      else if (bMissing) cmp = 1;
      else if (typeof av === "number" && typeof bv === "number") cmp = av - bv;
      else cmp = String(av).localeCompare(String(bv), collLocale, { numeric: true });
      return sortDir === "asc" ? cmp : -cmp;
    });
    return items;
  }, [overrides, colFilters.filters, sortKey, sortDir]);

  const loadOverrides = React.useCallback(async () => {
    if (!session?.backendAccessToken) return;
    try {
      const data = await getStorageQuotaOverrides();
      setOverrides(data.overrides);
      setDefaultBytes(data.default_bytes);
      setLoadFailed(false);
    } catch (err) {
      setLoadFailed(true);
      toast.error(userErrorMessage(err));
    }
  }, [session?.backendAccessToken]);

  React.useEffect(() => {
    void loadOverrides();
  }, [loadOverrides]);

  React.useEffect(() => {
    if (!tableOpen) return;
    const id = setInterval(() => {
      void loadOverrides();
    }, 5000);
    return () => clearInterval(id);
  }, [tableOpen, loadOverrides]);

  const addPendingUser = React.useCallback(async () => {
    const normalizedUsername = pendingUsername.trim().toLowerCase();
    if (!normalizedUsername) {
      toast.error(msg("settings.admin.storage.username_required"));
      return;
    }
    if (pendingBudgetMb === "" || !Number.isFinite(pendingBudgetMb) || pendingBudgetMb < 1) {
      toast.error(msg("settings.admin.storage.budget_invalid"));
      return;
    }
    setBusy(true);
    try {
      const saved = await setStorageQuotaOverride(
        normalizedUsername,
        pendingBudgetMb * BYTES_PER_MB,
      );
      setOverrides((prev) => {
        const without = prev.filter((row) => row.username !== saved.username);
        return [saved, ...without];
      });
      setPendingUsername("");
      setPendingBudgetMb("");
      toast.success(msg("settings.admin.storage.saved"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("settings.admin.storage.save_failed")));
    } finally {
      setBusy(false);
    }
  }, [pendingBudgetMb, pendingUsername]);

  const updateRowBudget = React.useCallback(
    async (targetUsername: string, nextBytes: number) => {
      const before = overrides;
      setOverrides((prev) =>
        prev.map((row) =>
          row.username === targetUsername
            ? { ...row, quota_bytes: nextBytes, effective_bytes: nextBytes }
            : row,
        ),
      );
      try {
        const saved = await setStorageQuotaOverride(targetUsername, nextBytes);
        setOverrides((prev) => prev.map((row) => (row.username === targetUsername ? saved : row)));
        toast.success(msg("settings.admin.storage.saved"));
      } catch (err) {
        setOverrides(before);
        throw err;
      }
    },
    [overrides],
  );

  const handleDelete = React.useCallback(
    async (targetUsername: string) => {
      const before = overrides;
      setOverrides((prev) => prev.filter((row) => row.username !== targetUsername));
      setBusy(true);
      try {
        await deleteStorageQuotaOverride(targetUsername);
        toast.success(msg("settings.admin.storage.deleted"));
      } catch (err) {
        setOverrides(before);
        toast.error(userErrorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [overrides],
  );

  const triggerLabel =
    overrides.length === 0
      ? msg("settings.admin.storage.view_list")
      : `${msg("settings.admin.storage.view_list")} (${overrides.length})`;

  return (
    <div className="space-y-4">
      {!session?.backendAccessToken && (
        <InlineErrorRow message={msg("settings.admin.storage.auth_missing")} />
      )}

      <AdminDashboard active={Boolean(session?.backendAccessToken)} compact />
      <AdminMetricsCard enabled={Boolean(session?.backendAccessToken)} compact />

      <LoadingArea wait={wait}>
        <SettingsRow
          inline
          icon={HardDrive}
          label={msg("settings.admin.storage.title")}
          description={
            defaultBytes != null
              ? msg("settings.admin.storage.default_budget", {
                  value: formatStorageSize(defaultBytes),
                })
              : loading &&
                session?.backendAccessToken && (
                  <TextBone>
                    {msg("settings.admin.storage.default_budget", {
                      value: formatStorageSize(100 * BYTES_PER_MB),
                    })}
                  </TextBone>
                )
          }
        >
          <span />
        </SettingsRow>
      </LoadingArea>

      <Sheet open={tableOpen} onOpenChange={setTableOpen}>
        <SheetTrigger asChild>
          <Button
            variant="outline"
            disabled={loading || !session?.backendAccessToken}
            className="w-full justify-center gap-2"
          >
            <TableIcon className="size-3.5" />
            <span>{triggerLabel}</span>
          </Button>
        </SheetTrigger>
        <SheetContent
          side={isRtl ? "left" : "right"}
          aria-describedby={undefined}
          className="w-full gap-0 p-0 sm:max-w-2xl"
        >
          <SheetHeader className="border-b border-border/40 px-6 py-4">
            <div className="flex items-center gap-2">
              <HardDrive className="size-4 text-muted-foreground" aria-hidden="true" />
              <SheetTitle>{msg("settings.admin.storage.title")}</SheetTitle>
            </div>
          </SheetHeader>

          <div className="flex items-center gap-3 border-b border-border/40 bg-muted/20 px-6 py-2">
            <span className="text-[0.6875rem] tabular-nums text-muted-foreground">
              {filteredOverrides.length === overrides.length
                ? overrides.length
                : `${filteredOverrides.length} / ${overrides.length}`}
            </span>
            {defaultBytes != null && (
              <span className="text-[0.6875rem] text-muted-foreground" dir="ltr">
                {msg("settings.admin.storage.default_budget", {
                  value: formatStorageSize(defaultBytes),
                })}
              </span>
            )}
            <ResetColumnsButton resize={colResize} />
            <ResetFiltersButton filters={colFilters} />
            <ExportTableMenu
              iconOnly
              align="end"
              className="ms-auto"
              disabled={loading || filteredOverrides.length === 0}
              getData={() => ({
                columns: ["username", "budget_bytes", "used_bytes", "updated_by"],
                rows: filteredOverrides.map((o) => ({
                  username: o.username,
                  budget_bytes: o.effective_bytes,
                  used_bytes: o.used_bytes,
                  updated_by: o.updated_by || msg("settings.admin.storage.default"),
                })),
                filename: "storage-quota-overrides",
              })}
            />
          </div>

          <div className="flex-1 overflow-auto">
            <div className="table-scroll">
              <Table>
                <TableHeader>
                  <TableRow>
                    <ColumnHeader
                      label={msg("settings.admin.storage.username")}
                      sortKey="username"
                      currentSort={sortKey}
                      sortDir={sortDir}
                      onSort={toggleSort}
                      filterCol="username"
                      filterOptions={filterOptions.username}
                      filters={colFilters.filters}
                      onFilter={colFilters.setColumnFilter}
                      openFilter={colFilters.openFilter}
                      setOpenFilter={colFilters.setOpenFilter}
                      width={colResize.widths["username"]}
                      onResize={colResize.setColumnWidth}
                    />
                    <ColumnHeader
                      label={msg("settings.admin.storage.budget")}
                      sortKey="effective_bytes"
                      currentSort={sortKey}
                      sortDir={sortDir}
                      onSort={toggleSort}
                      width={colResize.widths["effective_bytes"]}
                      onResize={colResize.setColumnWidth}
                    />
                    <ColumnHeader
                      label={msg("settings.admin.storage.used")}
                      sortKey="used_bytes"
                      currentSort={sortKey}
                      sortDir={sortDir}
                      onSort={toggleSort}
                      width={colResize.widths["used_bytes"]}
                      onResize={colResize.setColumnWidth}
                      collapse="sm"
                    />
                    <ColumnHeader
                      label={msg("settings.admin.storage.updated_by")}
                      sortKey="updated_by"
                      currentSort={sortKey}
                      sortDir={sortDir}
                      onSort={toggleSort}
                      filterCol="updated_by"
                      filterOptions={filterOptions.updated_by}
                      filters={colFilters.filters}
                      onFilter={colFilters.setColumnFilter}
                      openFilter={colFilters.openFilter}
                      setOpenFilter={colFilters.setOpenFilter}
                      width={colResize.widths["updated_by"]}
                      onResize={colResize.setColumnWidth}
                      collapse="sm"
                    />
                    <TableHead className="w-12" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  <TableRow className="bg-muted/10">
                    <TableCell className="text-center" dir="ltr">
                      <UsernameCombobox
                        value={pendingUsername}
                        onChange={setPendingUsername}
                        onSelect={(entry) => setPendingUsername(entry.username)}
                        disabled={busy}
                        placeholder={msg("settings.admin.storage.username_placeholder")}
                      />
                    </TableCell>
                    <TableCell className="text-center">
                      <span className="inline-flex items-center justify-center gap-1" dir="ltr">
                        <NumberInput
                          value={pendingBudgetMb}
                          onChange={setPendingBudgetMb}
                          min={1}
                          disabled={busy}
                          size="sm"
                          className="mx-auto w-36"
                        />
                        <span className="text-[0.6875rem] text-muted-foreground">MB</span>
                      </span>
                    </TableCell>
                    <TableCell
                      collapse="sm"
                      className="text-center text-xs text-muted-foreground/70"
                    >
                      —
                    </TableCell>
                    <TableCell
                      collapse="sm"
                      className="text-center text-xs text-muted-foreground/70"
                    >
                      —
                    </TableCell>
                    <TableCell className="w-12 text-center">
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        onClick={() => void addPendingUser()}
                        disabled={busy || !pendingUsername.trim() || pendingBudgetMb === ""}
                        className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
                        aria-label={msg("settings.admin.storage.add_row")}
                      >
                        <Plus className="size-3.5 text-primary" />
                      </Button>
                    </TableCell>
                  </TableRow>

                  {filteredOverrides.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={5}>
                        <EmptyState
                          variant="list"
                          title={
                            overrides.length > 0
                              ? msg("settings.admin.storage.no_results")
                              : loadFailed && defaultBytes === null
                                ? msg("storage.items.error")
                                : msg("settings.admin.storage.empty")
                          }
                        />
                      </TableCell>
                    </TableRow>
                  ) : (
                    filteredOverrides.map((item) => (
                      <TableRow
                        key={item.username}
                        className="transition-colors duration-150 hover:bg-muted/50"
                      >
                        <TableCell
                          className="max-w-[200px] text-center font-semibold text-xs text-foreground"
                          dir="ltr"
                          title={item.username}
                        >
                          <div className="flex min-w-0 items-center justify-center gap-2">
                            <span className="truncate">{item.username}</span>
                            <TableInline
                              at="sm"
                              className={cn(
                                "font-mono font-normal",
                                item.effective_bytes > 0 &&
                                  item.used_bytes > item.effective_bytes &&
                                  "text-destructive",
                              )}
                            >
                              {formatStorageSize(item.used_bytes)}
                            </TableInline>
                            <TableInline at="sm" className="font-normal">
                              {item.updated_by || msg("settings.admin.storage.default")}
                            </TableInline>
                          </div>
                        </TableCell>
                        <TableCell className="text-center">
                          <EditableBudgetCell
                            bytes={item.effective_bytes}
                            onSave={(nextBytes) => updateRowBudget(item.username, nextBytes)}
                            disabled={busy}
                          />
                        </TableCell>
                        <TableCell collapse="sm" className="text-center">
                          <UsageMeter used={item.used_bytes} budget={item.effective_bytes} />
                        </TableCell>
                        <TableCell
                          collapse="sm"
                          className="max-w-[180px] truncate text-center text-xs text-muted-foreground"
                          dir="ltr"
                          title={item.updated_by || msg("settings.admin.storage.default")}
                        >
                          {item.updated_by || msg("settings.admin.storage.default")}
                        </TableCell>
                        <TableCell className="w-12 text-center">
                          <TooltipButton tooltip={msg("settings.admin.storage.delete")}>
                            <button
                              type="button"
                              onClick={() => void handleDelete(item.username)}
                              disabled={busy}
                              className="close-button mx-auto disabled:opacity-50 disabled:cursor-not-allowed"
                              aria-label={msg("settings.admin.storage.delete")}
                            >
                              <X aria-hidden="true" />
                              <span className="sr-only">
                                {msg("settings.admin.storage.delete")}
                              </span>
                            </button>
                          </TooltipButton>
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </div>
          </div>
        </SheetContent>
      </Sheet>
    </div>
  );
}

// The token's last four characters and dates only; the full token never comes back after it is made.
const API_TOKEN_KEY = "settings:api-token";
const readApiToken = timedRead(API_TOKEN_KEY, getApiToken);
// With no backend auth the tab reads nothing, under its own key.
const NO_AUTH_KEY = "settings:api-token:no-auth";
const readNoToken = () => Promise.resolve(null);

/** Start the API token read before the tab opens, so the tab shows it at once. */
function prefetchApiToken(): void {
  void prefetchResource(API_TOKEN_KEY, readApiToken).catch(() => undefined);
}

function ApiTab() {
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
    <div className="space-y-4">
      {loadError && <InlineErrorRow message={loadError} />}

      <LoadingArea wait={wait}>
        <SettingsRow inline icon={Key} label={msg("settings.api.title")}>
          {!loaded && (
            <IconButtonBone className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]" />
          )}
          {loaded &&
            !revealed &&
            (info ? (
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
            ) : (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="plain"
                    size="icon-sm"
                    disabled={busy}
                    aria-busy={busy || undefined}
                    onClick={handleGenerate}
                    className="size-[44px] sm:size-8 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]"
                    aria-label={msg("settings.api.generate")}
                  >
                    {busy ? <Spinner /> : <Key className="size-3.5 group-hover/btn:-rotate-45" />}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{msg("settings.api.generate")}</TooltipContent>
              </Tooltip>
            ))}
        </SettingsRow>
      </LoadingArea>

      {revealed && (
        <div className="space-y-2 rounded-md border border-primary-fill/40 bg-background px-3 py-3">
          <div className="flex items-start gap-1.5 text-xs text-[#7A1E13] dark:text-[#ffb2a0]">
            <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
            <span>{msg("settings.api.reveal_warning")}</span>
          </div>
          <div dir="ltr" className="flex items-center gap-2 rounded-lg bg-muted/40 py-1 ps-3 pe-1">
            <code className="min-w-0 flex-1 break-all font-mono text-xs text-foreground">
              {revealed}
            </code>
            <CopyButton
              text={revealed ?? ""}
              ariaLabel={msg("settings.api.copy")}
              copiedAriaLabel={msg("settings.api.copied")}
              className="shrink-0"
            />
          </div>
          <Button variant="outline" size="sm" onClick={() => setRevealed(null)} className="w-full">
            {msg("settings.api.done")}
          </Button>
        </div>
      )}

      {loaded && !revealed && info && (
        <div className="space-y-2 rounded-md border border-border/50 px-3 py-3 text-xs">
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
      </SettingsRow>
    </div>
  );
}

const SETTINGS_GROUPS = [
  { key: "account", labelKey: "settings.group.account" },
  { key: "workflows", labelKey: "settings.group.workflows" },
  { key: "integrations", labelKey: "settings.group.integrations" },
  { key: "billing", labelKey: "settings.group.billing" },
  { key: "system", labelKey: "settings.group.system" },
] as const;

// Vertical-rail item, styled to match the main sidebar nav while staying easy
// to scan. On mobile the rail becomes a horizontal
// strip, so each item drops back to its intrinsic width.
const SETTINGS_RAIL_ITEM_CLASS =
  "h-auto min-h-[44px] w-full flex-none justify-start gap-2.5 rounded-lg px-3 py-2 font-medium text-sidebar-foreground/60 data-[state=inactive]:hover:bg-sidebar-accent/40 data-[state=inactive]:hover:text-sidebar-foreground data-[state=active]:bg-transparent data-[state=active]:border-transparent data-[state=active]:font-medium data-[state=active]:text-primary-foreground data-[state=active]:hover:text-primary-foreground max-md:w-auto! md:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]";

/**
 * Draw the tab body one paint after the click, so the window and the selected
 * row show at once. The body is slow to draw and fades in from nothing.
 */
function AfterTabPaint({ tab, children }: { tab: SettingsTab; children: React.ReactNode }) {
  const [mounted, setMounted] = React.useState(false);
  React.useEffect(() => setMounted(true), []);
  const shown = useAfterPaint(mounted ? tab : null);
  return shown === tab ? children : null;
}

export function SettingsModal() {
  const { open, setOpen, targetTab, clearTarget, guided } = useSettingsModal();
  const { data: session } = useSession();
  // Another account in the same page starts every tab new, so none shows the former one's data.
  const account = useResourceAccount(sessionIdentity(session));
  const isAdmin = session?.user?.role === "admin";
  // The same goes for a delete that still waits for its Undo time: it was not the new account's.
  React.useEffect(() => cancelHeldDeletes, [account]);
  useHiddenColors();
  const prefersReduced = useReducedMotion();
  const [activeTab, setActiveTab] = React.useState<SettingsTab>("account");
  const selectTab = React.useCallback((tab: SettingsTab) => {
    setActiveTab(tab);
    track(TelemetryEvent.SettingsTabChanged, { tab });
  }, []);
  const hostedAvailable = useHostedFeaturesAvailable();
  const tabs = React.useMemo(
    () => visibleSettingsTabs(isAdmin, hostedAvailable),
    [isAdmin, hostedAvailable],
  );
  const [query, setQuery] = React.useState("");
  const hits = React.useMemo(() => {
    const words = query.trim();
    if (!words) return null;
    return settingsSearchEntries(isAdmin, hostedAvailable)
      .map((entry) => ({
        entry,
        // A tab's description is the same for all of them, so it says nothing about a match.
        score: fuzzyScoreEntry(words, entry.label, entry.keywords),
      }))
      .filter((hit) => hit.score > 0)
      .sort((a, b) => b.score - a.score)
      .map((hit) => hit.entry);
  }, [query, isAdmin, hostedAvailable]);
  React.useEffect(() => {
    if (!tabs.includes(activeTab)) setActiveTab("account");
  }, [activeTab, tabs]);
  // Honor a deep-link (e.g. the balance chip → wallet): when something opens the
  // modal targeting a tab, jump there once, then clear so a later manual open
  // keeps whatever tab the user last left it on.
  React.useEffect(() => {
    if (!targetTab) return;
    if ((tabs as readonly string[]).includes(targetTab)) {
      setActiveTab(targetTab as SettingsTab);
    }
    clearTarget();
  }, [targetTab, tabs, clearTarget]);
  // Fire settings_opened on the closed→open transition only; the ref stops a
  // re-render with open still true from re-emitting it.
  const wasOpen = React.useRef(false);
  React.useEffect(() => {
    if (open && !wasOpen.current) {
      track(TelemetryEvent.SettingsOpened);
      setQuery("");
      // Read the tabs' data now, so each tab shows it at once when it opens.
      if (tabs.includes("mods")) prefetchMods();
      if (tabs.includes("skills")) {
        if (isLocalMode()) prefetchInstalledSkills();
        else prefetchAccountSkills();
      }
      if (tabs.includes("plugins")) prefetchPlugins();
      if (tabs.includes("security")) prefetchSecurity();
      if (tabs.includes("secrets")) prefetchSavedSecrets();
      // The signed-out tabs read nothing, so they need no read ahead.
      if (session?.user) {
        if (tabs.includes("notifications")) prefetchNotifications();
        if (tabs.includes("privacy")) prefetchModelPrivacy();
      }
      if (tabs.includes("api") && session?.backendAccessToken) prefetchApiToken();
      // Every plain open starts on Account; a deep link already picked its tab.
      if (!targetTab) setActiveTab("account");
    }
    wasOpen.current = open;
  }, [open, targetTab, tabs, session]);
  return (
    // The setup frames a setting here from its own card over the page, so
    // while it guides, the modal is left to the setup's dim and its buttons.
    <Dialog open={open} onOpenChange={setOpen} modal={!guided}>
      <DialogContent
        data-settings-text-buttons
        aria-describedby={undefined}
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          if (!guided)
            document
              .querySelector<HTMLElement>("[data-settings-rail] [role=tab][data-state=active]")
              ?.focus();
        }}
        onInteractOutside={guided ? (e) => e.preventDefault() : undefined}
        onEscapeKeyDown={(e) => {
          if (guided) e.preventDefault();
          else if (query) {
            // The first Escape empties the search, the next one closes the window.
            e.preventDefault();
            setQuery("");
          }
        }}
        className={cn(
          "max-h-[calc(100dvh-1rem)] w-[calc(100vw-1rem)] gap-0 overflow-hidden p-0 sm:max-w-4xl",
          // The middle of the header below, which grows to fit the 44px touch button.
          "[--dialog-close-y:1.467rem] sm:[--dialog-close-y:1.717rem] any-pointer-coarse:[--dialog-close-y:30px]",
          "[&_[data-slot=button]]:min-h-[44px] [&_[data-slot=button]]:min-w-[44px] [&_[data-slot=select-trigger]]:min-h-[44px] sm:[&_[data-slot=button]]:min-h-0 sm:[&_[data-slot=button]]:min-w-0 sm:[&_[data-slot=select-trigger]]:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:[&_[data-slot=button]]:min-h-[44px] [@media(hover:none)_and_(pointer:coarse)]:[&_[data-slot=button]]:min-w-[44px] [@media(hover:none)_and_(pointer:coarse)]:[&_[data-slot=select-trigger]]:min-h-[44px]",
        )}
      >
        <DialogHeader className="border-b border-border/40 px-4 py-3 pe-12 any-pointer-coarse:h-[60px] any-pointer-coarse:justify-center sm:px-5 sm:py-4">
          <div className="min-w-0">
            <DialogTitle>{msg("settings.title")}</DialogTitle>
          </div>
        </DialogHeader>

        <Tabs
          orientation="vertical"
          value={activeTab}
          onValueChange={(v) => selectTab(v as SettingsTab)}
          className="flex h-[calc(100dvh-5.75rem)] max-h-[680px] min-h-0 flex-col gap-0 sm:h-[min(72dvh,680px)] md:flex-row"
        >
          <div
            data-settings-rail
            className="flex shrink-0 flex-col border-b border-border/40 md:w-[220px] md:border-b-0 md:border-e"
          >
            <div className="px-3 pt-3">
              <SearchInput
                size="sm"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onClear={() => setQuery("")}
                onKeyDown={(e) => {
                  const first = hits?.[0];
                  if (e.key !== "Enter" || e.nativeEvent.isComposing || !first) return;
                  e.preventDefault();
                  selectTab(first.tab);
                }}
                placeholder={msg("settings.search.placeholder")}
                aria-label={msg("settings.search.placeholder")}
              />
            </div>
            {hits && (
              <div className="flex flex-col gap-1 overflow-y-auto edge-fade-y px-3 py-3 max-md:max-h-48 md:min-h-0 md:flex-1">
                {hits.length === 0 && (
                  <p role="status" className="px-3 py-2 text-xs text-muted-foreground">
                    {msg("app.shell.search.no_matches")}
                  </p>
                )}
                {hits.map((hit) => {
                  const { icon: Icon } = SETTINGS_TABS[hit.tab];
                  return (
                    <button
                      key={hit.id}
                      type="button"
                      onClick={() => selectTab(hit.tab)}
                      aria-current={hit.id === activeTab || undefined}
                      className="flex w-full shrink-0 cursor-pointer items-center gap-2.5 rounded-lg px-3 py-2 text-start text-sm font-medium text-sidebar-foreground/60 transition-colors duration-150 hover:bg-sidebar-accent/40 hover:text-sidebar-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/35 aria-[current=true]:bg-primary-fill aria-[current=true]:text-primary-foreground motion-reduce:transition-none"
                    >
                      <Icon aria-hidden="true" className="size-4 shrink-0" />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate">{hit.label}</span>
                        {hit.id !== hit.tab && (
                          <span className="block truncate text-[0.6875rem] font-normal text-muted-foreground">
                            {hit.description}
                          </span>
                        )}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
            <TabsList
              aria-label={msg("settings.title")}
              // Hidden, not removed: the open panel takes its name from its tab.
              className={cn(
                "relative flex h-auto w-full shrink-0 items-stretch justify-start gap-1 overflow-x-auto rounded-none border-0 bg-transparent px-3 py-3 shadow-none no-scrollbar max-md:edge-fade-x md:edge-fade-y max-md:flex-row! md:min-h-0 md:flex-1 md:overflow-x-visible md:overflow-y-auto",
                hits && "hidden",
              )}
            >
              {/* A group with no tab for this user (System for non-admins) shows no heading. */}
              {SETTINGS_GROUPS.filter((group) =>
                tabs.some((tab) => SETTINGS_TABS[tab].group === group.key),
              ).map((group) => (
                <div key={group.key} className="contents md:block">
                  <p className="hidden px-3 pb-1 pt-3 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground first:pt-1 md:block">
                    {msg(group.labelKey)}
                  </p>
                  {tabs
                    .filter((tab) => SETTINGS_TABS[tab].group === group.key)
                    .map((tab) => {
                      const { icon: Icon, labelKey } = SETTINGS_TABS[tab];
                      return (
                        <TabsTrigger key={tab} value={tab} className={SETTINGS_RAIL_ITEM_CLASS}>
                          {tab === activeTab && (
                            <motion.div
                              layoutId="settings-rail-active"
                              className="absolute inset-0 rounded-lg bg-primary-fill"
                              transition={prefersReduced ? { duration: 0 } : HIGHLIGHT_TRANSITION}
                            />
                          )}
                          <span className="relative z-10 flex min-w-0 flex-1 items-center gap-2.5">
                            <Icon
                              aria-hidden="true"
                              className="size-4 shrink-0 transition-colors duration-200"
                            />
                            {/* A long name takes a second line in the rail. */}
                            <span className="flex-1 truncate text-start md:whitespace-normal">
                              {msg(labelKey)}
                            </span>
                          </span>
                        </TabsTrigger>
                      );
                    })}
                </div>
              ))}
            </TabsList>
          </div>

          <div className="min-w-0 flex-1 overscroll-contain overflow-y-auto px-4 py-4 md:px-6 md:py-5">
            <AfterTabPaint tab={activeTab}>
              <motion.div
                key={`${account}:${activeTab}`}
                initial={prefersReduced ? false : { opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: prefersReduced ? 0 : 0.18, ease: [0.2, 0.8, 0.2, 1] }}
              >
                <TabsContent value="wizard">
                  <WizardTab />
                </TabsContent>
                <TabsContent value="chat">
                  <ChatTab />
                </TabsContent>
                <TabsContent value="account">
                  <AccountTab />
                </TabsContent>
                <TabsContent value="notifications">
                  <NotificationsTab />
                </TabsContent>
                <TabsContent value="code">
                  <CodeTab />
                </TabsContent>
                <TabsContent value="security">
                  <SecurityTab />
                </TabsContent>
                <TabsContent value="privacy">
                  <PrivacyTab />
                  <Separator className="my-4 bg-border/40" />
                  <LegalRows />
                </TabsContent>
                <TabsContent value="billing">
                  <WalletTab />
                </TabsContent>
                <TabsContent value="usage">
                  <UsageTab localPanel={<LocalCliUsagePanel />} />
                </TabsContent>
                <TabsContent value="clis">
                  <CliSettingsTab />
                </TabsContent>
                <TabsContent value="providers">
                  <ByokKeysSection />
                </TabsContent>
                <TabsContent value="connectors">
                  <ConnectorsTab />
                </TabsContent>
                <TabsContent value="mods">
                  <ModsTab />
                </TabsContent>
                <TabsContent value="skills">
                  {isLocalMode() ? (
                    <LocalSkills />
                  ) : (
                    <SkillsTab />
                  )}
                </TabsContent>

                <TabsContent value="plugins">
                  <InstalledPlugins />
                </TabsContent>
                <TabsContent value="secrets">
                  <SavedSecretsSection />
                </TabsContent>
                <TabsContent value="api">
                  <ApiTab />
                </TabsContent>
                {isAdmin && (
                  <TabsContent value="admin">
                    <AdminTab />
                  </TabsContent>
                )}
              </motion.div>
            </AfterTabPaint>
          </div>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
