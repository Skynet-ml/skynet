"use client";

import * as React from "react";

import type { ProjectRules } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { useSavedDraft } from "@/shared/hooks/use-saved-draft";
import { msg } from "@/shared/lib/messages";
import { ArrowCounterClockwise, type Icon } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SettingsRow } from "@/shared/ui/settings-row";

type Rule = keyof ProjectRules;

/** What the rows of one project need, next to the general ones. */
export interface ProjectScope {
  /** The rules that the project replaces. */
  own: readonly Rule[];
  onReset: (rules: Rule[]) => void;
}

/** The engine's name of each rule, for the organization's policy. */
const PATHS: Readonly<Record<Rule, string>> = {
  titleInstructions: "threadTitleInstructions",
  commitModel: "sourceControlWriterModelSelection",
  commitStyle: "sourceControlWritingStyle",
  branchMode: "branchNamingMode",
  branchPrefix: "branchNamePrefix",
  branchInstructions: "branchNameInstructions",
  textModel: "textGenerationModelSelection",
  guideModel: "reviewGuideModelSelection",
  guideInstructions: "reviewGuideInstructions",
  doneAfterDays: "sidebarAutoSettleAfterDays",
  doneOnMerge: "sidebarAutoSettleOnMerge",
  keepWithPullRequest: "sidebarAutoSettleKeepPullRequests",
  autoPull: "defaultAutoPull",
  removeAgentCredits: "removeAgentCreditsOnMerge",
  permissionMode: "defaultRuntimeMode",
  responseStreaming: "responseStreamingMode",
  continueAfterRestart: "continueThreadsAfterServerUpdate",
  envMode: "defaultThreadEnvMode",
  startFromRemote: "newWorktreesStartFromOrigin",
  submodules: "worktreeSubmodules",
  worktreeCleanup: "worktreeCleanup",
  accounts: "providerInstances",
};

/** The rows of `rules`. In a project that replaces one of them, a button goes back to the general setting. */
export function RuleRow({
  rules,
  name,
  project,
  children,
}: {
  rules: Rule[];
  /** The title of the row, which names the button for a screen reader. */
  name: string;
  project?: ProjectScope;
  children: React.ReactNode;
}) {
  const own = rules.filter((rule) => project?.own.includes(rule));
  const general = msg("settings.worktrees.project.general");
  return (
    <ManagedRow paths={rules.map((rule) => PATHS[rule])}>
      <div className="border-b border-border/40 last:border-b-0">
        {children}
        {project && own.length > 0 && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="mb-2 ms-4 text-muted-foreground"
            aria-label={`${general}: ${name}`}
            onClick={() => project.onReset(own)}
          >
            <ArrowCounterClockwise className="size-3.5" aria-hidden />
            {general}
          </Button>
        )}
      </div>
    </ManagedRow>
  );
}

/** The longest instructions that the engine takes. */
const INSTRUCTIONS_MAX = 20_000;

/** Free instructions for the model. They save when the user leaves the field. */
export function InstructionsRow({
  icon,
  label,
  description,
  hint,
  value,
  onCommit,
}: {
  icon: Icon;
  label: string;
  description: string;
  hint: string;
  value: string;
  /** False when the engine refused it. */
  onCommit: (next: string) => Promise<boolean>;
}) {
  const { text, setText, commit } = useSavedDraft(value, onCommit);
  return (
    <div className="pb-3">
      <SettingsRow icon={icon} label={label} description={description}>
        {text && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="text-muted-foreground"
            aria-label={`${msg("review_guides.reset")}: ${label}`}
            onClick={() => void commit("")}
          >
            {msg("review_guides.reset")}
          </Button>
        )}
      </SettingsRow>
      <Textarea
        dir="auto"
        rows={4}
        maxLength={INSTRUCTIONS_MAX}
        value={text}
        aria-label={label}
        placeholder={hint}
        className="text-sm"
        onChange={(event) => setText(event.target.value)}
        onBlur={() => void commit(text.trim())}
      />
    </div>
  );
}
