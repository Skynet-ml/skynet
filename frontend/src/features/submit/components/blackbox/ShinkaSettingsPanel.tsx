"use client";

import type { ReactNode } from "react";

import { HelpTip } from "@/shared/ui/help-tip";
import { ChartLineUp, DiceFive, Funnel } from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { Segmented } from "@/shared/ui/segmented";
import { SUBSCRIPTION_MAX_PARALLEL_SESSIONS, type SubscriptionCli } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { tip, type TooltipKey } from "@/shared/lib/tooltips";
import type { MessageKey } from "@/shared/lib/generated/ui-catalog";
import type {
  BlackboxShinkaParentSelection,
  BlackboxShinkaSettings,
} from "@/shared/types/api";

import {
  PARENT_SELECTION_FIELDS,
  SHINKA_LIMITS,
  type ShinkaStepperField,
} from "../../lib/shinka-settings";
import { Disclosure } from "../Disclosure";
import { Field } from "./shared";

const PARENT_SELECTIONS: ReadonlyArray<{
  value: BlackboxShinkaParentSelection;
  icon: ReactNode;
}> = [
  { value: "weighted", icon: <DiceFive className="size-3.5" aria-hidden="true" /> },
  { value: "power_law", icon: <ChartLineUp className="size-3.5" aria-hidden="true" /> },
  { value: "beam_search", icon: <Funnel className="size-3.5" aria-hidden="true" /> },
];

// One shared column track, so the steppers line up across groups and a group
// with an odd field count leaves no half row.
const FIELDS = "grid grid-cols-[repeat(auto-fill,minmax(9.5rem,1fr))] items-end gap-x-4 gap-y-3";

function Group({
  title,
  spacious = false,
  children,
}: {
  title: string;
  // Switch rows with their own fields need more air between them.
  spacious?: boolean;
  children: ReactNode;
}) {
  // The rule sits on a wrapper: on the fieldset itself the legend would cut
  // through the border line.
  return (
    <div className="border-t border-border/60 pt-4 first:border-t-0 first:pt-0">
      <fieldset>
        <legend className="mb-3 text-sm font-medium text-foreground">{title}</legend>
        <div className={spacious ? "space-y-5" : "space-y-3"}>{children}</div>
      </fieldset>
    </div>
  );
}

/**
 * ShinkaEvolve's search settings, folded behind a disclosure in the settings
 * step. Every control starts at the backend's default, so a closed panel and
 * an untouched open one submit the same run.
 */
export function ShinkaSettingsPanel({
  settings: s,
  onChange,
  open,
  onOpenChange,
  label,
  subscriptionCli,
}: {
  settings: BlackboxShinkaSettings;
  onChange: (next: BlackboxShinkaSettings) => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Overrides the disclosure title, e.g. with plainer guided copy. */
  label?: string;
  /** The proposer's CLI subscription; it caps the parallel proposals (SKY-1248). */
  subscriptionCli?: SubscriptionCli | null;
}) {
  const updateShinka = (patch: Partial<BlackboxShinkaSettings>) => onChange({ ...s, ...patch });

  const numberField = (field: ShinkaStepperField) => {
    const { min, step } = SHINKA_LIMITS[field];
    const max =
      field === "max_parallel_proposals" && subscriptionCli
        ? Math.min(SHINKA_LIMITS[field].max, SUBSCRIPTION_MAX_PARALLEL_SESSIONS[subscriptionCli])
        : SHINKA_LIMITS[field].max;
    const id = `bb-shinka-${field}`;
    return (
      <Field
        key={field}
        label={msg(`submit.blackbox.shinka.${field}` as MessageKey)}
        htmlFor={id}
        tip={`submit.blackbox.shinka.${field}` as TooltipKey}
      >
        <NumberInput
          id={id}
          // The capped value is what the run sends (cappedShinka in repo-run.ts).
          value={field === "max_parallel_proposals" ? Math.min(s[field], max) : s[field]}
          onChange={(value) => updateShinka({ [field]: value })}
          min={min}
          max={max}
          step={step}
        />
      </Field>
    );
  };

  const toggle = (field: "use_text_feedback" | "novelty" | "meta_notes") => {
    const id = `bb-shinka-${field}`;
    return (
      <div className="flex items-center justify-between gap-3">
        <Label htmlFor={id} className="cursor-pointer">
          <HelpTip text={tip(`submit.blackbox.shinka.${field}` as TooltipKey)}>
            {msg(`submit.blackbox.shinka.${field}` as MessageKey)}
          </HelpTip>
        </Label>
        <Switch
          id={id}
          checked={s[field]}
          onCheckedChange={(checked) => updateShinka({ [field]: checked })}
        />
      </div>
    );
  };

  return (
    <Disclosure
      id="bb-shinka-settings"
      label={label ?? msg("submit.blackbox.shinka.title")}
      tip={tip("submit.blackbox.shinka.title")}
      open={open}
      onOpenChange={onOpenChange}
    >
      <div className="space-y-5 pt-2 pb-1">
        <Group title={msg("submit.blackbox.shinka.group.search")}>
          <div className={FIELDS}>
            {numberField("num_islands")}
            {numberField("migration_interval")}
            {numberField("migration_rate")}
          </div>
          <Field
            label={msg("submit.blackbox.shinka.parent_selection")}
            tip="submit.blackbox.shinka.parent_selection"
          >
            <Segmented<BlackboxShinkaParentSelection>
              label={msg("submit.blackbox.shinka.parent_selection")}
              value={s.parent_selection}
              onChange={(value) => updateShinka({ parent_selection: value })}
              options={PARENT_SELECTIONS.map(({ value, icon }) => ({
                value,
                icon,
                label: msg(`submit.blackbox.shinka.parent_selection.${value}`),
                tip: tip(`submit.blackbox.shinka.parent_selection.${value}`),
              }))}
            />
          </Field>
          <div className={FIELDS}>
            {PARENT_SELECTION_FIELDS[s.parent_selection].map(numberField)}
          </div>
        </Group>

        <Group title={msg("submit.blackbox.shinka.group.changes")}>
          <div className={FIELDS}>{numberField("max_patch_resamples")}</div>
        </Group>

        <Group title={msg("submit.blackbox.shinka.group.archive")}>
          <div className={FIELDS}>
            {numberField("archive_size")}
            {numberField("elite_selection_ratio")}
            {numberField("num_archive_inspirations")}
            {numberField("num_top_k_inspirations")}
          </div>
        </Group>

        <Group title={msg("submit.blackbox.shinka.group.extras")} spacious>
          {toggle("use_text_feedback")}
          <div className="space-y-3">
            {toggle("novelty")}
            {s.novelty && (
              <div className={FIELDS}>
                {numberField("code_embed_sim_threshold")}
                {numberField("max_novelty_attempts")}
              </div>
            )}
          </div>
          <div className="space-y-3">
            {toggle("meta_notes")}
            {s.meta_notes && (
              <div className={FIELDS}>
                {numberField("meta_rec_interval")}
                {numberField("meta_max_recommendations")}
              </div>
            )}
          </div>
        </Group>

        <Group title={msg("submit.blackbox.shinka.group.parallelism")}>
          <div className={FIELDS}>
            {numberField("max_parallel_evaluations")}
            {numberField("max_parallel_proposals")}
          </div>
        </Group>
      </div>
    </Disclosure>
  );
}
