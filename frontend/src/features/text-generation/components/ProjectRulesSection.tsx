"use client";

import * as React from "react";

import { folderName, listConversations, PERMISSION_MODES } from "@/features/agent-panel";
import { engineCall } from "@/features/local-engine";
import type { PermissionMode, ProjectRules, ProjectRulesState } from "@/features/local-engine/types";
import { PROJECT_RULES_CHANGED_EVENT } from "@/features/local-runtime";
import { CHAT_MODE_LABEL, CHAT_MODES } from "@/shared/lib/chat-mode";
import { msg } from "@/shared/lib/messages";
import {
  ArrowClockwise,
  BookOpenText,
  CheckCircle,
  CloudArrowDown,
  Folder,
  GitBranch,
  GitMerge,
  GitPullRequest,
  PencilSimpleLine,
  ShieldCheck,
  TextAlignLeft,
  UserCircle,
} from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { PairedFields } from "@/shared/ui/paired-may";
import { useSavedRules } from "../hooks/use-saved-rules";
import { useTextModels } from "../hooks/use-text-models";
import { TEXT_RULES_CHANGED_EVENT } from "../lib/text-models";
import { ProjectModelRow } from "./ChatModelRow";
import { LoadFailed } from "./LoadFailed";
import { ProjectRepositories } from "./ProjectRepositories";
import { InstructionsRow, RuleRow } from "./RuleRow";
import { TextModelMenu } from "./TextModelMenu";
import { TextRulesRows } from "./TextRulesRows";
import { CleanupRuleDialog, WorktreeCleanupRows } from "./WorktreeCleanupRows";

interface Change {
  set?: Partial<ProjectRules>;
  reset?: Array<keyof ProjectRules>;
}
/** The days that a project starts with when the user turns the rule on. The engine has the same default. */
const DEFAULT_DAYS = 7;

// The general value behind a reset rule is not known here, so a reset shows with the engine's answer.
const preview = ({ rules, own }: ProjectRulesState, { set = {} }: Change): ProjectRulesState => ({
  rules: { ...rules, ...set, accounts: { ...rules.accounts, ...set.accounts } },
  own: [...new Set([...own, ...(Object.keys(set) as Array<keyof ProjectRules>)])],
});

/** The rules of one project. Each one follows the general setting until the user changes it here. */
function ProjectRulesRows({ folder }: { folder: string }) {
  const read = React.useCallback(() => engineCall<ProjectRulesState>("projectRules", "get", folder), [folder]);
  const { shown, value, failed, refreshing, reload, change } = useSavedRules(read, preview, async (next: Change) => {
    const saved = await engineCall<ProjectRulesState>("projectRules", "change", folder, next);
    window.dispatchEvent(new Event(PROJECT_RULES_CHANGED_EVENT));
    return saved;
  });
  const [asking, setAsking] = React.useState(false);
  const models = useTextModels();
  React.useEffect(() => {
    const again = () => void reload();
    window.addEventListener(TEXT_RULES_CHANGED_EVENT, again);
    return () => window.removeEventListener(TEXT_RULES_CHANGED_EVENT, again);
  }, [reload]);
  if (!shown) return null;
  if (failed) return <LoadFailed busy={refreshing} onRetry={() => void reload()} />;
  if (!value) return <Bone className="my-3 h-24 w-full" />;
  const { rules, own } = value;
  const set = (next: Partial<ProjectRules>) => change({ set: next });
  const project = {
    own,
    onReset: (reset: Array<keyof ProjectRules>) => {
      // The general rules can delete worktrees that the project keeps.
      if (reset.includes("worktreeCleanup")) setAsking(true);
      else void change({ reset });
    },
  };
  const accounts = models.models?.lists.accounts.filter(({ installed, account }) => installed && account in rules.accounts) ?? [];
  const days = rules.doneAfterDays;
  return (
    <>
      <PairedFields call="POST /local/engine/v1/projects/setDefaultModel">
        <ProjectModelRow folder={folder} source={models} />
      </PairedFields>
      <PairedFields call="POST /local/engine/v1/projectRules/change">
        <RuleRow rules={["permissionMode"]} name={msg("project_rules.mode")} project={project}>
          <PrefSelect<PermissionMode>
            icon={ShieldCheck}
            label={msg("project_rules.mode")}
            description={msg("project_rules.mode.description")}
            value={rules.permissionMode}
            options={CHAT_MODES.map((mode) => ({
              value: PERMISSION_MODES[mode],
              label: CHAT_MODE_LABEL[mode](),
            }))}
            onChange={(permissionMode) => set({ permissionMode })}
          />
        </RuleRow>
        {accounts.length > 0 && (
          <RuleRow rules={["accounts"]} name={msg("project_rules.accounts")} project={project}>
            <SettingsRow
              icon={UserCircle}
              label={msg("project_rules.accounts")}
              description={msg("project_rules.accounts.description")}
            >
              {null}
            </SettingsRow>
            {accounts.map(({ account, name, email }) => (
              <PrefSwitch
                key={account}
                icon={UserCircle}
                label={name}
                description={email ? <bdi>{email}</bdi> : null}
                checked={rules.accounts[account] ?? null}
                onChange={(on) => set({ accounts: { [account]: on } })}
              />
            ))}
          </RuleRow>
        )}
        <RuleRow rules={["responseStreaming"]} name={msg("settings.chat.streaming")} project={project}>
          <PrefSelect<ProjectRules["responseStreaming"]>
            icon={TextAlignLeft}
            label={msg("settings.chat.streaming")}
            description={msg("settings.chat.streaming.description")}
            value={rules.responseStreaming}
            options={[
              { value: "paragraph", label: msg("settings.chat.streaming.paragraph") },
              { value: "turn", label: msg("settings.chat.streaming.turn") },
            ]}
            onChange={(responseStreaming) => set({ responseStreaming })}
          />
        </RuleRow>
        <RuleRow rules={["continueAfterRestart"]} name={msg("settings.chat.continue")} project={project}>
          <PrefSwitch
            icon={ArrowClockwise}
            label={msg("settings.chat.continue")}
            description={msg("settings.chat.continue.description")}
            checked={rules.continueAfterRestart}
            onChange={(continueAfterRestart) => set({ continueAfterRestart })}
          />
        </RuleRow>
        <RuleRow rules={["startFromRemote"]} name={msg("agent.worktree.from_origin")} project={project}>
          <PrefSwitch
            icon={CloudArrowDown}
            label={msg("agent.worktree.from_origin")}
            description={msg("settings.worktrees.from_origin.description")}
            checked={rules.startFromRemote}
            onChange={(startFromRemote) => set({ startFromRemote })}
          />
        </RuleRow>
        <RuleRow rules={["submodules"]} name={msg("settings.worktrees.submodules")} project={project}>
          <PrefSelect<NonNullable<ProjectRules["submodules"]> | "project">
            icon={GitBranch}
            label={msg("settings.worktrees.submodules")}
            description={msg("settings.worktrees.submodules.description")}
            value={rules.submodules ?? "project"}
            options={[
              { value: "project", label: msg("settings.worktrees.submodules.project") },
              { value: "recursive", label: msg("settings.worktrees.submodules.all") },
              { value: "top-level", label: msg("settings.worktrees.submodules.top") },
              { value: "none", label: msg("settings.worktrees.submodules.none") },
            ]}
            onChange={(picked) => set({ submodules: picked === "project" ? null : picked })}
          />
        </RuleRow>
        <RuleRow rules={["worktreeCleanup"]} name={msg("project_rules.cleanup")} project={project}>
          <WorktreeCleanupRows
            inProject
            rules={rules.worktreeCleanup}
            onSave={(patch) => set({ worktreeCleanup: { ...rules.worktreeCleanup, ...patch } })}
          />
        </RuleRow>
        <CleanupRuleDialog
          open={asking}
          onCancel={() => setAsking(false)}
          onConfirm={() => {
            setAsking(false);
            void change({ reset: ["worktreeCleanup"] });
          }}
        />
        <RuleRow rules={["doneAfterDays"]} name={msg("organise_chats_settings.auto_done")} project={project}>
          <SettingsRow
            inline={days === null}
            icon={CheckCircle}
            label={msg("organise_chats_settings.auto_done")}
            description={msg("organise_chats_settings.auto_done_description")}
          >
            {days !== null && (
              <span className="flex items-center gap-2 pe-1">
                <NumberInput
                  size="sm"
                  className="w-28"
                  min={1}
                  max={90}
                  value={days}
                  aria-label={msg("organise_chats_settings.days_label")}
                  onChange={(doneAfterDays) => set({ doneAfterDays })}
                />
                <span className="text-xs text-muted-foreground">{msg("organise_chats_settings.days")}</span>
              </span>
            )}
            <Switch
              checked={days !== null}
              aria-label={msg("organise_chats_settings.auto_done")}
              onCheckedChange={(on) => set({ doneAfterDays: on ? DEFAULT_DAYS : null })}
            />
          </SettingsRow>
        </RuleRow>
        <RuleRow rules={["doneOnMerge"]} name={msg("organise_chats_settings.on_merge")} project={project}>
          <PrefSwitch
            icon={GitMerge}
            label={msg("organise_chats_settings.on_merge")}
            description={msg("organise_chats_settings.on_merge_description")}
            checked={rules.doneOnMerge}
            onChange={(doneOnMerge) => set({ doneOnMerge })}
          />
        </RuleRow>
        <RuleRow rules={["keepWithPullRequest"]} name={msg("organise_chats_settings.keep_pr")} project={project}>
          <PrefSwitch
            icon={GitPullRequest}
            label={msg("organise_chats_settings.keep_pr")}
            description={msg("organise_chats_settings.keep_pr_description")}
            checked={rules.keepWithPullRequest}
            onChange={(keepWithPullRequest) => set({ keepWithPullRequest })}
          />
        </RuleRow>
        <RuleRow rules={["textModel"]} name={msg("text_generation.label")} project={project}>
          <SettingsRow
            icon={PencilSimpleLine}
            label={msg("text_generation.label")}
            description={msg("text_generation.description")}
          >
            <TextModelMenu
              source={models}
              choice={rules.textModel}
              follows={null}
              onChange={(textModel) => set({ textModel })}
            />
          </SettingsRow>
        </RuleRow>
        <TextRulesRows rules={rules} models={models} follows={rules.textModel} project={project} onChange={set} />
        <RuleRow rules={["guideModel"]} name={msg("review_guides.model")} project={project}>
          <SettingsRow
            icon={BookOpenText}
            label={msg("review_guides.model")}
            description={msg("review_guides.model_more")}
          >
            <TextModelMenu
              source={models}
              choice={rules.guideModel}
              follows={rules.commitModel ?? rules.textModel}
              readersOnly
              onChange={(guideModel) => set({ guideModel })}
            />
          </SettingsRow>
        </RuleRow>
        <RuleRow rules={["guideInstructions"]} name={msg("review_guides.instructions")} project={project}>
          <InstructionsRow
            icon={TextAlignLeft}
            label={msg("review_guides.instructions")}
            description={msg("review_guides.instructions_more")}
            hint={msg("review_guides.instructions_hint")}
            value={rules.guideInstructions}
            onCommit={(guideInstructions) => set({ guideInstructions })}
          />
        </RuleRow>
      </PairedFields>
    </>
  );
}

/** The folders of the user's local chats, the newest first. */
async function localProjects(): Promise<string[]> {
  const chats = (await listConversations({ previews: false })) ?? [];
  const paths = chats.flatMap(({ workspace }) =>
    workspace?.provider === "local" && workspace.path ? [workspace.path] : [],
  );
  return [...new Set(paths)];
}

/** A project, and the rules that count only in it. Nothing while the engine is off, and without a project. */
export function ProjectRulesSection() {
  const { state } = useTextModels();
  const [projects, setProjects] = React.useState<string[]>([]);
  const [picked, setPicked] = React.useState<string | null>(null);
  React.useEffect(() => {
    let gone = false;
    localProjects()
      .then((read) => !gone && setProjects(read))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, []);
  const project = picked ?? projects[0];
  if (state === "off" || !project) return null;
  const names = projects.map(folderName);
  return (
    <section aria-label={msg("project_rules.title")} className="border-t border-border/40">
      <PrefSelect
        icon={Folder}
        label={msg("project_rules.title")}
        description={msg("project_rules.description")}
        value={project}
        options={projects.map((path, i) => ({
          value: path,
          // Two projects with one folder name need their full paths.
          label: names.filter((name) => name === names[i]).length > 1 ? path : names[i]!,
          icon: Folder,
        }))}
        onChange={setPicked}
      />
      <ProjectRulesRows key={project} folder={project} />
      <ProjectRepositories key={`${project}:repositories`} folder={project} />
    </section>
  );
}
