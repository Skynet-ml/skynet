"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  deleteMod,
  getAppTheme,
  listMods,
  setModEnabled,
  type LookMod,
  type LookModResult,
} from "@/shared/lib/api";
import { CustomFrontendSetting } from "@/features/custom-frontends";
import { useCachedResource } from "@/shared/hooks/use-cached-resource";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import { parseCustomTheme } from "@/shared/lib/custom-theme";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { userErrorMessage } from "@/shared/lib/user-error";
import { useColorTheme } from "@/shared/providers";
import { EmptyState } from "@/shared/ui/empty-state";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Bone, IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Palette, Trash } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { cancelDelete, deleteWithUndo, isDeleteHeld, useHeldDeletes } from "@/shared/ui/undo-delete";
import { forgetColors, hideColors } from "../lib/color-removal";
import { useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { MODS_KEY, readMods } from "../lib/mods-resource";
import { EmptyStateSkeleton } from "./EmptyStateSkeleton";
import { LoadingArea } from "@/shared/ui/loading-area";

/** A mod saved again keeps its name, so the time of the save tells the two apart. */
const heldId = (mod: LookMod) => `mod:${mod.name}:${mod.updated_at}`;

/** The list while it loads: bones in the shape of a row. */
function ModsSkeleton() {
  const rows = useSkeletonRows(MODS_KEY, 50, 2);
  if (rows === 0) {
    return (
      <EmptyStateSkeleton
        title={msg("settings.mods.empty")}
        description={msg("settings.mods.empty_description")}
      />
    );
  }
  return (
    <div role="status">
      <span className="sr-only">{msg("share.loading")}</span>
      <ul
        aria-hidden="true"
        className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50 empty:hidden"
      >
        {Array.from({ length: rows }, (_, row) => (
          <li key={row} className="flex items-center justify-between gap-3 px-3 py-2">
            <div className="flex min-w-0 flex-1 flex-col">
              <Skeleton width="40%" height={14} containerClassName="flex h-5 items-center" />
              <Skeleton width="65%" height={12} containerClassName="flex h-4 items-center" />
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <Bone className="h-5 w-9 rounded-full" />
              <IconButtonBone />
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Settings → Mods: the look mods the assistant saved on the account. A mod is
 * on while the app's colors come from it, so a new theme or Remove colors turns
 * it off. The switch applies or clears the look; Delete removes the mod.
 */
export function ModsTab() {
  const { customTheme, setCustomTheme } = useColorTheme();
  const {
    data,
    failed: loadFailed,
    loading,
    reload: load,
    set,
    stale,
  } = useCachedResource(MODS_KEY, readMods);
  const held = useHeldDeletes();
  const mods = data?.mods.filter((mod) => !held.has(heldId(mod)));
  const wait = useFirstLoadWait(MODS_KEY, !mods && !loadFailed, loadFailed);
  const sectionRef = React.useRef<HTMLElement>(null);
  useRememberedCount(MODS_KEY, mods && !loadFailed ? mods.length : null);
  // One action at a time for all rows: two at once could leave the wrong colors on screen.
  const [busy, setBusy] = React.useState(false);
  // The switch the user just moved: it shows the new side until the server answers.
  const [moved, setMoved] = React.useState<{ name: string; on: boolean } | null>(null);
  // Only one mod colors the app, so turning one on turns the others off. In the Undo time of
  // "Remove colors" the server still has the colors, but no mod colors the app.
  const isOn = (mod: LookMod) =>
    !moved ? mod.on && customTheme !== null : mod.name === moved.name ? moved.on : mod.on && !moved.on;

  // The on state comes from the server's colors, so read again when the colors change here.
  const shownTheme = React.useRef(customTheme);
  React.useEffect(() => {
    if (shownTheme.current === customTheme) return;
    shownTheme.current = customTheme;
    load();
  }, [load, customTheme]);

  // A linked Mac app shows the mods of the hosted account.
  React.useEffect(() => onLinkChange(load), [load]);

  const apply = (result: LookModResult) => {
    // A late answer for the former account must not color the next one.
    if (stale()) return;
    const patch = result.client_patch;
    if (!patch) return;
    setCustomTheme(patch.custom_theme === null ? null : parseCustomTheme(patch.custom_theme));
  };

  const run = (action: () => Promise<LookModResult>) => {
    setBusy(true);
    action()
      .then(apply)
      .catch((err: unknown) => {
        if (!stale()) toast.error(userErrorMessage(err));
      })
      .finally(() => {
        setBusy(false);
        setMoved(null);
        // Also after a refusal: another device or the assistant can have deleted the mod.
        load();
      });
  };

  const toggle = (name: string, on: boolean) => {
    if (busy) return;
    setMoved({ name, on });
    run(async () => {
      const result = await setModEnabled(name, on);
      // The kept list changes with the answer, so the switch does not jump back before the reload.
      if (data && result.client_patch) {
        const shown = (mod: LookMod) => (mod.name === name ? on : mod.on && !on);
        set({ ...data, mods: data.mods.map((mod) => ({ ...mod, on: shown(mod) })) });
      }
      return result;
    });
  };

  const remove = (mod: LookMod, event: React.MouseEvent<HTMLElement>) => {
    const id = heldId(mod);
    const wasOn = isOn(mod);
    const dialog = event.currentTarget.closest<HTMLElement>("[role=dialog]");
    const buttons = () =>
      [...(sectionRef.current?.querySelectorAll<HTMLElement>("li:not([data-leaving])") ?? [])].map(
        (row) => row.querySelector<HTMLElement>("button:last-of-type"),
      );
    const at = buttons().indexOf(event.currentTarget as HTMLElement);
    const started = deleteWithUndo({
      id,
      message: formatMsg("settings.mods.delete_undo", { name: mod.name }),
      failed: msg("settings.mods.delete_failed"),
      send: async () => {
        const now = (await listMods()).mods.find(({ name }) => name === mod.name);
        if (!isDeleteHeld(id)) return;
        // Saved again or turned on meanwhile, for example from a chat: the mod stays.
        if (now && (heldId(now) !== id || (now.on && !mod.on))) cancelDelete(id);
        else if (now) {
          const { client_patch: colorsWent } = await deleteMod(mod.name);
          // Another mod can be on by now, so read the colors and do not just clear them.
          if (colorsWent) {
            forgetColors();
            try {
              const { custom_theme } = await getAppTheme();
              if (!stale()) setCustomTheme(parseCustomTheme(custom_theme));
            } catch {
              // The mod is gone, so a failed read of the colors is not a failed delete.
            }
          }
        }
        load();
      },
      event,
      // After Undo the row is back in its place; else the next mod is there.
      focusAfter: () => (buttons()[at] ?? buttons().at(-1) ?? dialog)?.focus(),
    });
    if (started && wasOn && customTheme) {
      setCustomTheme(null);
      hideColors({ id, theme: customTheme, stale });
    }
  };

  return (
    <section ref={sectionRef} className="flex flex-col gap-2.5">
      <SettingsHeading icon={Palette}>{msg("settings.mods.title")}</SettingsHeading>
      {loadFailed ? (
        <InlineErrorRow
          message={msg("settings.mods.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={load} loading={loading} />
          }
        />
      ) : !mods ? (
        <LoadingArea wait={wait}>
          <ModsSkeleton />
        </LoadingArea>
      ) : mods.length === 0 ? (
        <EmptyState
          variant="compact"
          icon={Palette}
          iconWrap="tile"
          title={msg("settings.mods.empty")}
          description={msg("settings.mods.empty_description")}
        />
      ) : (
        <RowList className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
          {mods.map((mod) => (
            <RemovableRow key={mod.name} className="flex items-center justify-between gap-3 px-3 py-2">
              <div className="flex min-w-0 flex-col">
                <span className="flex items-center gap-2">
                  <code dir="ltr" className="truncate font-mono text-sm">
                    {mod.name}
                  </code>
                  {isOn(mod) && (
                    <span className="bg-primary/10 px-1.5 text-[11px] font-medium text-primary">
                      {msg("settings.mods.on")}
                    </span>
                  )}
                </span>
                {mod.description && (
                  <span dir="auto" className="truncate text-xs text-muted-foreground">
                    {mod.description}
                  </span>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Switch
                  checked={isOn(mod)}
                  // The moved switch keeps its color and the focus; `toggle` ignores a second click.
                  disabled={busy && moved?.name !== mod.name}
                  aria-busy={moved?.name === mod.name || undefined}
                  onCheckedChange={(on) => toggle(mod.name, on)}
                  aria-label={formatMsg("settings.mods.toggle_aria", { name: mod.name })}
                />
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                  disabled={busy}
                  onClick={(event) => remove(mod, event)}
                  aria-label={formatMsg("settings.mods.delete_aria", { name: mod.name })}
                >
                  <Trash aria-hidden="true" />
                </Button>
              </div>
            </RemovableRow>
          ))}
        </RowList>
      )}
      <CustomFrontendSetting />
    </section>
  );
}
