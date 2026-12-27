"use client";

import * as React from "react";
import { isMac } from "@/shared/hooks/use-is-mac";
import { toast } from "react-toastify";

import {
  deleteInstalledSkill,
  getInstalledSkillFile,
  getInstalledSkillFiles,
  getInstalledSkills,
  openInstalledSkill,
  setInstalledSkillEnabled,
  type InstalledSkill,
  type PluginSkill,
} from "@/shared/lib/api";
import {
  prefetchResource,
  setResource,
  useCachedResource,
} from "@/shared/hooks/use-cached-resource";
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
  Code,
  Eye,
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
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SearchInput } from "@/shared/ui/search-input";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";

export const SKILLS = "local:installed-skills";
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

const useSkillFile = (id: string, path: string, raw: boolean) =>
  useCachedResource(fileKey(id, path, raw), () => getInstalledSkillFile(id, path, raw));

/** Read the skills of this Mac before the tab opens. */
export function prefetchInstalledSkills(): void {
  prefetchResource(SKILLS, getInstalledSkills).catch(() => undefined);
}

const readAhead = new Set<string>();

/** Read a skill while the pointer or the focus is on its row, so a click shows it at once. */
export function prefetchSkill(id: string): void {
  if (readAhead.has(id)) return;
  readAhead.add(id);
  prefetchResource(filesKey(id), () => getInstalledSkillFiles(id))
    .then(([main]) =>
      main === undefined
        ? undefined
        : prefetchResource(fileKey(id, main, false), () => getInstalledSkillFile(id, main, false)),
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

/** The text of one file: Markdown rendered unless `raw`, everything else as code. */
function SkillFile({ id, path, raw }: { id: string; path: string; raw: boolean }) {
  const { data: latest, failed, loading, reload } = useSkillFile(id, path, raw);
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
      <div className="flex justify-center py-10">
        <Spinner />
      </div>
    );
  }
  if (!ready) return null;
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
  const { data: files, failed } = useCachedResource(filesKey(skill.id), () =>
    getInstalledSkillFiles(skill.id),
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
            <div className="flex justify-center py-10">
              <Spinner />
            </div>
          )}
        </div>
      </div>
    </>
  );
}

function SkillRow({
  skill,
  busy,
  onOpen,
  onToggle,
  onDelete,
}: {
  skill: InstalledSkill;
  busy: boolean;
  onOpen: () => void;
  onToggle: (enabled: boolean) => void;
  onDelete: () => void;
}) {
  const [first, ...others] = skill.sources;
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
            {!skill.enabled && (
              <span className="flex shrink-0 items-center gap-1.5 text-[0.6875rem] text-muted-foreground">
                <span
                  aria-hidden
                  className="size-2 rounded-full"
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
      <Switch
        checked={skill.enabled}
        disabled={busy || !skill.editable}
        onCheckedChange={onToggle}
        aria-label={formatMsg("settings.skills.toggle_aria", { name: skill.name })}
        className="mx-1"
      />
      {skill.deletable ? (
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

/** Every skill of the CLIs on this Mac, with the CLIs that have it. A click opens the skill. */
export function InstalledSkills() {
  const { data, failed, loading, reload } = useCachedResource(SKILLS, getInstalledSkills);
  const [query, setQuery] = React.useState("");
  const [skill, setSkill] = React.useState<InstalledSkill | null>(null);
  const [open, setOpen] = React.useState(false);
  const [busy, setBusy] = React.useState<ReadonlySet<string>>(new Set());
  const [doomed, setDoomed] = React.useState<InstalledSkill | null>(null);
  const [confirming, setConfirming] = React.useState(false);
  // Two changes can run at once, so each one starts from the newest list.
  const latest = React.useRef(data);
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

  const toggle = async (id: string, enabled: boolean) => {
    const show = (value: boolean) =>
      update((skills) =>
        skills.map((entry) => (entry.id === id ? { ...entry, enabled: value } : entry)),
      );
    markBusy(id, true);
    show(enabled);
    try {
      await setInstalledSkillEnabled(id, enabled);
    } catch {
      show(!enabled);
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
        <div className="flex justify-center py-6">
          <Spinner />
        </div>
      )}
      {data?.length === 0 && (
        <p className="py-4 text-center text-sm text-muted-foreground">
          {msg("settings.skills.empty")}
        </p>
      )}
      {data && data.length > 0 && (
        <>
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
            {shown.map((entry) => (
              <SkillRow
                key={entry.id}
                skill={entry}
                busy={busy.has(entry.id)}
                onOpen={() => {
                  setSkill(entry);
                  setOpen(true);
                }}
                onToggle={(enabled) => void toggle(entry.id, enabled)}
                onDelete={() => {
                  setDoomed(entry);
                  setConfirming(true);
                }}
              />
            ))}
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
