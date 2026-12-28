"use client";

import { runCliId } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { effortLabel } from "@/shared/lib/model-efforts";
import { cn } from "@/shared/lib/utils";
import { Power } from "@/shared/ui/icons";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Bone } from "@/shared/ui/skeleton";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import { WaitProgress } from "@/shared/ui/wait-progress";
import type { BlackboxProposer } from "@/shared/types/api";

import type { RunClis } from "../../hooks/use-run-clis";
import { pickRunCli } from "../../lib/run-cli";
import { Field } from "../blackbox/shared";
import { RunCliModelSelect, RunCliSelect } from "./RunCliSelect";
import { RunCliSetup } from "./RunCliSetup";

const OFF = "off";
const EFFORT_DEFAULT = "default";

/** The run's agent on the user's own CLI: the CLI, its model, its effort and the user's setup. */
export function RunCliFields({
  clis,
  proposer,
  onChange,
}: {
  clis: RunClis;
  proposer: BlackboxProposer;
  onChange: (proposer: BlackboxProposer) => void;
}) {
  const patch = (next: Partial<BlackboxProposer>) => onChange({ ...proposer, ...next });
  const cli = proposer.subscription_cli;
  const row = cli ? clis.rows.find((each) => each.id === runCliId(cli)) : undefined;
  const effort = proposer.subscription_effort;
  // A saved effort that the CLI no longer lists stays, so the menu still shows it.
  const efforts =
    effort && !row?.efforts.includes(effort)
      ? [...(row?.efforts ?? []), effort]
      : (row?.efforts ?? []);

  return (
    <>
      <Field label={msg("subscription.proposer.label")} htmlFor="v2-run-cli">
        {clis.status === "loading" ? (
          <>
            <Bone className={cn("w-full rounded-xl", TOUCH_FIELD, "any-pointer-coarse:h-[44px]")} />
            <WaitProgress wait={clis.wait} label={msg("cli_models.loading")} />
          </>
        ) : (
          <RunCliSelect
            id="v2-run-cli"
            value={cli ?? OFF}
            clis={clis}
            before={[{ value: OFF, label: msg("subscription.proposer.off"), icon: Power }]}
            onPick={(value) => onChange(pickRunCli(proposer, value === OFF ? null : value))}
          />
        )}
      </Field>
      {cli && row && (
        <Field label={msg("subscription.proposer.model_label")} htmlFor="v2-run-cli-model">
          <RunCliModelSelect
            id="v2-run-cli-model"
            models={row.models}
            value={proposer.subscription_model}
            onPick={(model) => patch({ subscription_model: model ?? undefined })}
          />
        </Field>
      )}
      {cli && efforts.length > 0 && (
        <Field label={msg("agent.model_menu.effort_label")} htmlFor="v2-run-cli-effort">
          <Select
            value={effort ?? EFFORT_DEFAULT}
            onValueChange={(value) =>
              patch({ subscription_effort: value === EFFORT_DEFAULT ? undefined : value })
            }
          >
            <SelectTrigger id="v2-run-cli-effort" className={cn("w-full", TOUCH_FIELD)}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={EFFORT_DEFAULT}>
                {msg("subscription.proposer.model_default")}
              </SelectItem>
              {efforts
                .filter((level) => level !== EFFORT_DEFAULT)
                .map((level) => (
                  <SelectItem key={level} value={level}>
                    {effortLabel(level)}
                  </SelectItem>
                ))}
            </SelectContent>
          </Select>
        </Field>
      )}
      {cli && row && (
        <div className="sm:col-span-2">
          <RunCliSetup
            key={row.id}
            can={row.setup}
            setup={proposer.cli_setup ?? {}}
            onChange={(setup) => patch({ cli_setup: setup ?? undefined })}
          />
        </div>
      )}
    </>
  );
}
