"use client";

import * as React from "react";
import { isMac } from "@/shared/hooks/use-is-mac";
import { toast } from "react-toastify";

import { folderName } from "@/features/agent-panel";

import {
  deleteInstalledSkill,
  getInstalledSkillFile,
  getInstalledSkillFiles,
  getInstalledSkills,
  openInstalledSkill,
  setInstalledSkillEnabled,
  type InstalledSkill,
  type LocalSkillsSync,
  type PluginSkill,
} from "@/shared/lib/api";
import {
  prefetchResource,
  setResource,
  useCachedResource,
} from "@/shared/hooks/use-cached-resource";
import type { Wait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { MessageMarkdown } from "@/shared/ui/agent/message-markdown";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { CopyButton } from "@/shared/ui/copy-button";
import { fileIcon } from "@/shared/ui/file-icons";
import {
  ArrowLeft,
  ArrowSquareOut,
  BookOpenText,
  CloudArrowUp,
  Code,
  Eye,
  Folder,
  FolderOpen,
  Trash,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { Switch } from "@/shared/ui/primitives/switch";
import { PrefSelect } from "@/shared/ui/pref-rows";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SearchInput } from "@/shared/ui/search-input";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { LoadingArea } from "@/shared/ui/loading-area";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { LocalRowsSkeleton } from "./LocalRowsSkeleton";
import { useFolderSkills } from "../hooks/use-folder-skills";
import { useSkillSwitch } from "../hooks/use-skill-switch";
import { SkillsSync, skipText, useSkillsSync, type SkillsSyncControl } from "./SkillsSync";
import { localProjects } from "./WorktreeSettings";

export const SKILLS = "local:installed-skills";
/** The choice of no project. A folder is a full path, so it never has this name. */
const EVERY_PROJECT = "all";
const ACTION = "text-muted-foreground hover:text-foreground";

const isMarkdown = (path: string) => /\.mdx?$/i.test(path);

/** Hide HTML comments in the rendered view, but keep the ones that code shows. */
const withoutComments = (text: string) =>
  text.replace(/(```[\s\S]*?```|`[^`\n]*`)|<!--[\s\S]*?-->/g, (_, code?: string) => code ?? "");

/** Skynet opens files on a Mac and on Windows. Linux has no one safe way, so the actions are not there. */
const canOpen = () => isMac() || /Windows/.test(navigator.userAgent);

/** Only web links work here: a skill's relative links point into its own folder. */
const isWebLink = (href: string) => /^https?:\/\//i.test(href);

const sourceNames = (skill: InstalledSkill) => skill.sources.map(({ name }) => name).join(", ");

const filesKey = (id: string) => `local:skill:${id}`;
const fileKey = (id: string, path: string, raw: boolean) =>
  `local:skill:${id}:${path}${raw ? ":raw" : ""}`;

const readSkills = timedRead(SKILLS, getInstalledSkills);
const readFiles = (id: string) => timedRead(filesKey(id), () => getInstalledSkillFiles(id));
const readFile = (id: string, path: string, raw: boolean) =>
  timedRead(fileKey(id, path, raw), () => getInstalledSkillFile(id, path, raw));

const useSkillFile = (id: string, path: string, raw: boolean) =>
  useCachedResource(fileKey(id, path, raw), readFile(id, path, raw));

/** Read the skills of this Mac before the tab opens. */
export function prefetchInstalledSkills(): void {
  prefetchResource(SKILLS, readSkills).catch(() => undefined);
}

const readAhead = new Set<string>();

/** Read a skill while the pointer or the focus is on its row, so a click shows it at once. */
export function prefetchSkill(id: string): void {
  if (readAhead.has(id)) return;
  readAhead.add(id);
  prefetchResource(filesKey(id), readFiles(id))
    .then(([main]) =>
      main === undefined
        ? undefined
        : prefetchResource(fileKey(id, main, false), readFile(id, main, false)),
    )
    .catch(() => readAhead.delete(id));
}

export function IconAction({
  label,
  className,
  children,
  ...props
}: { label: string } & Omit<React.ComponentProps<typeof Button>, "variant" | "size">) {
  return (
    <TooltipButton tooltip={label} side="top">
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className={cn(ACTION, className)}
        aria-label={label}
        {...props}
      >
        {children}
      </Button>
    </TooltipButton>
  );
}

/** One skill or plugin in the sync: `part` when some of it does not sync, `unknown` when nobody can tell. */
export type SyncState = "off" | "on" | "waiting" | "part" | "unknown";

/** The sync button of one skill or plugin. `note` replaces the tooltip when it says more. */
export function SyncButton({
  name,
  state,
  note,
  comparing,
  disabled,
  onToggle,
}: {
  name: string;
  state: SyncState;
  note?: string;
  /** The read before the question runs for this button. */
  comparing: boolean;
  disabled: boolean;
  onToggle: (on: boolean) => void;
}) {
  const values = { name: `\u2068${name}\u2069` };
  const label = {
    off: formatMsg("settings.skills.sync.one_off", values),
    on: formatMsg("settings.skills.sync.one_on", values),
    waiting: formatMsg("settings.skills.sync.one_waiting", values),
    part: formatMsg("settings.skills.sync.one_part", values),
    unknown: `${values.name}: ${msg("localUsage.valueUnknown")}`,
  }[state];
  return (
    <IconAction
      label={note ?? label}
      className={cn(
        "shrink-0",
        state === "on" && "text-primary hover:text-primary",
        (state === "waiting" || state === "part") &&
          "text-[var(--warning)] hover:text-[var(--warning)]",
      )}
      disabled={disabled}
      // The note can hide the state from the name.
      aria-pressed={state !== "off"}
      onClick={() => onToggle(state === "off")}
    >
      {comparing ? <Spinner name="skill-sync-compare" size="sm" idle={<CloudArrowUp className="size-4" />} /> : <CloudArrowUp className="size-4" />}
    </IconAction>
  );
}

/** The folder of a skill that the sync can send: only the ones in the user's own skills folder. */
const syncFolder = ({ deletable, path }: InstalledSkill) =>
  deletable ? /^~\/\.claude\/skills\/([^/]+)(?:\/SKILL\.md)?$/i.exec(path)?.[1] : undefined;

/** The state of one own skill, by its folder. The Mac compares folder names without their case. */
function skillSync(sync: LocalSkillsSync, folder: string): { state: SyncState; note?: string } {
  if (!sync.on) return { state: "off" };
  const same = (name: string) => name.toLowerCase() === folder.toLowerCase();
  const own = Object.entries(sync.choice.skills).find(([name]) => same(name));
  if (!(own ? own[1] : sync.choice.all)) return { state: "off" };
  if (sync.waiting.some((row) => same(row.name) && !("plugin" in row && row.plugin)))
    return { state: "waiting" };
  const skipped = sync.skipped.find(({ name, plugin }) => same(name) && !plugin);
  return skipped
    ? { state: "part", note: skipText(skipped.reason, skipped.name) }
    : { state: "on" };
}

function FileIconImage({ path }: { path: string }) {
  const { src, lightSrc } = fileIcon(path);
  const size = "size-4 shrink-0";
  if (!lightSrc) return <img src={src} alt="" aria-hidden className={size} />;
  return (
    <>
      <img src={lightSrc} alt="" aria-hidden className={cn(size, "dark:hidden")} />
      <img src={src} alt="" aria-hidden className={cn(size, "hidden dark:block")} />
    </>
  );
}

const LINES = ["w-2/5", "w-11/12", "w-4/5", "w-full", "w-3/5"];

/** The bones of a file's text while it loads; a slow load shows its progress instead. */
function FileLoading({ wait }: { wait: Wait | null }) {
  return (
    <LoadingArea wait={wait}>
      <SkeletonStatus>
        <div className="flex flex-col gap-3">
          {LINES.map((width) => (
            <Bone key={width} className={cn("h-3.5", width)} />
          ))}
        </div>
      </SkeletonStatus>
    </LoadingArea>
  );
}

/** The text of one file: Markdown rendered unless `raw`, everything else as code. */
function SkillFile({ id, path, raw }: { id: string; path: string; raw: boolean }) {
  const { data: latest, failed, loading, reload } = useSkillFile(id, path, raw);
  const wait = useFirstLoadWait(
    fileKey(id, path, raw),
    latest === undefined && !failed,
    failed,
    "installed-skill-file",
  );
  // A long file takes time to render, so it renders after the view opens and does not stop its motion.
  const data = React.useDeferredValue(latest);
  const ready = React.useDeferredValue(true, false);
  if (data === undefined) {
    return failed ? (
      <InlineErrorRow
        message={msg("settings.skills.load_failed")}
        className="items-center py-2"
        action={
          <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
        }
      />
    ) : (
      <FileLoading wait={wait} />
    );
  }
  if (!ready) return <FileLoading wait={null} />;
  if (data === null) {
    return (
      <p role="status" className="py-10 text-center text-sm text-muted-foreground">
        {msg("settings.skills.installed.no_preview")}
      </p>
    );
  }
  if (isMarkdown(path) && !raw) {
    return (
      <div dir="auto" className="animate-in fade-in-0 duration-200 motion-reduce:animate-none">
        <MessageMarkdown
          content={withoutComments(data)}
          allowLink={isWebLink}
          headingLevelOffset={2}
        />
      </div>
    );
  }
  return (
    <pre
      dir="ltr"
      className="animate-in fade-in-0 duration-200 motion-reduce:animate-none whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-foreground"
    >
      {data}
    </pre>
  );
}

/** The files of one skill. A skill of a plugin has no path to show. */
export function SkillView({
  skill,
  onBack,
}: {
  skill: PluginSkill & { path?: string };
  onBack: () => void;
}) {
  const { data: files, failed } = useCachedResource(filesKey(skill.id), readFiles(skill.id));
  const wait = useFirstLoadWait(
    filesKey(skill.id),
    !files && !failed,
    failed,
    "installed-skill-files",
  );
  const main = files?.[0] ?? "SKILL.md";
  const [picked, setPicked] = React.useState<string | null>(null);
  const file = picked ?? main;
  const [source, setSource] = React.useState(false);
  const raw = source && isMarkdown(file);
  const { data: text } = useSkillFile(skill.id, file, raw);

  const open = async (reveal: boolean) => {
    const opened = await openInstalledSkill(skill.id, reveal).catch(() => false);
    if (!opened) toast.error(msg("settings.skills.installed.open_failed"));
  };

  return (
    <>
      <DialogHeader className="shrink-0 gap-3 border-b border-border/50 px-5 py-4 text-start">
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <IconAction label={msg("app.nav.back")} className="-ms-2 shrink-0" onClick={onBack}>
              <ArrowLeft className="size-4 rtl:rotate-180" />
            </IconAction>
            <ProviderLogo slug={skill.sources[0]!.slug} size={32} />
            <div className="flex min-w-0 flex-col gap-0.5">
              <DialogTitle dir="ltr" className="truncate text-start text-base! font-medium!">
                {skill.name}
              </DialogTitle>
              {skill.path && (
                <p className="truncate text-xs text-muted-foreground">
                  <bdi dir="ltr">{skill.path}</bdi>
                </p>
              )}
            </div>
          </div>
          <div className="-me-2 flex shrink-0 items-center gap-1">
            {isMarkdown(file) && (
              <IconAction
                label={msg(raw ? "shared.agent.show_preview" : "shared.agent.show_source")}
                onClick={() => setSource(!source)}
              >
                {raw ? <Eye className="size-4" /> : <Code className="size-4" />}
              </IconAction>
            )}
            {canOpen() && (
              <>
                <IconAction
                  label={msg("settings.skills.installed.open")}
                  onClick={() => void open(false)}
                >
                  <ArrowSquareOut className="size-4" />
                </IconAction>
                <IconAction
                  label={msg(
                    isMac() ? "sidebar.chats.open_in_finder" : "sidebar.chats.show_in_folder",
                  )}
                  onClick={() => void open(true)}
                >
                  <FolderOpen className="size-4" />
                </IconAction>
              </>
            )}
            <TooltipButton tooltip={msg("shared.agent.copy")} side="top">
              <CopyButton
                text={text ?? ""}
                disabled={!text}
                ariaLabel={msg("shared.agent.copy")}
                size="icon-sm"
                iconClassName="size-4"
                className={ACTION}
              />
            </TooltipButton>
          </div>
        </div>
        <DialogDescription
          dir="auto"
          className={cn("line-clamp-3 text-start text-xs", !skill.description && "sr-only")}
        >
          {skill.description || skill.name}
        </DialogDescription>
      </DialogHeader>
      <div className="flex min-h-0 flex-1 flex-col sm:flex-row">
        {files && files.length > 1 && (
          <ul
            aria-label={msg("artifacts.files_tab")}
            className="animate-in fade-in-0 duration-200 motion-reduce:animate-none flex max-h-32 shrink-0 flex-col gap-0.5 overflow-y-auto border-b border-border/50 p-2 sm:max-h-none sm:w-52 sm:border-b-0 sm:border-e"
          >
            {files.map((path) => (
              <li key={path}>
                <button
                  type="button"
                  dir="ltr"
                  title={path}
                  aria-current={path === file || undefined}
                  onClick={() => setPicked(path)}
                  className={cn(
                    "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-start text-xs outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                    path === file
                      ? "bg-muted text-foreground"
                      : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
                  )}
                >
                  <FileIconImage path={path} />
                  <span className="truncate">{path}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        <div
          key={`${file}:${raw}`}
          tabIndex={0}
          role="region"
          aria-label={file}
          className="min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain px-5 py-4 outline-none"
        >
          {files || failed ? (
            <SkillFile id={skill.id} path={file} raw={raw} />
          ) : (
            <FileLoading wait={wait} />
          )}
        </div>
      </div>
    </>
  );
}

function SkillRow({
  skill,
  on,
  fixed,
  busy,
  sync,
  onOpen,
  onToggle,
  onDelete,
}: {
  skill: InstalledSkill;
  /** Whether the agents may use it. */
  on: boolean;
  /** The user cannot change the switch. */
  fixed: boolean;
  busy: boolean;
  /** The sync button; a skill that cannot sync has none. */
  sync: React.ReactNode;
  onOpen: () => void;
  onToggle: (enabled: boolean) => void;
  onDelete: () => void;
}) {
  const [first, ...others] = skill.sources;
  // Only the owner deletes a skill.
  const paired = usePairedBrowser();
  return (
    <li className="flex items-center gap-1 rounded-lg border border-border/50 pe-2 transition-colors hover:bg-muted/40">
      <button
        type="button"
        onClick={onOpen}
        onPointerEnter={() => prefetchSkill(skill.id)}
        onFocus={() => prefetchSkill(skill.id)}
        className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg px-3 py-2.5 text-start outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ProviderLogo slug={first!.slug} size={28} />
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="flex min-w-0 items-center gap-2">
            <span dir="ltr" className="truncate text-sm font-medium text-foreground">
              {skill.name}
            </span>
            {others.length > 0 && (
              <span aria-hidden className="flex shrink-0 items-center gap-1">
                {others.map(({ slug, name }) => (
                  <span key={slug} title={name} className="flex">
                    <ProviderLogo slug={slug} size={16} />
                  </span>
                ))}
              </span>
            )}
            <span className="sr-only">{sourceNames(skill)}</span>
            {!on && (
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
          {skill.description && (
            <span dir="auto" className="truncate text-xs text-muted-foreground">
              {skill.description}
            </span>
          )}
        </span>
      </button>
      {sync}
      <Switch
        checked={on}
        disabled={busy || fixed}
        onCheckedChange={onToggle}
        aria-label={formatMsg("settings.skills.toggle_aria", { name: skill.name })}
        className="mx-1"
      />
      {skill.deletable && !paired ? (
        <IconAction
          label={formatMsg("settings.skills.delete_aria", { name: skill.name })}
          className="hover:bg-destructive/10 hover:text-destructive"
          disabled={busy}
          onClick={onDelete}
        >
          <Trash className="size-4 transition-transform group-hover/btn:-rotate-12" />
        </IconAction>
      ) : (
        <span aria-hidden className="size-8 shrink-0" />
      )}
    </li>
  );
}

/** Settings → Skills in the Mac app. Both parts share one sync, so only one action runs at a time. */
export function LocalSkills() {
  const sync = useSkillsSync();
  return (
    <div className="flex flex-col gap-8">
      <SkillsSync control={sync} />
      <InstalledSkills sync={sync} />
    </div>
  );
}

/** Every skill of the CLIs on this Mac, with the CLIs that have it. A click opens the skill. */
function InstalledSkills({ sync }: { sync: SkillsSyncControl }) {
  const { data, failed, loading, reload } = useCachedResource(SKILLS, readSkills);
  const wait = useFirstLoadWait(SKILLS, !data && !failed, failed);
  const bones = useSkeletonRows(SKILLS, 68, 4);
  useRememberedCount(SKILLS, data ? data.length : null);
  const [query, setQuery] = React.useState("");
  const [skill, setSkill] = React.useState<InstalledSkill | null>(null);
  const [open, setOpen] = React.useState(false);
  const [busy, setBusy] = React.useState<ReadonlySet<string>>(new Set());
  const [doomed, setDoomed] = React.useState<InstalledSkill | null>(null);
  const [confirming, setConfirming] = React.useState(false);
  // Two changes can run at once, so each one starts from the newest list.
  const latest = React.useRef(data);
  const byName = useSkillSwitch();
  const [projects, setProjects] = React.useState<string[]>([]);
  const [project, setProject] = React.useState(EVERY_PROJECT);
  // Only the engine has a switch for one project.
  const folder = byName.byName && project !== EVERY_PROJECT ? project : null;
  const own = useFolderSkills(folder);
  const maySet = usePairedMay("POST /local/engine/v1/skills/setEnabled");
  const maySetHere = usePairedMay("POST /local/engine/v1/skills/setOfFolder");
  React.useEffect(() => {
    if (!byName.byName) return;
    let gone = false;
    localProjects()
      .then((read) => !gone && setProjects(read))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, [byName.byName]);
  React.useLayoutEffect(() => {
    latest.current = data;
  }, [data]);

  const update = (change: (skills: InstalledSkill[]) => InstalledSkill[]) => {
    if (latest.current) setResource(SKILLS, change(latest.current));
  };
  const markBusy = (id: string, on: boolean) =>
    setBusy((ids) => {
      const next = new Set(ids);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  const toggle = async ({ id, name, enabled: fileOn }: InstalledSkill, enabled: boolean) => {
    const show = (value: boolean) =>
      update((skills) =>
        skills.map((entry) => (entry.id === id ? { ...entry, enabled: value } : entry)),
      );
    markBusy(id, true);
    try {
      // A skill whose file is off needs its file back, whoever keeps the switch.
      if (!(await byName.set(name, enabled)) || (enabled && !fileOn)) {
        show(enabled);
        await setInstalledSkillEnabled(id, enabled);
      }
    } catch {
      show(fileOn);
      toast.error(msg("settings.skills.installed.change_failed"));
    }
    markBusy(id, false);
  };

  const toggleHere = async ({ id, name }: InstalledSkill, on: boolean) => {
    markBusy(id, true);
    try {
      // The same choice as the general one is no choice of the project.
      await own.set(name, on === !byName.isOff(name) ? null : on);
    } catch {
      toast.error(msg("settings.skills.installed.change_failed"));
    }
    markBusy(id, false);
  };

  const remove = async (id: string) => {
    markBusy(id, true);
    try {
      await deleteInstalledSkill(id);
      update((skills) => skills.filter((entry) => entry.id !== id));
      setConfirming(false);
    } catch {
      toast.error(msg("settings.skills.installed.change_failed"));
    }
    markBusy(id, false);
  };

  const needle = React.useDeferredValue(query).trim().toLowerCase();
  const shown = React.useMemo(
    () =>
      (data ?? []).filter((entry) =>
        `${entry.name}\n${entry.description}\n${sourceNames(entry)}`.toLowerCase().includes(needle),
      ),
    [data, needle],
  );

  return (
    <section className="flex flex-col gap-2.5" aria-labelledby="installed-skills">
      <div className="flex items-center gap-2">
        <SettingsHeading icon={BookOpenText} id="installed-skills">
          {msg("settings.skills.installed.title")}
        </SettingsHeading>
        {data && data.length > 0 && (
          <span className="text-xs tabular-nums text-muted-foreground">{shown.length}</span>
        )}
      </div>
      {!data && failed && (
        <InlineErrorRow
          message={msg("settings.skills.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      )}
      {!data && !failed && (
        <LoadingArea wait={wait}>
          <LocalRowsSkeleton rows={bones} empty={msg("settings.skills.empty")} />
        </LoadingArea>
      )}
      {data?.length === 0 && (
        <p className="py-4 text-center text-sm text-muted-foreground">
          {msg("settings.skills.empty")}
        </p>
      )}
      {data && data.length > 0 && (
        <>
          {byName.failed && (
            <InlineErrorRow
              message={msg("settings.skills.load_failed")}
              className="items-center py-2"
              action={
                <RetryIconButton
                  label={msg("settings.retry")}
                  onClick={() => void byName.reload(true)}
                  loading={byName.refreshing}
                />
              }
            />
          )}
          {byName.byName && projects.length > 0 && (
            <PrefSelect
              icon={Folder}
              label={msg("settings.browser.project")}
              description={msg("settings.skills.project.description")}
              value={project}
              options={[
                { value: EVERY_PROJECT, label: msg("settings.skills.project.all"), icon: Folder },
                ...projects.map((path) => ({
                  value: path,
                  // Two projects with one folder name need their full paths.
                  label:
                    projects.filter((other) => folderName(other) === folderName(path)).length > 1
                      ? path
                      : folderName(path),
                  icon: Folder,
                })),
              ]}
              onChange={setProject}
            />
          )}
          {folder !== null && own.failed && (
            <InlineErrorRow
              message={msg("settings.skills.load_failed")}
              className="items-center py-2"
              action={
                <RetryIconButton
                  label={msg("settings.retry")}
                  onClick={() => void own.reload(true)}
                  loading={own.refreshing}
                />
              }
            />
          )}
          <SearchInput
            size="sm"
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onClear={() => setQuery("")}
            placeholder={msg("settings.skills.installed.search")}
            aria-label={msg("settings.skills.installed.search")}
          />
          {shown.length === 0 && (
            <p role="status" className="py-4 text-center text-sm text-muted-foreground">
              {msg("settings.skills.installed.no_match")}
            </p>
          )}
          <ul className="flex flex-col gap-2">
            {shown.map((entry) => {
              const synced = syncFolder(entry);
              const general = !byName.isOff(entry.name);
              return (
                <SkillRow
                  key={entry.id}
                  skill={entry}
                  on={
                    entry.enabled &&
                    ((folder === null ? undefined : own.choice(entry.name)) ?? general)
                  }
                  // The switch by name leaves the file alone, so it also works for a skill of another owner.
                  fixed={
                    !(folder === null ? maySet : maySetHere) ||
                    byName.waits ||
                    (folder === null
                      ? !entry.editable && !(byName.byName && entry.enabled)
                      : own.waits || !entry.enabled)
                  }
                  busy={busy.has(entry.id)}
                  sync={
                    sync.data &&
                    entry.enabled &&
                    synced && (
                      <SyncButton
                        name={entry.name}
                        {...skillSync(sync.data, synced)}
                        comparing={sync.isComparing("skill", synced)}
                        disabled={sync.busy}
                        onToggle={(on) => sync.toggle({ kind: "skill", name: synced }, on)}
                      />
                    )
                  }
                  onOpen={() => {
                    setSkill(entry);
                    setOpen(true);
                  }}
                  onToggle={(enabled) =>
                    void (folder === null ? toggle(entry, enabled) : toggleHere(entry, enabled))
                  }
                  onDelete={() => {
                    setDoomed(entry);
                    setConfirming(true);
                  }}
                />
              );
            })}
          </ul>
        </>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          showCloseButton={false}
          className="flex h-[min(44rem,calc(100dvh-2rem))] flex-col gap-0 overflow-hidden p-0 sm:max-w-[min(56rem,92vw)]"
        >
          {skill && <SkillView key={skill.id} skill={skill} onBack={() => setOpen(false)} />}
        </DialogContent>
      </Dialog>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        variant="danger"
        title={msg("settings.skills.confirm_title")}
        description={formatMsg("settings.skills.installed.delete_body", {
          name: doomed?.name ?? "",
        })}
        cancelLabel={msg("connectors.mcp.cancel")}
        confirmLabel={msg("settings.skills.delete")}
        onConfirm={() => doomed && void remove(doomed.id)}
        pending={!!doomed && busy.has(doomed.id)}
      />
    </section>
  );
}
