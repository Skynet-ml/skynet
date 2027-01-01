"use client";

import * as React from "react";

import type { ModelChoice, TextRules } from "@/features/local-engine/types";
import { useSavedDraft } from "@/shared/hooks/use-saved-draft";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  ChatText,
  DownloadSimple,
  GitBranch,
  GitCommit,
  GitMerge,
  GitPullRequest,
  PencilSimpleLine,
  TextAlignLeft,
  TextT,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import type { TextModelsState } from "../hooks/use-text-models";
import { InstructionsRow, RuleRow, type ProjectScope } from "./RuleRow";
import { TextModelMenu } from "./TextModelMenu";

/** The longest branch prefix that the engine takes. */
const PREFIX_MAX = 100;

/** The start of each new branch name. It saves when the user leaves the field or presses Enter. */
function PrefixRow({ value, onCommit }: { value: string; onCommit: (next: string) => Promise<boolean> }) {
  const { text, setText, commit } = useSavedDraft(value, onCommit);
  const label = msg("text_rules.branch_prefix");
  return (
    <SettingsRow icon={TextT} label={label} description={msg("text_rules.branch_prefix_description")}>
      <Input
        dir="ltr"
        spellCheck={false}
        autoComplete="off"
        maxLength={PREFIX_MAX}
        value={text}
        placeholder={msg("text_rules.branch_prefix_none")}
        aria-label={label}
        className={cn(TOUCH_FIELD_SM, "w-full sm:w-64")}
        onChange={(event) => setText(event.target.value)}
        onBlur={() => void commit(text.trim())}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
        }}
      />
    </SettingsRow>
  );
}

/** How the engine writes titles, commits and branch names, and how it pulls and merges. The same rows show the general rules and those of one project. */
export function TextRulesRows({
  rules,
  models,
  follows,
  project,
  onChange,
}: {
  rules: TextRules;
  models: TextModelsState;
  /** The model that writes commits without a choice here. */
  follows: ModelChoice | null;
  project?: ProjectScope;
  /** False when the engine refused the change. */
  onChange: (change: Partial<TextRules>) => Promise<boolean>;
}) {
  const { commitStyle, commitModel, branchMode } = rules;
  const style = (change: Partial<TextRules["commitStyle"]>) =>
    onChange({ commitStyle: { ...commitStyle, ...change } });
  return (
    <>
      <RuleRow rules={["titleInstructions"]} name={msg("text_rules.titles")} project={project}>
        <InstructionsRow
          icon={ChatText}
          label={msg("text_rules.titles")}
          description={msg("text_rules.titles_description")}
          hint={msg("text_rules.titles_hint")}
          value={rules.titleInstructions}
          onCommit={(titleInstructions) => onChange({ titleInstructions })}
        />
      </RuleRow>
      <RuleRow rules={["commitModel"]} name={msg("text_rules.commit_model")} project={project}>
        <SettingsRow
          icon={PencilSimpleLine}
          label={msg("text_rules.commit_model")}
          description={msg("text_rules.commit_model_description")}
        >
          {commitModel && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="text-muted-foreground"
              aria-label={`${msg("review_guides.reset")}: ${msg("text_rules.commit_model")}`}
              onClick={() => onChange({ commitModel: null })}
            >
              {msg("review_guides.reset")}
            </Button>
          )}
          <TextModelMenu
            source={models}
            choice={commitModel}
            follows={follows}
            onChange={(next) => onChange({ commitModel: next })}
          />
        </SettingsRow>
      </RuleRow>
      <RuleRow rules={["commitStyle"]} name={msg("text_rules.style")} project={project}>
        <PrefSelect<TextRules["commitStyle"]["mode"]>
          icon={GitCommit}
          label={msg("text_rules.style")}
          description={msg("text_rules.style_description")}
          value={commitStyle.mode}
          options={[
            { value: "repo_conventions", label: msg("text_rules.style_repo") },
            { value: "conventional_commits", label: msg("text_rules.style_conventional") },
            { value: "custom", label: msg("text_rules.custom") },
          ]}
          onChange={(mode) => style({ mode })}
        />
        {commitStyle.mode === "custom" && (
          <InstructionsRow
            icon={TextAlignLeft}
            label={msg("text_rules.style_instructions")}
            description={msg("text_rules.style_instructions_description")}
            hint={msg("text_rules.style_hint")}
            value={commitStyle.instructions}
            onCommit={(instructions) => style({ instructions })}
          />
        )}
        <PrefSwitch
          icon={GitPullRequest}
          label={msg("text_rules.templates")}
          description={msg("text_rules.templates_description")}
          checked={commitStyle.useTemplates}
          onChange={(useTemplates) => style({ useTemplates })}
        />
      </RuleRow>
      <RuleRow
        rules={["branchMode", "branchPrefix", "branchInstructions"]}
        name={msg("text_rules.branches")}
        project={project}
      >
        <PrefSelect<TextRules["branchMode"]>
          icon={GitBranch}
          label={msg("text_rules.branches")}
          description={msg("text_rules.branches_description")}
          value={branchMode}
          options={[
            { value: "static", label: msg("text_rules.branch_static") },
            { value: "semantic", label: msg("text_rules.branch_semantic") },
            { value: "custom", label: msg("text_rules.custom") },
          ]}
          onChange={(next) => onChange({ branchMode: next })}
        />
        {branchMode === "static" && (
          <PrefixRow value={rules.branchPrefix} onCommit={(branchPrefix) => onChange({ branchPrefix })} />
        )}
        {branchMode === "custom" && (
          <InstructionsRow
            icon={TextAlignLeft}
            label={msg("text_rules.branch_instructions")}
            description={msg("text_rules.branch_instructions_description")}
            hint={msg("text_rules.branch_hint")}
            value={rules.branchInstructions}
            onCommit={(branchInstructions) => onChange({ branchInstructions })}
          />
        )}
      </RuleRow>
      <RuleRow rules={["autoPull"]} name={msg("text_rules.auto_pull")} project={project}>
        <PrefSwitch
          icon={DownloadSimple}
          label={msg("text_rules.auto_pull")}
          description={msg("text_rules.auto_pull_more")}
          checked={rules.autoPull}
          onChange={(autoPull) => onChange({ autoPull })}
        />
      </RuleRow>
      <RuleRow rules={["removeAgentCredits"]} name={msg("text_rules.agent_credits")} project={project}>
        <PrefSwitch
          icon={GitMerge}
          label={msg("text_rules.agent_credits")}
          description={msg("text_rules.agent_credits_more")}
          checked={rules.removeAgentCredits}
          onChange={(removeAgentCredits) => onChange({ removeAgentCredits })}
        />
      </RuleRow>
    </>
  );
}
