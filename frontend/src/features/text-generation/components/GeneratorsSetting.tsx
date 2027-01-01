"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { TextGeneratorInfo } from "@/features/local-engine/types";
import { serviceOf, textGeneratorName } from "@/features/local-runtime";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Key, PencilSimple, Play, Plus, Trash, type Icon } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { PairedFields } from "@/shared/ui/paired-may";
import { TEXT_GENERATORS_CHANGED_EVENT } from "../lib/text-models";
import { GeneratorDialog } from "./GeneratorDialog";
import { LoadFailed } from "./LoadFailed";

type Generators = readonly TextGeneratorInfo[];
const read = () => engineCall<Generators>("textGeneration", "generators");

function statusOf({ enabled, failed, models }: TextGeneratorInfo): string {
  if (!enabled) return msg("text_generators.off");
  if (failed) return msg("text_generators.no_answer");
  return models.length === 1 ? msg("text_generators.one_model") : formatMsg("text_generators.models", { n: models.length });
}

function RowButton({
  icon: RowIcon,
  label,
  busy = false,
  disabled,
  onClick,
}: {
  icon: Icon;
  label: string;
  busy?: boolean;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-foreground"
        aria-label={label}
        aria-busy={busy || undefined}
        disabled={disabled}
        onClick={onClick}
      >
        {busy ? <Spinner name="text-generator-test" idle={<RowIcon aria-hidden />} /> : <RowIcon aria-hidden />}
      </Button>
    </TooltipButton>
  );
}

/** The user's own model APIs, which only write short texts. Nothing while the engine is off. */
export function GeneratorsSetting() {
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [list, setList] = React.useState<Generators | null>(null);
  const [form, setForm] = React.useState<TextGeneratorInfo | "new" | null>(null);
  const [removing, setRemoving] = React.useState<TextGeneratorInfo | null>(null);
  /** The generator that waits for an answer, and for what. */
  const [busy, setBusy] = React.useState<{ id: string; work: "test" | "change" } | null>(null);
  React.useEffect(() => setList(data), [data]);
  if (!shown) return null;
  if (failed && !list) return <LoadFailed busy={refreshing} onRetry={() => void reload()} />;

  const keep = (next: Generators) => {
    setList(next);
    window.dispatchEvent(new Event(TEXT_GENERATORS_CHANGED_EVENT));
  };
  const toggle = async (generator: TextGeneratorInfo, enabled: boolean) => {
    setBusy({ id: generator.id, work: "change" });
    try {
      keep(await engineCall<Generators>("textGeneration", "setGeneratorEnabled", generator.id, enabled));
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
    }
    setBusy(null);
  };
  const test = async (generator: TextGeneratorInfo) => {
    setBusy({ id: generator.id, work: "test" });
    try {
      const model = await engineCall<string>("textGeneration", "testGenerator", generator.id);
      toast.success(formatMsg("text_generators.test_passed", { model }));
    } catch {
      toast.error(formatMsg("text_generators.test_failed", { name: textGeneratorName(generator) }));
    }
    setBusy(null);
  };
  const remove = async (generator: TextGeneratorInfo) => {
    setBusy({ id: generator.id, work: "change" });
    try {
      keep(await engineCall<Generators>("textGeneration", "removeGenerator", generator.id));
      setRemoving(null);
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
    }
    setBusy(null);
  };

  const label = msg("text_generators.title");
  const named = (action: string, generator: TextGeneratorInfo) => `${action}: ${textGeneratorName(generator)}`;
  return (
    <>
      <SettingsRow inline icon={Key} label={label} description={msg("text_generators.description")}>
        {list ? (
          <PairedFields call="POST /local/engine/v1/textGeneration/saveGenerator">
            <RowButton icon={Plus} label={msg("text_generators.add")} disabled={busy !== null} onClick={() => setForm("new")} />
          </PairedFields>
        ) : (
          <Bone className="size-7" />
        )}
      </SettingsRow>
      {list && (
        <ul className="flex flex-col pb-3 ps-7" aria-label={label}>
          {list.length === 0 && (
            <li className="py-1.5 text-xs text-muted-foreground">{msg("text_generators.empty")}</li>
          )}
          {list.map((generator) => (
            <li key={generator.id} className="flex min-h-11 flex-wrap items-center gap-x-3 text-sm">
              <ProviderLogo slug={serviceOf(generator)} size={16} />
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="truncate" dir="auto">
                  {textGeneratorName(generator)}
                </span>
                <span
                  className={
                    generator.enabled && generator.failed
                      ? "text-xs text-destructive"
                      : "text-xs text-muted-foreground"
                  }
                >
                  {statusOf(generator)}
                </span>
              </span>
              <span className="flex shrink-0 items-center gap-1">
                <PairedFields call="POST /local/engine/v1/textGeneration/testGenerator">
                  {generator.enabled && (
                    <RowButton
                      icon={Play}
                      label={named(msg("text_generators.test"), generator)}
                      busy={busy?.id === generator.id && busy.work === "test"}
                      disabled={busy !== null}
                      onClick={() => void test(generator)}
                    />
                  )}
                </PairedFields>
                <PairedFields call="POST /local/engine/v1/textGeneration/saveGenerator">
                  <RowButton
                    icon={PencilSimple}
                    label={named(msg("project_actions.edit"), generator)}
                    disabled={busy !== null}
                    onClick={() => setForm(generator)}
                  />
                  <RowButton
                    icon={Trash}
                    label={named(msg("settings.keys.remove"), generator)}
                    disabled={busy !== null}
                    onClick={() => setRemoving(generator)}
                  />
                  <Switch
                    className="ms-1"
                    checked={generator.enabled}
                    disabled={busy !== null}
                    aria-label={textGeneratorName(generator)}
                    onCheckedChange={(on) => void toggle(generator, on)}
                  />
                </PairedFields>
              </span>
            </li>
          ))}
        </ul>
      )}
      {form && (
        <GeneratorDialog generator={form === "new" ? null : form} onClose={() => setForm(null)} onSaved={keep} />
      )}
      {removing && (
        <ConfirmDialog
          open
          variant="danger"
          title={formatMsg("text_generators.remove_title", { name: textGeneratorName(removing) })}
          description={msg("text_generators.remove_text")}
          confirmLabel={msg("settings.keys.remove")}
          cancelLabel={msg("settings.keys.cancel")}
          pending={busy !== null}
          pendingName="text-generator-remove"
          onConfirm={() => void remove(removing)}
          onOpenChange={(open) => !open && busy === null && setRemoving(null)}
        />
      )}
    </>
  );
}
