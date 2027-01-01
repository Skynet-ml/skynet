"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  addAccountSkill,
  deleteAccountSkill,
  isStorageQuotaError,
  setAccountSkillEnabled,
  type AccountSkill,
} from "@/shared/lib/api";
import { useCachedResource } from "@/shared/hooks/use-cached-resource";
import { ACCOUNT_SKILLS_KEY } from "@/shared/lib/account-skills";
import { tI18n } from "@/shared/lib/i18n";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Bone, IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { BookOpenText, FileText, FolderPlus, Trash } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { readAccountSkills } from "../lib/account-skills-resource";
import { useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { skillUpload } from "../lib/skill-upload";
import { EmptyStateSkeleton } from "./EmptyStateSkeleton";
import { LoadingArea } from "@/shared/ui/loading-area";

/** The list while it loads: bones in the shape of a row. */
function SkillsSkeleton() {
  const rows = useSkeletonRows(ACCOUNT_SKILLS_KEY, 53, 1);
  if (rows === 0) {
    return (
      <EmptyStateSkeleton
        title={msg("settings.skills.empty")}
        description={msg("settings.skills.empty_description")}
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
 * Settings → Skills: the skills of the hosted account, which the web chat's
 * agent can load. The user adds a skill from its folder or its SKILL.md.
 */
export function SkillsTab() {
  const { data, failed, loading, reload, set, stale } = useCachedResource(
    ACCOUNT_SKILLS_KEY,
    readAccountSkills,
  );
  const skills = data?.skills;
  const wait = useFirstLoadWait(ACCOUNT_SKILLS_KEY, !skills && !failed, failed);
  useRememberedCount(ACCOUNT_SKILLS_KEY, skills && !failed ? skills.length : null);
  // One action at a time, so two uploads cannot race for one name.
  const [busy, setBusy] = React.useState(false);
  // The switch the user just moved: it shows the new side until the server answers.
  const [moved, setMoved] = React.useState<{ id: string; on: boolean } | null>(null);
  const [confirm, setConfirm] = React.useState<AccountSkill | null>(null);
  const folderInput = React.useRef<HTMLInputElement>(null);
  const fileInput = React.useRef<HTMLInputElement>(null);

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      // The storage dialog already shows a full account.
      if (!stale() && !isStorageQuotaError(err)) toast.error(userErrorMessage(err));
    } finally {
      setBusy(false);
      setMoved(null);
      // Also after a refusal: another tab can have changed the skills.
      reload();
    }
  };

  const toggle = (skill: AccountSkill, on: boolean) => {
    if (busy) return;
    setMoved({ id: skill.id, on });
    void run(async () => {
      const saved = await setAccountSkillEnabled(skill.id, on);
      // The kept list changes with the answer, so the switch does not jump back before the reload.
      if (skills) set({ skills: skills.map((row) => (row.id === saved.id ? saved : row)) });
    });
  };

  const pick = (event: React.ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(event.target.files ?? []);
    // The same folder can be picked again after a fix.
    event.target.value = "";
    if (picked.length === 0) return;
    const upload = skillUpload(picked);
    if ("files" in upload) void run(() => addAccountSkill(upload.files));
    else
      toast.error(tI18n(upload.refusal, "limit" in upload ? { limit: upload.limit } : undefined));
  };

  return (
    <section className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SettingsHeading icon={BookOpenText}>{msg("settings.skills.title")}</SettingsHeading>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            disabled={busy}
            onClick={() => folderInput.current?.click()}
            aria-label={msg("settings.skills.add_folder")}
          >
            <FolderPlus aria-hidden="true" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            disabled={busy}
            onClick={() => fileInput.current?.click()}
            aria-label={msg("settings.skills.add_file")}
          >
            <FileText aria-hidden="true" />
          </Button>
        </div>
      </div>
      <input
        ref={folderInput}
        type="file"
        className="hidden"
        onChange={pick}
        // React's types do not know the attribute that picks a folder.
        {...{ webkitdirectory: "" }}
      />
      <input ref={fileInput} type="file" accept=".md" className="hidden" onChange={pick} />
      {failed ? (
        <InlineErrorRow
          message={msg("settings.skills.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      ) : !skills ? (
        <LoadingArea wait={wait}>
          <SkillsSkeleton />
        </LoadingArea>
      ) : skills.length === 0 ? (
        <EmptyState
          variant="compact"
          icon={BookOpenText}
          iconWrap="tile"
          title={msg("settings.skills.empty")}
          description={msg("settings.skills.empty_description")}
        />
      ) : (
        <RowList className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
          {skills.map((skill) => (
            <RemovableRow key={skill.id} className="flex items-center justify-between gap-3 px-3 py-2">
              <div className="flex min-w-0 flex-1 flex-col">
                <span dir="auto" className="truncate text-sm">
                  {skill.name}
                </span>
                {skill.description && (
                  <span
                    dir="auto"
                    title={skill.description}
                    className="truncate text-xs text-muted-foreground"
                  >
                    {skill.description}
                  </span>
                )}
                {!skill.listed && (
                  <span className="text-xs text-muted-foreground">
                    {formatMsg("settings.skills.only_named", { name: `\u2068$${skill.name}\u2069` })}
                  </span>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Switch
                  checked={moved?.id === skill.id ? moved.on : skill.enabled}
                  // The moved switch keeps its color and the focus; `toggle` ignores a second click.
                  disabled={busy && moved?.id !== skill.id}
                  aria-busy={moved?.id === skill.id || undefined}
                  onCheckedChange={(on) => toggle(skill, on)}
                  aria-label={formatMsg("settings.skills.toggle_aria", { name: skill.name })}
                />
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                  disabled={busy}
                  onClick={() => setConfirm(skill)}
                  aria-label={formatMsg("settings.skills.delete_aria", { name: skill.name })}
                >
                  <Trash aria-hidden="true" />
                </Button>
              </div>
            </RemovableRow>
          ))}
        </RowList>
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(open) => !open && setConfirm(null)}
        title={msg("settings.skills.confirm_title")}
        description={formatMsg("settings.skills.confirm_body", {
          name: `\u2068${confirm?.name ?? ""}\u2069`,
        })}
        confirmLabel={msg("settings.skills.delete")}
        cancelLabel={msg("settings.security.macs.cancel")}
        onConfirm={() =>
          confirm && void run(() => deleteAccountSkill(confirm.id)).then(() => setConfirm(null))
        }
        variant="danger"
        pending={busy}
      />
    </section>
  );
}
