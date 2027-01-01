"use client";

import * as React from "react";
import { AnimatePresence, motion, useIsPresent, useReducedMotion } from "motion/react";
import { toast } from "react-toastify";

import { WindowsSetupNote } from "@/features/computer-links/windows-setup-note";
import { CONNECTORS_CHANGED_EVENT, PluginServers, useMcpConnections } from "@/features/connectors";
import {
  forgetResource,
  prefetchResource,
  setResource,
  useCachedResource,
} from "@/shared/hooks/use-cached-resource";
import {
  getInstalledPlugins,
  getPluginDirectory,
  installPlugin,
  setInstalledPluginEnabled,
  uninstallPlugin,
  type InstalledPlugin,
  type LocalSkillsSync,
  type PluginCopy,
  type PluginDirectoryEntry,
  type PluginSkill,
} from "@/shared/lib/api";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  ArrowLeft,
  ArrowSquareOut,
  CloudArrowUp,
  DownloadSimple,
  Package,
  Plus,
  Trash,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { BrowseSection } from "@/shared/ui/browse";
import { LogoMarquee } from "@/shared/ui/logo-marquee";
import { PanelHeading } from "@/shared/ui/panel-heading";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { Switch } from "@/shared/ui/primitives/switch";
import { CliLogos, ProviderLogo } from "@/shared/ui/provider-logo";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SearchInput } from "@/shared/ui/search-input";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, IconBone, TextBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { AddMarketplaceDialog } from "./AddMarketplaceDialog";
import {
  IconAction,
  prefetchSkill,
  SKILLS,
  SkillView,
  SyncButton,
  type SyncState,
} from "./InstalledSkills";
import { directoryGroups, PluginDirectory, PluginDirectorySkeleton } from "./PluginDirectory";
import { LoadingArea } from "@/shared/ui/loading-area";
import { LocalRowsSkeleton } from "./LocalRowsSkeleton";
import { PluginLogo } from "./PluginLogo";
import { SyncStatus, useSkillsSync } from "./SkillsSync";

const PLUGINS = "local:installed-plugins";
const DIRECTORY = "local:plugin-directory";
const readPlugins = timedRead(PLUGINS, getInstalledPlugins);
const readDirectory = timedRead(DIRECTORY, getPluginDirectory);

/** Read the plugins of this Mac and the ones it can install, before the tab opens. */
export function prefetchPlugins(): void {
  prefetchResource(PLUGINS, readPlugins).catch(() => undefined);
  prefetchResource(DIRECTORY, readDirectory).catch(() => undefined);
}

/** What runs for a plugin now: a switch, or the uninstall of one copy or of all of them. */
type Change = { kind: "switch" } | { kind: "uninstall"; copy?: string };
type Changes = ReadonlyMap<string, Change>;

/** A CLI run that installs or removes a plugin, and how long it takes so far. */
interface Job {
  kind: "install" | "uninstall";
  /** How many copies it installs or removes: the time grows with them. */
  copies: number;
  running: boolean;
  failed: boolean;
  wait: Wait | null;
}

/** The clock of one job. It draws nothing: the job's plugin shows the wait. */
function JobClock({
  kind,
  copies,
  running,
  failed,
  onWait,
}: Pick<Job, "kind" | "copies" | "running" | "failed"> & { onWait: (wait: Wait | null) => void }) {
  const wait = useWait({ key: `plugin-${kind}`, active: running, failed, size: copies });
  const report = React.useEffectEvent(() => onWait(wait));
  const elapsed = wait?.elapsedMs;
  React.useEffect(() => report(), [elapsed]);
  return null;
}

type View =
  | { kind: "installed"; plugin: InstalledPlugin }
  | { kind: "directory"; entry: PluginDirectoryEntry };

const byName = (a: InstalledPlugin, b: InstalledPlugin) => a.name.localeCompare(b.name);

const list = (names: string[]) =>
  new Intl.ListFormat(getActiveIntlLocale(), { style: "long", type: "conjunction" }).format(
    new Set(names),
  );

const cliList = (copies: Array<Pick<PluginCopy, "cli">>) => list(copies.map(({ cli }) => cli));

/** The copies that an uninstall removes: the named one, or every one that a CLI can uninstall. */
const removable = (plugin: InstalledPlugin, copy?: string) =>
  plugin.copies.filter(({ id, can_uninstall: can }) => (copy ? id === copy : can));

/** The plugin as it is after a switch that works. */
function switched(plugin: InstalledPlugin, value: boolean, copy?: string): InstalledPlugin {
  const copies = plugin.copies.map((entry) =>
    (copy ? entry.id === copy : entry.can_switch) ? { ...entry, enabled: value } : entry,
  );
  return { ...plugin, copies, enabled: copies.some(({ enabled }) => enabled) };
}

// The directory holds hundreds of plugins; the moving band shows this many.
const BAND_SIZE = 48;
// The CLI makers publish most of their plugins for a task ("Build Web Apps"). The band shows
// products that a user knows, so it takes only these from them.
const CLI_MAKERS = new Set(["openai", "anthropic"]);
const PRODUCTS = new Set([
  "github",
  "gmail",
  "google calendar",
  "google drive",
  "linear",
  "outlook calendar",
  "outlook email",
  "sentry",
  "sharepoint",
  "teams",
  "zotero",
]);

const isProduct = ({ name, author, has_logo }: InstalledPlugin | PluginDirectoryEntry) =>
  has_logo &&
  (PRODUCTS.has(name.toLowerCase()) || !!(author && !CLI_MAKERS.has(author.toLowerCase())));

function pluginMatches(plugin: InstalledPlugin, needle: string): boolean {
  return [
    plugin.name,
    plugin.description,
    plugin.author,
    ...plugin.copies.map(({ cli }) => cli),
    ...plugin.skills.map(({ name }) => name),
    ...plugin.servers.map(({ name }) => name),
  ]
    .join("\n")
    .toLowerCase()
    .includes(needle);
}

function UninstallAction({
  label,
  busy,
  disabled,
  onClick,
}: {
  label: string;
  busy: boolean;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <IconAction
      label={label}
      className="shrink-0 hover:bg-destructive/10 hover:text-destructive"
      disabled={disabled}
      aria-busy={busy || undefined}
      onClick={onClick}
    >
      {busy ? (
        <Spinner name="plugin-uninstall" size="sm" idle={<Trash className="size-4 transition-transform group-hover/btn:-rotate-12" />} />
      ) : (
        <Trash className="size-4 transition-transform group-hover/btn:-rotate-12" />
      )}
    </IconAction>
  );
}

/** The state of one plugin, from its skills and servers. `urls` is null while the account's servers are unknown. */
function pluginSync(
  sync: LocalSkillsSync,
  { id, servers }: InstalledPlugin,
  urls: ReadonlySet<string> | null,
): SyncState {
  if (!sync.on || !(sync.choice.plugins[id] ?? sync.choice.all_plugins)) return "off";
  const parts = sync.plugins[id];
  // No run ended yet, or the last one failed before it came to the plugins.
  if (!parts) return "unknown";
  if (parts.waiting > 0) return "waiting";
  // The sync leaves out a server that needs a key, and it writes the names in lower case.
  const sent = new Set(parts.servers.map(({ name }) => name));
  const kept = servers.some(({ name, can_sync: can }) => can && !sent.has(name.toLowerCase()));
  if (parts.synced < parts.total || kept) return "part";
  if (parts.servers.length === 0) return "on";
  if (urls === null) return "unknown";
  return parts.servers.some(({ url }) => !urls.has(url)) ? "part" : "on";
}

interface PluginActions {
  change?: Change;
  /** How long its uninstall takes, when one runs. */
  wait: Wait | null;
  /** The sync button; a plugin with nothing to sync has none. */
  sync: React.ReactNode;
  onToggle: (value: boolean, copy?: string) => void;
  onUninstall: (copy?: string) => void;
}

/** The switch and the uninstall button of a plugin, for every copy of it. */
function PluginControls({
  plugin,
  change,
  sync,
  onToggle,
  onUninstall,
}: Omit<PluginActions, "wait"> & { plugin: InstalledPlugin }) {
  return (
    <>
      {sync}
      <Switch
        checked={plugin.enabled}
        disabled={!!change || !plugin.copies.some((copy) => copy.can_switch)}
        onCheckedChange={(value) => onToggle(value)}
        aria-label={formatMsg("settings.plugins.toggle_aria", { name: plugin.name })}
        className="mx-1"
      />
      {removable(plugin).length > 0 ? (
        <UninstallAction
          label={formatMsg("settings.plugins.uninstall_aria", { name: plugin.name })}
          busy={change?.kind === "uninstall" && !change.copy}
          disabled={!!change}
          onClick={() => onUninstall()}
        />
      ) : (
        <span aria-hidden className="size-8 shrink-0" />
      )}
    </>
  );
}

function PluginRow({
  plugin,
  onOpen,
  wait,
  ...actions
}: PluginActions & { plugin: InstalledPlugin; onOpen: (opener: HTMLElement) => void }) {
  return (
    <li className="flex flex-wrap items-center gap-1 rounded-lg border border-border/50 pe-2 transition-colors hover:bg-muted/40">
      <button
        type="button"
        onClick={(event) => onOpen(event.currentTarget)}
        className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg px-3 py-2.5 text-start outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <PluginLogo plugin={plugin} />
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="flex min-w-0 items-center gap-2">
            <span dir="ltr" className="truncate text-sm font-medium text-foreground">
              {plugin.name}
            </span>
            <CliLogos of={plugin.copies} />
            {!plugin.enabled && (
              <span className="flex shrink-0 items-center gap-1.5 text-[0.6875rem] text-muted-foreground">
                <span
                  aria-hidden
                  className="size-2"
                  style={{ backgroundColor: "var(--status-cancelled)" }}
                />
                {msg("connectors.mcp.status.disabled")}
              </span>
            )}
          </span>
          {plugin.description && (
            <span dir="auto" className="truncate text-xs text-muted-foreground">
              {plugin.description}
            </span>
          )}
        </span>
      </button>
      <PluginControls plugin={plugin} {...actions} />
      <WaitProgress
        wait={wait}
        label={formatMsg("settings.plugins.uninstalling", { name: plugin.name })}
        className="max-w-none basis-full ps-3 pe-1 pb-2.5"
      />
    </li>
  );
}

/** The top of the plugin dialog. `children` holds the actions. */
function PluginHeader({
  plugin,
  directory = false,
  onBack,
  children,
}: {
  plugin: InstalledPlugin | PluginDirectoryEntry;
  directory?: boolean;
  onBack: () => void;
  children: React.ReactNode;
}) {
  const { name, author, description } = plugin;
  return (
    <DialogHeader className="shrink-0 gap-3 border-b border-border/50 px-5 py-4 text-start">
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <IconAction label={msg("app.nav.back")} className="-ms-2 shrink-0" onClick={onBack}>
            <ArrowLeft className="size-4 rtl:rotate-180" />
          </IconAction>
          <PluginLogo key={plugin.id} plugin={plugin} directory={directory} size={32} />
          <div className="flex min-w-0 flex-col gap-0.5">
            <DialogTitle dir="ltr" className="truncate text-start text-base! font-medium!">
              {name}
            </DialogTitle>
            {author && (
              <p className="truncate text-xs text-muted-foreground">
                <bdi>{author}</bdi>
              </p>
            )}
          </div>
        </div>
        <div className="-me-2 flex shrink-0 items-center gap-1">{children}</div>
      </div>
      <DialogDescription
        dir="auto"
        className={cn(
          "text-start text-xs",
          !directory && "line-clamp-3",
          !description && "sr-only",
        )}
      >
        {description || name}
      </DialogDescription>
    </DialogHeader>
  );
}

function DetailSection({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <PanelHeading className="mb-0">{title}</PanelHeading>
      {children}
    </section>
  );
}

const VIEW = "flex min-h-0 flex-1 flex-col";
const EASE = [0.2, 0.8, 0.2, 1] as const;

/** A skill over its plugin: it slides in from the end side, and out the same way on Back. */
function SkillLayer({ children }: { children: React.ReactNode }) {
  const present = useIsPresent();
  const still = useReducedMotion();
  const layer = React.useRef<HTMLDivElement>(null);
  const away = {
    opacity: 0,
    transform: `translateX(${getActiveDir() === "rtl" ? -32 : 32}px)`,
  };
  // The row that opened it is inert now. The layer takes the focus, as focus on Back shows its tooltip.
  React.useLayoutEffect(() => layer.current?.focus({ preventScroll: true }), []);
  return (
    <motion.div
      ref={layer}
      tabIndex={-1}
      inert={!present}
      className="absolute inset-0 z-10 flex flex-col bg-background outline-none"
      initial={still ? false : away}
      animate={{ opacity: 1, transform: "translateX(0px)" }}
      exit={still ? { opacity: 0 } : away}
      transition={{ duration: still ? 0 : present ? 0.26 : 0.2, ease: EASE }}
    >
      {children}
    </motion.div>
  );
}

function PluginView({
  plugin,
  onBack,
  onOpenSkill,
  change,
  wait,
  sync,
  onToggle,
  onUninstall,
}: PluginActions & {
  plugin: InstalledPlugin;
  onBack: () => void;
  onOpenSkill: (skill: PluginSkill) => void;
}) {
  const { name, copies, servers, skills } = plugin;
  const actions = { change, sync, onToggle, onUninstall };
  return (
    <>
      <PluginHeader plugin={plugin} onBack={onBack}>
        <PluginControls plugin={plugin} {...actions} />
      </PluginHeader>
      <WaitProgress
        wait={wait}
        label={formatMsg("settings.plugins.uninstalling", { name })}
        className="max-w-none shrink-0 px-5 pt-4"
      />
      <div className="flex min-h-0 flex-1 flex-col gap-6 overflow-y-auto overscroll-contain px-5 py-4">
        {copies.length > 1 && (
          <DetailSection title={msg("settings.plugins.installed_in")}>
            <ul className="flex flex-col gap-2">
              {copies.map((copy) => {
                const values = { name, cli: copy.cli };
                const twin = copies.some(({ id, slug }) => id !== copy.id && slug === copy.slug);
                return (
                  <li
                    key={copy.id}
                    className="flex items-center gap-1 rounded-lg border border-border/50 py-2 ps-3 pe-2"
                  >
                    <span className="flex min-w-0 flex-1 items-center gap-2.5">
                      <ProviderLogo slug={copy.slug} size={20} />
                      <span dir="ltr" className="shrink-0 text-sm">
                        {copy.cli}
                      </span>
                      {/* Only two copies in one CLI need the marketplace, to tell them apart. */}
                      <bdi dir="ltr" className="truncate text-xs text-muted-foreground">
                        {[copy.version, twin && copy.marketplace].filter(Boolean).join(" · ")}
                      </bdi>
                    </span>
                    <Switch
                      checked={copy.enabled}
                      disabled={!!change || !copy.can_switch}
                      onCheckedChange={(value) => onToggle(value, copy.id)}
                      aria-label={formatMsg("settings.plugins.toggle_copy_aria", values)}
                      className="mx-1"
                    />
                    {copy.can_uninstall ? (
                      <UninstallAction
                        label={formatMsg("settings.plugins.uninstall_copy_aria", values)}
                        busy={change?.kind === "uninstall" && change.copy === copy.id}
                        disabled={!!change}
                        onClick={() => onUninstall(copy.id)}
                      />
                    ) : (
                      <span aria-hidden className="size-8 shrink-0" />
                    )}
                  </li>
                );
              })}
            </ul>
          </DetailSection>
        )}
        {servers.length > 0 && (
          <DetailSection title={msg("connectors.mcp.heading")}>
            <PluginServers
              plugin={plugin.id}
              on={plugin.enabled}
              servers={servers}
              logo={<PluginLogo plugin={plugin} size={20} />}
            />
            {servers.some(({ type }) => type === "stdio") && (
              <p className="text-xs text-muted-foreground">
                {msg("settings.plugins.sync.commands")}
              </p>
            )}
          </DetailSection>
        )}
        {skills.length > 0 && (
          <DetailSection title={msg("settings.tab.skills")}>
            <ul className="flex flex-col gap-2">
              {skills.map((skill) => (
                <li key={skill.id}>
                  <button
                    type="button"
                    data-skill={skill.id}
                    onClick={() => onOpenSkill(skill)}
                    onPointerEnter={() => prefetchSkill(skill.id)}
                    onFocus={() => prefetchSkill(skill.id)}
                    className="flex w-full flex-col gap-0.5 rounded-lg border border-border/50 px-3 py-2.5 text-start transition-colors outline-none hover:bg-muted/40 focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <span dir="ltr" className="max-w-full truncate text-sm font-medium">
                      {skill.name}
                    </span>
                    {skill.description && (
                      <span dir="auto" className="w-full truncate text-xs text-muted-foreground">
                        {skill.description}
                      </span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          </DetailSection>
        )}
      </div>
    </>
  );
}

function EntryView({
  entry,
  installing,
  wait,
  onBack,
  onInstall,
}: {
  entry: PluginDirectoryEntry;
  installing: boolean;
  wait: Wait | null;
  onBack: () => void;
  onInstall: () => void;
}) {
  const website = msg("settings.plugins.homepage");
  return (
    <>
      <PluginHeader plugin={entry} directory onBack={onBack}>
        {entry.homepage?.startsWith("https://") && (
          <TooltipButton tooltip={website} side="top">
            <Button
              asChild
              variant="ghost"
              size="icon-sm"
              aria-label={website}
              className="text-muted-foreground hover:text-foreground"
            >
              <a href={entry.homepage} target="_blank" rel="noopener noreferrer">
                <ArrowSquareOut className="size-4" />
              </a>
            </Button>
          </TooltipButton>
        )}
      </PluginHeader>
      <div className="flex shrink-0 items-center justify-between gap-3 px-5 py-4">
        <span className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
          {msg("settings.plugins.installs_in")}
          <CliLogos of={entry.offers} />
        </span>
        <Button
          size="sm"
          disabled={installing}
          aria-busy={installing || undefined}
          onClick={onInstall}
        >
          {installing ? <Spinner name="plugin-install" size="sm" idle={<DownloadSimple className="size-4" aria-hidden />} /> : <DownloadSimple className="size-4" aria-hidden />}
          {msg("settings.plugins.install")}
        </Button>
      </div>
      <WaitProgress
        wait={wait}
        label={formatMsg("settings.plugins.installing", { name: entry.name })}
        className="max-w-none px-5 pb-4"
      />
    </>
  );
}

/** The plugins of every CLI on this Mac, and under them the ones that it can install. */
export function InstalledPlugins() {
  const { data, failed, loading, reload } = useCachedResource(PLUGINS, readPlugins);
  const loadWait = useFirstLoadWait(PLUGINS, !data && !failed, failed);
  const bones = useSkeletonRows(PLUGINS, 68, 4);
  useRememberedCount(PLUGINS, data ? data.length : null);
  const { data: directory, failed: directoryFailed } = useCachedResource(DIRECTORY, readDirectory);
  const directoryLoading = !directory && !directoryFailed;
  // The directory shows under the installed list, so its wait starts with that list.
  const directoryWait = useFirstLoadWait(DIRECTORY, directoryLoading && !!data, directoryFailed);
  const sync = useSkillsSync();
  const {
    connections,
    loading: serversLoading,
    error: serversFailed,
    hostedFailed,
  } = useMcpConnections(
    Object.values(sync.sync?.plugins ?? {}).some(({ servers }) => servers.length > 0),
  );
  const [query, setQuery] = React.useState("");
  const [directoryQuery, setDirectoryQuery] = React.useState("");
  const [changes, setChanges] = React.useState<Changes>(new Map());
  // An install and an uninstall run a CLI that can clone a repository, so each one has a clock here.
  // The card, the row and the dialog that show it come and go while it runs.
  const [jobs, setJobs] = React.useState<ReadonlyMap<string, Job>>(new Map());
  // The dialog keeps its last content while it closes.
  const [view, setView] = React.useState<View | null>(null);
  const [open, setOpen] = React.useState(false);
  const [skill, setSkill] = React.useState<PluginSkill | null>(null);
  const [confirm, setConfirm] = React.useState<{ plugin: InstalledPlugin; copy?: string } | null>(
    null,
  );
  const [confirming, setConfirming] = React.useState(false);
  const [toInstall, setToInstall] = React.useState<PluginDirectoryEntry | null>(null);
  const [confirmingInstall, setConfirmingInstall] = React.useState(false);
  const [adding, setAdding] = React.useState(false);
  const still = useReducedMotion();
  const opener = React.useRef<HTMLElement | null>(null);
  const dialog = React.useRef<HTMLDivElement>(null);
  const lastSkill = React.useRef<string | null>(null);

  // A change can take minutes, so its end reads the newest state, not the one at its start.
  const latest = React.useRef({ plugins: data, directory, view, open });
  React.useLayoutEffect(() => {
    latest.current = { plugins: data, directory, view, open };
  });

  // Back from a skill returns to its row.
  React.useLayoutEffect(() => {
    if (skill || !lastSkill.current) return;
    dialog.current
      ?.querySelector<HTMLElement>(`[data-skill="${CSS.escape(lastSkill.current)}"]`)
      ?.focus();
    lastSkill.current = null;
  }, [skill]);

  const needle = React.useDeferredValue(query).trim().toLowerCase();
  const shown = React.useMemo(
    () => (data ?? []).filter((plugin) => pluginMatches(plugin, needle)),
    [data, needle],
  );
  const directoryNeedle = React.useDeferredValue(directoryQuery).trim().toLowerCase();
  const groups = React.useMemo(
    () => directoryGroups(directory ?? [], directoryNeedle),
    [directory, directoryNeedle],
  );
  const band = React.useMemo(() => {
    const own = (data ?? []).filter(isProduct).map((plugin) => ({
      id: plugin.id,
      name: plugin.name,
      logo: <PluginLogo plugin={plugin} size={20} />,
      view: { kind: "installed", plugin } as View,
    }));
    const ids = new Set(own.map(({ id }) => id));
    const others = (directory ?? [])
      .filter((entry) => isProduct(entry) && !ids.has(entry.id))
      .map((entry) => ({
        id: entry.id,
        name: entry.name,
        logo: <PluginLogo plugin={entry} directory size={20} />,
        view: { kind: "directory", entry } as View,
      }));
    return directory ? [...own, ...others].slice(0, BAND_SIZE) : [];
  }, [data, directory]);

  const put = (id: string, plugin: InstalledPlugin | null) => {
    if (!latest.current.plugins) {
      // One plugin is not the list, so the list is read again.
      void reload();
      return;
    }
    const others = latest.current.plugins.filter((entry) => entry.id !== id);
    const plugins = plugin ? [...others, plugin].sort(byName) : others;
    latest.current.plugins = plugins;
    setResource(PLUGINS, plugins);
  };

  const mark = (id: string, change: Change | null) =>
    setChanges((now) => {
      const next = new Map(now);
      if (change) next.set(id, change);
      else next.delete(id);
      return next;
    });

  const setJob = (kind: Job["kind"], id: string, change: Partial<Job>) =>
    setJobs((now) => {
      const key = `${kind}:${id}`;
      const job = now.get(key) ?? { kind, copies: 1, running: false, failed: false, wait: null };
      return new Map(now).set(key, { ...job, ...change });
    });
  const waitOf = (kind: Job["kind"], id: string) => jobs.get(`${kind}:${id}`)?.wait ?? null;

  // A plugin brings MCP servers and can hide a skill of the user's own.
  const refreshOthers = () => {
    forgetResource(SKILLS);
    window.dispatchEvent(new Event(CONNECTORS_CHANGED_EVENT));
  };
  const refreshDirectory = () =>
    prefetchResource(DIRECTORY, readDirectory, true).catch(() => undefined);

  const show = (next: View, from: HTMLElement) => {
    opener.current = from;
    lastSkill.current = null;
    setSkill(null);
    setView(next);
    setOpen(true);
  };

  const toggle = async (plugin: InstalledPlugin, value: boolean, copy?: string) => {
    mark(plugin.id, { kind: "switch" });
    put(plugin.id, switched(plugin, value, copy));
    try {
      put(plugin.id, await setInstalledPluginEnabled(plugin.id, value, copy));
      refreshOthers();
    } catch {
      put(plugin.id, plugin);
      toast.error(msg("settings.plugins.change_failed"));
      // One CLI can fail after another one did its part.
      void reload();
      refreshOthers();
    } finally {
      mark(plugin.id, null);
    }
  };

  const uninstall = async (plugin: InstalledPlugin, copy?: string) => {
    mark(plugin.id, { kind: "uninstall", copy });
    setJob("uninstall", plugin.id, {
      copies: removable(plugin, copy).length,
      running: true,
      failed: false,
    });
    let failed = false;
    try {
      const left = await uninstallPlugin(plugin.id, copy);
      put(plugin.id, left);
      const { view: now } = latest.current;
      if (!left && now?.kind === "installed" && now.plugin.id === plugin.id) setOpen(false);
    } catch {
      failed = true;
      toast.error(msg("settings.plugins.uninstall_failed"));
      // One CLI can fail after another one did its part.
      void reload();
    } finally {
      mark(plugin.id, null);
      setJob("uninstall", plugin.id, { running: false, failed });
      refreshOthers();
      void refreshDirectory();
    }
  };

  const install = async (entry: PluginDirectoryEntry) => {
    setJob("install", entry.id, { copies: entry.offers.length, running: true, failed: false });
    let failed = false;
    try {
      const plugin = await installPlugin(
        entry.id,
        entry.offers.map(({ id }) => id),
      );
      put(plugin.id, plugin);
      const { directory: entries, view: now, open: isOpen } = latest.current;
      setResource(
        DIRECTORY,
        (entries ?? []).filter(({ id }) => id !== entry.id),
      );
      // The next step is to connect its servers, but do not take the user out of another plugin.
      if (!isOpen || (now?.kind === "directory" && now.entry.id === entry.id)) {
        setSkill(null);
        setView({ kind: "installed", plugin });
        setOpen(true);
      }
    } catch {
      failed = true;
      toast.error(formatMsg("settings.plugins.install_failed", { name: entry.name }));
      void reload();
    } finally {
      setJob("install", entry.id, { running: false, failed });
      refreshOthers();
      void refreshDirectory();
    }
  };

  const askUninstall = (plugin: InstalledPlugin, copy?: string) => {
    setConfirm({ plugin, copy });
    setConfirming(true);
  };

  const askInstall = (entry: PluginDirectoryEntry) => {
    setToInstall(entry);
    setConfirmingInstall(true);
  };

  const held = connections.filter(({ legacy }) => !legacy);
  const urls =
    serversLoading || serversFailed || hostedFailed
      ? null
      : new Set(held.map(({ server_url: url }) => url));
  const names = new Set(held.map(({ name }) => name));
  // The review cannot add a server whose name another server uses, so that one does not ask.
  const unsent = Object.entries(sync.sync?.plugins ?? {})
    .filter(([, { servers }]) =>
      servers.some(({ name, url }) => urls && !urls.has(url) && !names.has(name)),
    )
    .map(([id]) => id);
  const syncButton = (plugin: InstalledPlugin) =>
    sync.data &&
    plugin.enabled &&
    [...plugin.skills, ...plugin.servers].some(({ can_sync: can }) => can) && (
      <SyncButton
        name={plugin.name}
        state={pluginSync(sync.data, plugin, urls)}
        comparing={sync.isComparing("plugin", plugin.id)}
        disabled={sync.busy}
        onToggle={(on) => sync.toggle({ kind: "plugin", name: plugin.id }, on)}
      />
    );

  const current =
    view?.kind === "installed"
      ? (data?.find(({ id }) => id === view.plugin.id) ?? view.plugin)
      : null;
  const choice = sync.sync?.choice;
  const chosen = !!choice && (choice.all_plugins || Object.values(choice.plugins).includes(true));
  const noMatch = !!needle && !!data?.length && shown.length === 0;
  // The plugin that the dialog shows now.
  const shownId =
    open && view ? (view.kind === "installed" ? view.plugin.id : view.entry.id) : null;
  const showBand = band.length > 0 || directoryLoading;

  const installing = new Set(
    [...jobs]
      .filter(([, { kind, running }]) => kind === "install" && running)
      .map(([key]) => key.slice("install:".length)),
  );

  return (
    <div className="flex flex-col gap-6">
      <WindowsSetupNote />
      {[...jobs].map(([key, { kind, copies, running, failed: jobFailed }]) => (
        <JobClock
          key={key}
          kind={kind}
          copies={copies}
          running={running}
          failed={jobFailed}
          onWait={(wait) => setJob(kind, key.slice(kind.length + 1), { wait })}
        />
      ))}
      <section className="flex flex-col gap-2.5" aria-labelledby="installed-plugins-heading">
        {showBand ? (
          <>
            <h3 id="installed-plugins-heading" className="sr-only">
              {msg("settings.plugins.title")}
            </h3>
            <LogoMarquee items={band} onOpen={(item, from) => show(item.view, from)} />
          </>
        ) : (
          <SettingsHeading icon={Package} id="installed-plugins-heading">
            {msg("settings.plugins.title")}
          </SettingsHeading>
        )}
        {!!data?.length && sync.data && (
          <SettingsRow
            inline
            icon={CloudArrowUp}
            label={msg("settings.plugins.sync.label")}
            description={msg("settings.plugins.sync.description")}
          >
            {sync.isComparing("plugins") && (
              <Spinner name="plugins-sync-compare" size="sm" idle={null} />
            )}
            <Switch
              checked={!!choice?.all_plugins}
              disabled={sync.busy}
              onCheckedChange={(on) => sync.toggle({ kind: "plugins" }, on)}
              aria-label={msg("settings.plugins.sync.label")}
            />
          </SettingsRow>
        )}
        <WaitProgress wait={sync.wait} label={msg("settings.skills.sync.comparing")} />
        {!!data?.length && sync.sync && chosen && (
          <SyncStatus
            sync={sync.sync}
            unsent={unsent}
            busy={sync.busy}
            onReview={sync.review}
            onSend={sync.approve}
          />
        )}
        {!!data?.length && (
          <SearchInput
            size="sm"
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onClear={() => setQuery("")}
            placeholder={msg("settings.plugins.search_own")}
            aria-label={msg("settings.plugins.search_own")}
          />
        )}
        {!data && failed && (
          <InlineErrorRow
            message={msg("settings.plugins.load_failed")}
            className="items-center py-2"
            action={
              <RetryIconButton
                label={msg("settings.retry")}
                onClick={() => void reload()}
                loading={loading}
              />
            }
          />
        )}
        {!data && !failed && (
          <LoadingArea wait={loadWait}>
            <div className="flex flex-col gap-2.5">
              {bones > 0 && !sync.failed && (
                <SkeletonStatus>
                  <SettingsRow
                    inline
                    icon={IconBone}
                    label={<TextBone>{msg("settings.plugins.sync.label")}</TextBone>}
                    description={<TextBone>{msg("settings.plugins.sync.description")}</TextBone>}
                  >
                    <Bone className="h-5 w-9 rounded-full" />
                  </SettingsRow>
                </SkeletonStatus>
              )}
              <LocalRowsSkeleton rows={bones} empty={msg("settings.plugins.empty")} />
            </div>
          </LoadingArea>
        )}
        {data?.length === 0 && (
          <p className="py-4 text-center text-sm text-muted-foreground">
            {msg("settings.plugins.empty")}
          </p>
        )}
        {noMatch && (
          <p role="status" className="py-4 text-center text-sm text-muted-foreground">
            {msg("settings.plugins.no_match")}
          </p>
        )}
        {shown.length > 0 && (
          <ul className="flex flex-col gap-2">
            {shown.map((plugin) => (
              <PluginRow
                key={plugin.id}
                plugin={plugin}
                onOpen={(from) => show({ kind: "installed", plugin }, from)}
                change={changes.get(plugin.id)}
                // The dialog of this plugin shows the same wait.
                wait={shownId === plugin.id ? null : waitOf("uninstall", plugin.id)}
                sync={syncButton(plugin)}
                onToggle={(value, copy) => void toggle(plugin, value, copy)}
                onUninstall={(copy) => askUninstall(plugin, copy)}
              />
            ))}
          </ul>
        )}
      </section>

      {/* With no answer from its route, the directory stays out and the installed list still works. */}
      {(directory || (directoryLoading && !!data)) && (
        <BrowseSection
          title={msg("settings.plugins.directory")}
          action={
            directory && (
              <IconAction
                label={msg("settings.plugins.marketplace.add")}
                onClick={() => setAdding(true)}
              >
                <Plus className="size-4" />
              </IconAction>
            )
          }
          query={directoryQuery}
          onQuery={setDirectoryQuery}
          searchLabel={msg("settings.plugins.search")}
          noMatch={
            !!directoryNeedle &&
            !!directory &&
            groups.length === 0 &&
            msg("settings.plugins.no_match")
          }
        >
          {directory ? (
            <PluginDirectory
              groups={groups}
              installing={installing}
              waitOf={(id) => (shownId === id ? null : waitOf("install", id))}
              onOpen={(entry, from) => show({ kind: "directory", entry }, from)}
              onInstall={askInstall}
            />
          ) : (
            <LoadingArea wait={directoryWait}>
              <PluginDirectorySkeleton />
            </LoadingArea>
          )}
        </BrowseSection>
      )}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          ref={dialog}
          showCloseButton={false}
          className={cn(
            "flex flex-col gap-0 overflow-hidden p-0 [interpolate-size:allow-keywords] transition-[height,max-width] motion-reduce:transition-none",
            current && "h-[min(44rem,calc(100dvh-2rem))] sm:max-w-[min(56rem,92vw)]",
          )}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            opener.current?.focus();
          }}
        >
          {/* A plugin that ends its install fades in for the entry, while the dialog grows. */}
          <AnimatePresence initial={false} mode="wait">
            {view && (
              <motion.div
                key={view.kind}
                className={cn("relative", VIEW)}
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: still ? 0 : 0.14 }}
              >
                {/* The skill comes first: both views name the dialog, and the first name counts. */}
                <AnimatePresence initial={false}>
                  {current && skill && (
                    <SkillLayer key={skill.id}>
                      <SkillView
                        skill={skill}
                        onBack={() => {
                          lastSkill.current = skill.id;
                          setSkill(null);
                        }}
                      />
                    </SkillLayer>
                  )}
                </AnimatePresence>
                {current && (
                  // The plugin stays under its skill, so Back finds it at the same scroll position.
                  <motion.div
                    className={VIEW}
                    inert={!!skill}
                    initial={false}
                    animate={{
                      opacity: skill ? 0 : 1,
                      transform: `translateX(${skill && !still ? (getActiveDir() === "rtl" ? 16 : -16) : 0}px)`,
                    }}
                    transition={{ duration: still ? 0 : 0.24, ease: EASE }}
                  >
                    <PluginView
                      plugin={current}
                      onBack={() => setOpen(false)}
                      onOpenSkill={setSkill}
                      change={changes.get(current.id)}
                      wait={waitOf("uninstall", current.id)}
                      sync={syncButton(current)}
                      onToggle={(value, copy) => void toggle(current, value, copy)}
                      onUninstall={(copy) => askUninstall(current, copy)}
                    />
                  </motion.div>
                )}
                {view.kind === "directory" && (
                  <EntryView
                    entry={view.entry}
                    installing={installing.has(view.entry.id)}
                    wait={waitOf("install", view.entry.id)}
                    onBack={() => setOpen(false)}
                    onInstall={() => askInstall(view.entry)}
                  />
                )}
              </motion.div>
            )}
          </AnimatePresence>
        </DialogContent>
      </Dialog>

      {sync.dialog}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        variant="danger"
        title={formatMsg("settings.plugins.confirm_title", { name: confirm?.plugin.name ?? "" })}
        description={formatMsg("settings.plugins.confirm_body", {
          name: confirm?.plugin.name ?? "",
          clis: confirm ? cliList(removable(confirm.plugin, confirm.copy)) : "",
        })}
        cancelLabel={msg("connectors.mcp.cancel")}
        confirmLabel={msg("settings.plugins.uninstall")}
        onConfirm={() => {
          setConfirming(false);
          if (confirm) void uninstall(confirm.plugin, confirm.copy);
        }}
      />

      <ConfirmDialog
        open={confirmingInstall}
        onOpenChange={setConfirmingInstall}
        title={formatMsg("settings.plugins.install_confirm_title", { name: toInstall?.name ?? "" })}
        description={formatMsg("settings.plugins.install_confirm_body", {
          name: toInstall?.name ?? "",
          marketplaces: list(toInstall?.offers.map(({ marketplace }) => marketplace) ?? []),
          clis: cliList(toInstall?.offers ?? []),
        })}
        cancelLabel={msg("connectors.mcp.cancel")}
        confirmLabel={msg("settings.plugins.install")}
        onConfirm={() => {
          setConfirmingInstall(false);
          if (toInstall) void install(toInstall);
        }}
      />

      <AddMarketplaceDialog
        open={adding}
        onOpenChange={setAdding}
        onAdded={(entries) => setResource(DIRECTORY, entries)}
      />
    </div>
  );
}
