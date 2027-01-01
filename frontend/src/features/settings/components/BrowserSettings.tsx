"use client";

/*
 * Settings > Chat, the built-in browser of the local app: who may use it, its profiles, how a
 * new tab starts, what the address bar searches with, and how a recording looks.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { folderName } from "@/features/agent-panel";
import { browserBridge } from "@/features/artifacts/tabs/browser-state";
import { engineCall, engineStatus, useEngineRead } from "@/features/local-engine";
import type { BrowserAccess } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { isSearchTemplate, SEARCH_ENGINES, type SearchEngine } from "@/shared/lib/browser-address";
import {
  addBrowserProfile,
  BROWSER_VIEWPORTS,
  BROWSER_ZOOMS,
  DEFAULT_PROFILE,
  PROFILE_NAME_MAX,
  setBrowserPrefs,
  useBrowserPrefs,
  type BrowserPrefs,
  type BrowserProfile,
  type BrowserViewport,
} from "@/shared/lib/browser-prefs";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  AgentRobot,
  AppWindow,
  Check,
  CursorText,
  Eraser,
  Folder,
  Gauge,
  Keyboard,
  MagnifyingGlass,
  MagnifyingGlassPlus,
  Moon,
  PencilSimple,
  Plus,
  SidebarSimple,
  Target,
  Trash,
  UserCircle,
  X,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { PairedFields } from "@/shared/ui/paired-may";

import { useEngineSetting } from "../hooks/use-engine-setting";
import { EngineLoadFailed } from "./EngineLoadFailed";
import { IconAction } from "./InstalledSkills";
import { PrefSelect, PrefSwitch } from "./PrefRows";
import { localProjects } from "./WorktreeSettings";

/** Save the choices, and say so when they do not fit in the store. */
const save = (patch: Partial<BrowserPrefs>) => {
  if (!setBrowserPrefs(patch)) toast.error(msg("settings.upkeep.save_failed"));
};

type Choice = "general" | "on" | "off";

/** The choice of one project, which wins over the general one. */
function ProjectAccess({ folder }: { folder: string }) {
  const read = React.useCallback(
    () => engineCall<BrowserAccess>("browser", "agentAccess", folder),
    [folder],
  );
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [saved, setSaved] = React.useState<BrowserAccess | null>(null);
  const [saving, setSaving] = React.useState(false);
  const access = saved ?? data;
  if (!shown) return null;
  if (failed && !access) {
    return <EngineLoadFailed busy={refreshing} onRetry={() => void reload()} />;
  }
  const change = async (choice: Choice) => {
    if (saving) return;
    setSaving(true);
    try {
      const on = choice === "general" ? null : choice === "on";
      setSaved(await engineCall<BrowserAccess>("browser", "setAgentAccess", { on, folder }));
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
    } finally {
      setSaving(false);
    }
  };
  return (
    <PrefSelect<Choice>
      icon={AgentRobot}
      label={msg("settings.browser.project_access")}
      description={msg("settings.browser.project_access.description")}
      value={access && (access.folder === null ? "general" : access.folder ? "on" : "off")}
      options={[
        { value: "general", label: msg("settings.worktrees.project.general") },
        { value: "on", label: msg("settings.browser.access_on") },
        { value: "off", label: msg("settings.browser.access_off") },
      ]}
      onChange={(choice) => void change(choice)}
    />
  );
}

/** Whether agents may use the browser: in general, and in one project. Nothing without the engine. */
export function BrowserAccessRows() {
  const engine = useEngineSetting<BrowserAccess>("browser", "agentAccess");
  const [projects, setProjects] = React.useState<string[]>([]);
  const [picked, setPicked] = React.useState<string | null>(null);
  React.useEffect(() => {
    let gone = false;
    if (engine.shown) {
      localProjects()
        .then((read) => !gone && setProjects(read))
        .catch(() => {});
    }
    return () => {
      gone = true;
    };
  }, [engine.shown]);
  if (!engine.shown) return null;
  if (engine.failed) {
    return <EngineLoadFailed busy={engine.refreshing} onRetry={() => void engine.reload()} />;
  }
  const project = picked ?? projects[0];
  const names = projects.map(folderName);
  return (
    <ManagedRow paths={["enableAgentBrowserAccess"]}>
      <PairedFields call="POST /local/engine/v1/browser/setAgentAccess">
        <PrefSwitch
          icon={AgentRobot}
          label={msg("settings.browser.access")}
          description={msg("settings.browser.access.description")}
          checked={engine.value?.on ?? null}
          onChange={(on) =>
            void engine.change({ on, folder: null }, () =>
              engineCall<BrowserAccess>("browser", "setAgentAccess", { on }),
            )
          }
        />
      </PairedFields>
      {project && (
        <>
          <PrefSelect
            icon={Folder}
            label={msg("settings.browser.project")}
            description={msg("settings.browser.project.description")}
            value={project}
            options={projects.map((path, i) => ({
              value: path,
              // Two projects with one folder name need their full paths.
              label: names.filter((name) => name === names[i]).length > 1 ? path : names[i]!,
              icon: Folder,
            }))}
            onChange={setPicked}
          />
          <PairedFields call="POST /local/engine/v1/browser/setAgentAccess">
            <ProjectAccess key={project} folder={project} />
          </PairedFields>
        </>
      )}
    </ManagedRow>
  );
}

/** Delete what the pages of a profile stored: in the desktop app, and in the engine's own browser. */
async function clearStored(id: string): Promise<void> {
  await browserBridge()?.clearProfile?.(id);
  // An engine that is off has no browser of its own.
  if ((await engineStatus()).state === "off") return;
  await engineCall("browser", "clearProfile", id);
}

/** The user's own browser profiles. Each one keeps its own sign-ins. */
function ProfileRows({ prefs }: { prefs: BrowserPrefs }) {
  const { profiles } = prefs;
  const [name, setName] = React.useState("");
  const [editing, setEditing] = React.useState<BrowserProfile | null>(null);
  const [asked, setAsked] = React.useState<{ profile: BrowserProfile; remove: boolean } | null>(null);
  const [busy, setBusy] = React.useState(false);
  const mayClear = usePairedMay("POST /local/engine/v1/browser/clearProfile");
  const add = () => {
    if (!name.trim()) return;
    if (addBrowserProfile(name)) setName("");
    else toast.error(msg("settings.browser.profiles.full"));
  };
  const rename = () => {
    if (!editing) return;
    const next = editing.name.trim();
    if (next) save({ profiles: profiles.map((p) => (p.id === editing.id ? { ...p, name: next } : p)) });
    setEditing(null);
  };
  const confirm = async () => {
    if (!asked) return;
    const { profile, remove } = asked;
    setBusy(true);
    try {
      await clearStored(profile.id);
      if (remove) save({ profiles: profiles.filter((p) => p.id !== profile.id) });
      setAsked(null);
      if (!remove) toast.success(msg("agent.browser.clear_done"));
    } catch {
      // The profile stays in the list, because its data may still be there.
      toast.error(msg("settings.browser.profiles.clear_failed"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <SettingsRow
        icon={UserCircle}
        label={msg("settings.browser.profiles")}
        description={msg("settings.browser.profiles.description")}
      >
        <div className="flex w-full items-center gap-1.5 sm:w-64">
          <Input
            value={name}
            maxLength={PROFILE_NAME_MAX}
            placeholder={msg("settings.browser.profiles.name")}
            aria-label={msg("settings.browser.profiles.name")}
            className={cn(TOUCH_FIELD_SM, "min-w-0 flex-1")}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") add();
            }}
          />
          <IconAction
            label={msg("settings.browser.profiles.add")}
            disabled={!name.trim()}
            onClick={add}
          >
            <Plus aria-hidden />
          </IconAction>
        </div>
      </SettingsRow>
      {profiles.length > 0 && (
        <ul className="flex flex-col pb-3">
          {profiles.map((profile) => (
            <li key={profile.id} className="flex min-h-9 items-center gap-1">
              {editing?.id === profile.id ? (
                <>
                  <Input
                    autoFocus
                    value={editing.name}
                    maxLength={PROFILE_NAME_MAX}
                    aria-label={msg("settings.browser.profiles.name")}
                    className={cn(TOUCH_FIELD_SM, "min-w-0 flex-1")}
                    onChange={(e) => setEditing({ ...editing, name: e.target.value })}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") rename();
                      if (e.key !== "Escape") return;
                      // Escape must not close the settings too.
                      e.stopPropagation();
                      setEditing(null);
                    }}
                  />
                  <IconAction label={msg("billing.payment_methods.save")} onClick={rename}>
                    <Check aria-hidden />
                  </IconAction>
                  <IconAction label={msg("shared.agent.cancel")} onClick={() => setEditing(null)}>
                    <X aria-hidden />
                  </IconAction>
                </>
              ) : (
                <>
                  <bdi className="min-w-0 flex-1 truncate text-sm">{profile.name}</bdi>
                  <IconAction
                    label={formatMsg("settings.browser.profiles.rename", { name: profile.name })}
                    onClick={() => setEditing(profile)}
                  >
                    <PencilSimple aria-hidden />
                  </IconAction>
                  <IconAction
                    label={formatMsg("settings.browser.profiles.clear", { name: profile.name })}
                    disabled={!mayClear}
                    onClick={() => setAsked({ profile, remove: false })}
                  >
                    <Eraser aria-hidden />
                  </IconAction>
                  <IconAction
                    label={formatMsg("settings.browser.profiles.delete", { name: profile.name })}
                    disabled={!mayClear}
                    onClick={() => setAsked({ profile, remove: true })}
                  >
                    <Trash aria-hidden />
                  </IconAction>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {profiles.length > 0 && (
        <PrefSelect
          icon={UserCircle}
          label={msg("settings.browser.default_profile")}
          description={msg("settings.browser.default_profile.description")}
          value={prefs.defaultProfile}
          options={[
            { value: DEFAULT_PROFILE, label: msg("agent.browser.profile_default") },
            ...profiles.map((p) => ({ value: p.id, label: p.name })),
          ]}
          onChange={(defaultProfile) => save({ defaultProfile })}
        />
      )}
      <ConfirmDialog
        open={asked !== null}
        onOpenChange={(open) => {
          if (!open && !busy) setAsked(null);
        }}
        title={
          asked
            ? formatMsg(
                asked.remove ? "settings.browser.profiles.delete" : "settings.browser.profiles.clear",
                { name: asked.profile.name },
              )
            : ""
        }
        description={msg("settings.browser.profiles.clear_body")}
        confirmLabel={msg(asked?.remove ? "datasets.action.delete" : "agent.browser.clear_confirm")}
        cancelLabel={msg("shared.agent.cancel")}
        onConfirm={() => void confirm()}
        variant="danger"
        pending={busy}
      />
    </>
  );
}

/** The address of the user's own search engine. Enter or leaving the field saves it. */
function CustomSearchRow({ value }: { value: string }) {
  const [draft, setDraft] = React.useState(value);
  const [invalid, setInvalid] = React.useState(false);
  const hint = React.useId();
  const commit = () => {
    const url = draft.trim();
    const wrong = url !== "" && !isSearchTemplate(url);
    setInvalid(wrong);
    if (!wrong) save({ customSearchUrl: url });
  };
  return (
    <SettingsRow
      icon={CursorText}
      label={msg("settings.browser.search_url")}
      description={
        <span id={hint} className={invalid ? "text-destructive" : undefined}>
          {msg(
            invalid ? "settings.browser.search_url.invalid" : "settings.browser.search_url.description",
          )}
        </span>
      }
    >
      <Input
        dir="ltr"
        inputMode="url"
        spellCheck={false}
        autoComplete="off"
        value={draft}
        placeholder="https://example.com/search?q=%s"
        aria-label={msg("settings.browser.search_url")}
        aria-describedby={hint}
        aria-invalid={invalid || undefined}
        className={cn(TOUCH_FIELD_SM, "w-full sm:w-64")}
        onChange={(e) => {
          setDraft(e.target.value);
          setInvalid(false);
        }}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit();
        }}
      />
    </SettingsRow>
  );
}

/** The browser rows. Nothing in remote mode, and nothing from a desktop app that cannot follow them. */
export function BrowserSettings() {
  const prefs = useBrowserPrefs();
  if (!isLocalMode() || !browserBridge()?.setDefaults) return null;
  return (
    <>
      <BrowserAccessRows />
      <ProfileRows prefs={prefs} />
      <PrefSelect<BrowserViewport>
        icon={AppWindow}
        label={msg("agent.browser.page_size")}
        description={msg("settings.browser.viewport.description")}
        value={prefs.viewport}
        options={(Object.keys(BROWSER_VIEWPORTS) as BrowserViewport[]).map((value) => ({
          value,
          label: msg(`agent.browser.page_size.${value}`),
        }))}
        onChange={(viewport) => save({ viewport })}
      />
      <PrefSelect
        icon={MagnifyingGlassPlus}
        label={msg("agent.browser.zoom")}
        description={msg("settings.browser.zoom.description")}
        value={String(prefs.zoom)}
        options={BROWSER_ZOOMS.map((zoom) => ({
          value: String(zoom),
          label: `${Math.round(zoom * 100)}%`,
        }))}
        onChange={(zoom) => save({ zoom: Number(zoom) })}
      />
      <PrefSelect<BrowserPrefs["appearance"]>
        icon={Moon}
        label={msg("settings.browser.appearance")}
        description={msg("settings.browser.appearance.description")}
        value={prefs.appearance}
        options={[
          { value: "system", label: msg("settings.browser.appearance.system") },
          { value: "light", label: msg("settings.browser.appearance.light") },
          { value: "dark", label: msg("settings.browser.appearance.dark") },
        ]}
        onChange={(appearance) => save({ appearance })}
      />
      <PrefSelect<SearchEngine>
        icon={MagnifyingGlass}
        label={msg("settings.browser.search")}
        description={msg("settings.browser.search.description")}
        value={prefs.searchEngine}
        options={[
          ...(Object.keys(SEARCH_ENGINES) as Array<keyof typeof SEARCH_ENGINES>).map((value) => ({
            value,
            label: SEARCH_ENGINES[value].name,
          })),
          { value: "custom" as const, label: msg("settings.browser.search.custom") },
        ]}
        onChange={(searchEngine) => save({ searchEngine })}
      />
      {prefs.searchEngine === "custom" && <CustomSearchRow value={prefs.customSearchUrl} />}
      <PrefSwitch
        icon={SidebarSimple}
        label={msg("settings.browser.floating")}
        description={msg("settings.browser.floating.description")}
        checked={prefs.floatingPreview}
        onChange={(floatingPreview) => save({ floatingPreview })}
      />
      <PrefSelect
        icon={Gauge}
        label={msg("settings.browser.rate")}
        description={msg("settings.browser.rate.description")}
        value={String(prefs.recordingRate)}
        options={["30", "60"].map((value) => ({
          value,
          label: formatMsg("settings.browser.rate.fps", { count: value }),
        }))}
        onChange={(rate) => save({ recordingRate: rate === "60" ? 60 : 30 })}
      />
      <PrefSwitch
        icon={Keyboard}
        label={msg("settings.browser.keys")}
        description={msg("settings.browser.keys.description")}
        checked={prefs.recordKeys}
        onChange={(recordKeys) => save({ recordKeys })}
      />
      <PrefSwitch
        icon={Target}
        label={msg("settings.browser.mouse")}
        description={msg("settings.browser.mouse.description")}
        checked={prefs.recordMouse}
        onChange={(recordMouse) => save({ recordMouse })}
      />
    </>
  );
}
