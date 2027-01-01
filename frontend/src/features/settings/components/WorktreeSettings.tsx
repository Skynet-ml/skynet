"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  folderName,
  listConversations,
  WORKTREE_SETTINGS_EVENT,
} from "@/features/agent-panel";
import { engineCall } from "@/features/local-engine";
import { ManagedRow } from "@/features/managed-policy";
import { useSavedDraft } from "@/shared/hooks/use-saved-draft";
import {
  ApiError,
  getProjectWorktreeSettings,
  getWorktreeSettings,
  putProjectWorktreeSettings,
  putWorktreeSettings,
  type ProjectWorktreeSettings,
  type WorktreeSettings as Settings,
} from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  Folder,
  FolderPlus,
  Folders,
  GearSix,
  GitBranch,
  Lightning,
  Terminal,
  type Icon,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

import { EngineWorktreeRows, LayoutCommandRows } from "./EngineWorktreeRows";
import { PrefSelect, PrefSwitch } from "./PrefRows";

type EnvMode = Settings["default_env_mode"];

/** A text setting that saves when the user leaves the field or presses Enter. */
function TextRow({
  icon,
  label,
  description,
  value,
  placeholder,
  onCommit,
}: {
  icon: Icon;
  label: string;
  description: string;
  value: string;
  placeholder?: string;
  onCommit: (next: string) => Promise<boolean>;
}) {
  const { text, setText, commit } = useSavedDraft(value, onCommit);
  return (
    <SettingsRow icon={icon} label={label} description={description}>
      <Input
        dir="ltr"
        spellCheck={false}
        autoComplete="off"
        value={text}
        placeholder={placeholder}
        aria-label={label}
        className={cn(TOUCH_FIELD_SM, "w-full sm:w-64")}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => void commit(text.trim())}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
        }}
      />
    </SettingsRow>
  );
}

/** Show a change at once, save it, and put the old value back when the save fails. A change gives false then. */
function useSaved<T>(): [
  T | null,
  (value: T | null) => void,
  (next: T, save: () => Promise<T>) => Promise<boolean>,
] {
  const [value, setValue] = React.useState<T | null>(null);
  const change = (next: T, save: () => Promise<T>) => {
    const before = value;
    setValue(next);
    return save()
      .then(() => {
        window.dispatchEvent(new Event(WORKTREE_SETTINGS_EVENT));
        return true;
      })
      .catch(() => {
        setValue((now) => (now === next ? before : now));
        toast.error(msg("settings.worktrees.save_failed"));
        return false;
      });
  };
  return [value, setValue, change];
}

/** The default start and the setup command of one project. */
function ProjectRows({ path }: { path: string }) {
  const [project, setProject, change] = useSaved<ProjectWorktreeSettings>();
  React.useEffect(() => {
    let gone = false;
    getProjectWorktreeSettings(path)
      .then((read) => !gone && setProject(read))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, [path, setProject]);
  if (!project) return null;
  const save = (patch: Partial<ProjectWorktreeSettings>) => {
    const next = { ...project, ...patch };
    return change(next, () => putProjectWorktreeSettings(path, next));
  };
  return (
    <>
      <PrefSelect<EnvMode | "general">
        icon={FolderPlus}
        label={msg("settings.worktrees.default")}
        description={msg("settings.worktrees.project.default.description")}
        value={project.default_env_mode ?? "general"}
        options={[
          { value: "general", label: msg("settings.worktrees.project.general"), icon: GearSix },
          { value: "local", label: msg("agent.worktree.current_checkout"), icon: Folder },
          { value: "worktree", label: msg("agent.worktree.new"), icon: FolderPlus },
        ]}
        onChange={(mode) => save({ default_env_mode: mode === "general" ? null : mode })}
      />
      <TextRow
        icon={Terminal}
        label={msg("settings.worktrees.setup")}
        description={msg("settings.worktrees.setup.description")}
        value={project.setup_command ?? ""}
        onCommit={(command) => save({ setup_command: command || null })}
      />
    </>
  );
}

/** The folders of the user's local chats, the newest first. */
export async function localProjects(): Promise<string[]> {
  const chats = (await listConversations({ previews: false })) ?? [];
  const paths = chats.flatMap(({ workspace }) =>
    workspace?.provider === "local" && workspace.path ? [workspace.path] : [],
  );
  return [...new Set(paths)];
}

/** Clone a new worktree from a kept checkout. Nothing without the engine. */
function FastCheckoutRow() {
  const [on, setOn, change] = useSaved<boolean>();
  React.useEffect(() => {
    let gone = false;
    engineCall<boolean>("worktrees", "fastCheckout")
      .then((read) => !gone && setOn(read))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, [setOn]);
  if (on === null) return null;
  return (
    <ManagedRow paths={["fastWorktreeCheckout"]}>
      <PrefSwitch
        icon={Lightning}
        label={msg("local_engine.worktree.fast_checkout")}
        description={msg("local_engine.worktree.fast_checkout.description")}
        checked={on}
        onChange={(next) => change(next, () => engineCall<boolean>("worktrees", "fastCheckout", next))}
      />
    </ManagedRow>
  );
}

/** Where new local chats start, for all projects and for one. Nothing without worktree support. */
export function WorktreeSettings() {
  const [settings, setSettings, change] = useSaved<Settings>();
  const [projects, setProjects] = React.useState<string[]>([]);
  const [picked, setPicked] = React.useState<string | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [turn, setTurn] = React.useState(0);
  React.useEffect(() => {
    let gone = false;
    setFailed(false);
    getWorktreeSettings()
      .then((read) => !gone && setSettings(read))
      // A backend without worktree support has no such route.
      .catch((error) => !gone && setFailed(!(error instanceof ApiError && error.status === 404)));
    localProjects()
      .then((read) => !gone && setProjects(read))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, [setSettings, turn]);
  if (failed)
    return (
      <InlineErrorRow
        message={msg("settings.engine.load_failed")}
        action={
          <Button size="sm" variant="outline" onClick={() => setTurn((n) => n + 1)}>
            {msg("settings.retry")}
          </Button>
        }
      />
    );
  if (!settings) return null;
  const save = (patch: Partial<Settings>) => {
    const next = { ...settings, ...patch };
    return change(next, () => putWorktreeSettings(next));
  };
  const project = picked ?? projects[0];
  const names = projects.map(folderName);
  return (
    <section aria-labelledby="settings-worktrees" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={GitBranch} id="settings-worktrees">
        {msg("settings.worktrees.title")}
      </SettingsHeading>
      <PrefSelect<EnvMode>
        icon={FolderPlus}
        label={msg("settings.worktrees.default")}
        description={msg("settings.worktrees.default.description")}
        value={settings.default_env_mode}
        options={[
          { value: "local", label: msg("agent.worktree.current_checkout"), icon: Folder },
          { value: "worktree", label: msg("agent.worktree.new"), icon: FolderPlus },
        ]}
        onChange={(mode) => save({ default_env_mode: mode })}
      />
      <PrefSwitch
        icon={GitBranch}
        label={msg("agent.worktree.from_origin")}
        description={msg("settings.worktrees.from_origin.description")}
        checked={settings.start_from_origin}
        onChange={(on) => save({ start_from_origin: on })}
      />
      <FastCheckoutRow />
      <TextRow
        icon={Folders}
        label={msg("settings.worktrees.folder")}
        description={msg("settings.worktrees.folder.description")}
        placeholder={msg("settings.worktrees.folder.placeholder")}
        value={settings.worktrees_directory}
        onCommit={(folder) => save({ worktrees_directory: folder })}
      />
      <EngineWorktreeRows settings={settings} />
      {project && (
        <>
          <PrefSelect
            icon={Folder}
            label={msg("settings.worktrees.project")}
            description={msg("settings.worktrees.project.description")}
            value={project}
            options={projects.map((path, i) => ({
              value: path,
              // Two projects with one folder name need their full paths.
              label: names.filter((name) => name === names[i]).length > 1 ? path : names[i]!,
              icon: Folder,
            }))}
            onChange={setPicked}
          />
          <ProjectRows key={project} path={project} />
          <LayoutCommandRows key={`layout:${project}`} folder={project} />
        </>
      )}
    </section>
  );
}
