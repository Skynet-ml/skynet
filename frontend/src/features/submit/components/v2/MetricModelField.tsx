"use client";

import * as React from "react";

import { useModelCatalog } from "../../hooks/use-submit-wizard-data";
import { useRunClis } from "../../hooks/use-run-clis";
import { useWizardV2Shell } from "../../hooks/use-unified-wizard";
import { emptyModelConfig } from "../../constants";
import { metricModelIsOpen, metricOnCli } from "../../lib/run-cli";
import { scorerCallsModel } from "../../lib/scorer-dependencies";
import { ModelConfigModal } from "../ModelConfigModal";
import { Field } from "../blackbox/shared";
import { RunCliModelSelect, RunCliSelect } from "./RunCliSelect";
import { runCliId } from "@/shared/lib/cli-providers";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";
import { Code, Cpu, Plug } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import { ModelChip } from "@/shared/ui/model-chip";
import { Bone } from "@/shared/ui/skeleton";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import { WaitProgress } from "@/shared/ui/wait-progress";

const DEFAULT = "same";
const BYOK = "byok";

/**
 * The model that answers the metric's calls, for a run on the user's own CLI.
 * It shows nothing when the metric calls no model, and for every other run.
 */
export function MetricModelField() {
  const { state, patchWorkspace, runSource, metricCommand } = useWizardV2Shell();
  const { metricCode, metricModel, metricCli } = state.workspace;
  const shown =
    isLocalMode() &&
    runSource !== "hosted" &&
    !!state.optimizer.proposer.subscription_cli &&
    !metricCommand &&
    scorerCallsModel(metricCode);
  const clis = useRunClis(shown);
  const catalog = useModelCatalog(runSource);
  const [editing, setEditing] = React.useState(false);
  if (!shown) return null;

  const label = msg("submit.v2.run_cli.metric.label");
  if (clis.status === "loading") {
    return (
      <div className="space-y-2 px-4 pb-5 sm:px-6">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label={label} htmlFor="v2-metric-cli">
            <Bone className={cn("w-full rounded-xl", TOUCH_FIELD, "any-pointer-coarse:h-[44px]")} />
            <WaitProgress wait={clis.wait} label={msg("cli_models.loading")} />
          </Field>
        </div>
      </div>
    );
  }
  // Only a metric that names no model leaves the choice to the run.
  const open = metricModelIsOpen(metricCode);
  const apiModel = open && !metricCli ? metricModel : null;
  const row = metricCli && clis.rows.find((each) => each.id === runCliId(metricCli.cli));
  const usesCli = metricOnCli(state.workspace, state.optimizer);
  // The first option without the user's pick, also while another option is picked.
  const cliByDefault = metricOnCli(
    { metricCode, metricCli: null, metricModel: open ? null : metricModel },
    state.optimizer,
  );

  return (
    <div className="space-y-2 px-4 pb-5 sm:px-6">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label={label} htmlFor="v2-metric-cli">
          <RunCliSelect
            id="v2-metric-cli"
            value={metricCli?.cli ?? (apiModel ? BYOK : DEFAULT)}
            clis={clis}
            before={[
              cliByDefault
                ? { value: DEFAULT, label: msg("submit.v2.run_cli.metric.same"), icon: Cpu }
                : {
                    value: DEFAULT,
                    label: msg("submit.v2.run_cli.metric.from_code"),
                    icon: Code,
                  },
            ]}
            after={
              open ? [{ value: BYOK, label: msg("agent.model_menu.group_byok"), icon: Plug }] : []
            }
            onPick={(value) => {
              if (value === BYOK) setEditing(true);
              // A metric that names its model keeps the stored settings of that model.
              else if (value === DEFAULT)
                patchWorkspace({ metricCli: null, ...(open && { metricModel: null }) });
              else patchWorkspace({ metricCli: { cli: value, model: null } });
            }}
          />
        </Field>
        {metricCli && row && (
          <Field label={msg("subscription.proposer.model_label")} htmlFor="v2-metric-cli-model">
            <RunCliModelSelect
              id="v2-metric-cli-model"
              models={row.models}
              value={metricCli.model}
              onPick={(model) => patchWorkspace({ metricCli: { cli: metricCli.cli, model } })}
            />
          </Field>
        )}
        {apiModel && (
          <div className="self-end">
            <ModelChip
              config={apiModel}
              roleLabel={label}
              catalogModels={catalog?.models}
              onClick={() => setEditing(true)}
              onRemove={() => patchWorkspace({ metricModel: null })}
            />
          </div>
        )}
      </div>
      {usesCli && (
        <p className="text-xs text-muted-foreground">{msg("submit.v2.run_cli.metric.limits")}</p>
      )}
      {editing && (
        <ModelConfigModal
          open
          onOpenChange={setEditing}
          config={apiModel ?? emptyModelConfig()}
          onSave={(config) => {
            if (config.name.trim()) patchWorkspace({ metricModel: config, metricCli: null });
            setEditing(false);
          }}
          roleLabel={label}
          catalogModels={catalog?.models}
        />
      )}
    </div>
  );
}
