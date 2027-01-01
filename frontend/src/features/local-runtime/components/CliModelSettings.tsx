"use client";

/* Settings → CLI providers: which models of one CLI the chat menu shows, their order, and typed model ids. */

import * as React from "react";
import { toast } from "react-toastify";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { useWait } from "@/shared/hooks/use-wait";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import {
  cliModelId,
  menuRowValue,
  moveCliModel,
  orderCliModels,
  typedModelProblem,
  type CliModelPrefs,
} from "@/shared/lib/cli-model-list";
import { loadCliModelPrefs, saveCliModelPrefs, useCliModelPrefs } from "@/shared/lib/cli-model-prefs";
import { noteCliModels } from "@/shared/lib/cli-providers";
import { PROVIDERS_CHANGED_EVENT } from "@/shared/lib/providers-changed";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { Disclosure } from "@/shared/ui/disclosure";
import { ArrowDown, ArrowUp, CheckCircle, Plus, Star, Trash } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Switch } from "@/shared/ui/primitives/switch";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { SearchInput } from "@/shared/ui/search-input";
import { TextBone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import type { HostCliProvider } from "../lib/add-provider";
import { useDefaultModel } from "../hooks/use-default-model";
import { useEngineReady } from "../hooks/use-engine-ready";
import { setDefaultModel } from "../lib/engine-default-model";
import { readEngineLists, withEngineModels } from "../lib/engine-models";
import { ANTIGRAVITY, type HostCliModel } from "../lib/local-models";
import { announceChange } from "./ProviderSetup";

// T3 Code's sizes: a filter for more than 8 models, and a list of more than 25 folds to 20.
const FILTER_ABOVE = 8;
const FOLD_ABOVE = 25;
const FOLD_TO = 20;

interface ModelRow {
  value: string;
  label: string;
}

async function listModels(cli: string): Promise<ModelRow[]> {
  // A request for Antigravity alone starts its sign-in, so its rows come from the list of every CLI.
  const search = cli === ANTIGRAVITY ? "" : `?${new URLSearchParams({ provider: cli })}`;
  const [res, engine] = await Promise.all([
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/host-cli/models${search}`, { method: "GET" }),
    readEngineLists(),
  ]);
  if (!res.ok) throw new Error(`host CLI models: ${res.status}`);
  const body = (await res.json()) as { models: HostCliModel[] };
  const models = withEngineModels(body.models, engine, () => null);
  noteCliModels(models);
  return models.filter((row) => row.value.startsWith(`${cli}/`));
}

/** The CLI's own models, then the typed ones, then the favorites that it lists no more. */
function modelRows(cli: string, listed: readonly ModelRow[], prefs: CliModelPrefs) {
  const typed = prefs.customModels ?? [];
  const own = listed.filter(
    (row) => menuRowValue(row.value, listed) === row.value && !typed.includes(cliModelId(row.value)),
  );
  const ids = new Set([...own.map((row) => cliModelId(row.value)), ...typed]);
  const named = (model: string) => ({ value: `${cli}/${model}`, label: model });
  const gone = prefs.favoriteModels.filter((model) => !ids.has(model));
  return { own, rows: orderCliModels([...own, ...typed.map(named), ...gone.map(named)], prefs) };
}

export function CliModelSettings({ provider }: { provider: HostCliProvider }) {
  const id = React.useId();
  const [open, setOpen] = React.useState(false);
  return (
    // Wider by the focus ring, which the closed state's clipping would cut; the rows still line up.
    <div className="-mx-1 [&>div>button]:mx-1">
      <Disclosure id={id} label={msg("cli_models.settings.title")} open={open} onOpenChange={setOpen}>
        <div className="flex flex-col gap-2 px-1 pb-1">{open && <Models cli={provider.id} />}</div>
      </Disclosure>
    </div>
  );
}

function Models({ cli }: { cli: string }) {
  const prefs = useCliModelPrefs(NO_CLIS).get(cli);
  const [listed, setListed] = React.useState<ModelRow[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [tries, setTries] = React.useState(0);
  React.useEffect(() => {
    // An engine that gets ready adds its models.
    const reload = () => setTries((n) => n + 1);
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    return () => window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
  }, []);
  React.useEffect(() => {
    let active = true;
    Promise.all([listModels(cli), loadCliModelPrefs(cli)]).then(
      ([rows]) => {
        if (!active) return;
        setListed(rows);
        setFailed(false);
      },
      () => active && setFailed(true),
    );
    return () => {
      active = false;
    };
  }, [cli, tries]);
  const wait = useWait({ key: "cli-model-settings", active: !listed && !failed, subject: cli, failed });

  const retry = failed && (
    <InlineErrorRow
      message={msg("cli_models.settings.load_failed")}
      action={
        <Button
          variant="ghost"
          size="xs"
          onClick={() => {
            setFailed(false);
            setTries((n) => n + 1);
          }}
        >
          {msg("local_providers.retry")}
        </Button>
      }
    />
  );
  if (retry && !listed) return retry;
  if (!listed || !prefs) {
    return (
      <LoadingArea wait={wait}>
        <SkeletonStatus>
          {["Model name", "Longer model name", "Model"].map((name) => (
            <div key={name} className="flex min-h-10 items-center text-sm">
              <TextBone>{name}</TextBone>
            </div>
          ))}
        </SkeletonStatus>
      </LoadingArea>
    );
  }
  return (
    <>
      {retry}
      <ModelList cli={cli} listed={listed} prefs={prefs} />
    </>
  );
}

// `Models` loads the choices itself, to know when that fails.
const NO_CLIS: readonly string[] = [];

function ModelList({
  cli,
  listed,
  prefs,
}: {
  cli: string;
  listed: readonly ModelRow[];
  prefs: CliModelPrefs;
}) {
  const [filter, setFilter] = React.useState("");
  const [all, setAll] = React.useState(false);
  const { own, rows } = modelRows(cli, listed, prefs);
  const { favoriteModels, hiddenModels, modelOrder, customModels } = prefs;
  const mayChange = usePairedMay("PUT /local/host-cli/providers/claude-code/settings");
  const engineOn = useEngineReady();
  const standard = useDefaultModel();
  const standardPolicy = useManagedPolicy("defaultModelSelection");

  const saveDefault = async (value: string | null) => {
    try {
      await setDefaultModel(value);
    } catch (error) {
      toast.error(userErrorMessage(error, msg("local_providers.wizard.save_failed")));
    }
  };

  const save = async (change: Partial<CliModelPrefs>) => {
    try {
      await saveCliModelPrefs(cli, change);
      // The chat menu lists a typed model only after it loads the models again.
      if (change.customModels) announceChange();
    } catch (error) {
      toast.error(userErrorMessage(error, msg("local_providers.wizard.save_failed")));
    }
  };
  const without = (models: readonly string[], model: string) => models.filter((each) => each !== model);

  const query = rows.length > FILTER_ABOVE ? filter.trim().toLocaleLowerCase() : "";
  const found = rows.filter(
    ({ value, label }) =>
      label.toLocaleLowerCase().includes(query) || cliModelId(value).toLocaleLowerCase().includes(query),
  );
  const folded = !all && !query && found.length > FOLD_ABOVE;
  const shown = folded
    ? found.filter(({ value }, index) => {
        const model = cliModelId(value);
        return index < FOLD_TO || favoriteModels.includes(model) || customModels?.includes(model);
      })
    : found;

  return (
    <>
      {rows.length > FILTER_ABOVE && (
        <SearchInput
          size="sm"
          type="text"
          value={filter}
          aria-label={msg("agent.model_menu.search")}
          placeholder={msg("agent.model_menu.search_placeholder")}
          onChange={(event) => setFilter(event.target.value)}
          onClear={() => setFilter("")}
        />
      )}
      {engineOn && standard !== undefined && standardPolicy && (
        <ManagedNote
          policy={standardPolicy}
          text={formatMsg("managed_policy.default_model", { organization: standardPolicy.organization })}
        />
      )}
      {shown.length > 0 && (
        <ul className="flex flex-col divide-y divide-border/50">
          {shown.map(({ value, label }) => {
            const model = cliModelId(value);
            const favorite = favoriteModels.includes(model);
            const typed = customModels?.includes(model) ?? false;
            const hidden = !typed && hiddenModels.includes(model);
            const up = moveCliModel(rows, favoriteModels, model, -1);
            const down = moveCliModel(rows, favoriteModels, model, 1);
            return (
              <li key={value} className="flex min-h-10 items-center gap-1 py-1">
                <RowAction
                  icon={Star}
                  label={msg(favorite ? "cli_models.settings.unfavorite" : "cli_models.settings.favorite", {
                    name: label,
                  })}
                  pressed={favorite}
                  disabled={!mayChange}
                  onClick={() =>
                    void save({
                      favoriteModels: favorite ? without(favoriteModels, model) : [...favoriteModels, model],
                    })
                  }
                />
                <span
                  className={cn("flex min-w-0 flex-1 flex-col text-sm", hidden && "text-muted-foreground")}
                >
                  <bdi className="truncate">{label}</bdi>
                  {value === standard && (
                    <span className="text-xs text-muted-foreground">{msg("cli_models.settings.is_default")}</span>
                  )}
                </span>
                {engineOn && standard !== undefined && (
                  <RowAction
                    icon={CheckCircle}
                    label={msg(
                      value === standard ? "cli_models.settings.clear_default" : "cli_models.settings.make_default",
                      { name: label },
                    )}
                    pressed={value === standard}
                    disabled={standardPolicy !== null}
                    onClick={() => void saveDefault(value === standard ? null : value)}
                  />
                )}
                {/* A filter hides the neighbors, so a move would look like nothing happened. */}
                {!query && (
                  <>
                    <RowAction
                      icon={ArrowUp}
                      label={msg("cli_models.settings.up", { name: label })}
                      disabled={!up || !mayChange}
                      onClick={() => up && void save({ modelOrder: up })}
                    />
                    <RowAction
                      icon={ArrowDown}
                      label={msg("cli_models.settings.down", { name: label })}
                      disabled={!down || !mayChange}
                      onClick={() => down && void save({ modelOrder: down })}
                    />
                  </>
                )}
                <span className="flex w-11 shrink-0 justify-end">
                  {typed ? (
                    <RowAction
                      icon={Trash}
                      label={msg("cli_models.settings.remove", { name: label })}
                      disabled={!mayChange}
                      onClick={() =>
                        void save({
                          customModels: without(customModels ?? [], model),
                          favoriteModels: without(favoriteModels, model),
                          modelOrder: without(modelOrder, model),
                        })
                      }
                    />
                  ) : (
                    <Switch
                      checked={!hidden}
                      disabled={!mayChange}
                      aria-label={msg("cli_models.settings.show", { name: label })}
                      onCheckedChange={(on) =>
                        void save({
                          hiddenModels: on ? without(hiddenModels, model) : [...hiddenModels, model],
                        })
                      }
                    />
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {query && shown.length === 0 && (
        <p role="status" className="py-2 text-sm text-muted-foreground">
          {msg("agent.model_menu.no_results")}
        </p>
      )}
      {folded && (
        <Button variant="ghost" size="sm" className="self-start" onClick={() => setAll(true)}>
          {msg("cli_models.settings.show_all", { count: rows.length })}
        </Button>
      )}
      {customModels && mayChange && (
        <AddModel
          problemOf={(model) =>
            typedModelProblem(
              model,
              own.map((row) => cliModelId(row.value)),
              customModels,
            )
          }
          onAdd={(model) => void save({ customModels: [...customModels, model] })}
        />
      )}
    </>
  );
}

function RowAction({
  icon: Icon,
  label,
  pressed,
  disabled,
  onClick,
}: {
  icon: typeof Star;
  label: string;
  pressed?: boolean;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <TooltipButton tooltip={label} side="top">
      <Button
        variant="ghost"
        size="icon-sm"
        className={pressed ? "text-primary" : "text-muted-foreground hover:text-foreground"}
        aria-label={label}
        aria-pressed={pressed}
        disabled={disabled}
        onClick={onClick}
      >
        <Icon className="size-4" aria-hidden />
      </Button>
    </TooltipButton>
  );
}

function AddModel({
  problemOf,
  onAdd,
}: {
  problemOf: (model: string) => ReturnType<typeof typedModelProblem>;
  onAdd: (model: string) => void;
}) {
  const id = React.useId();
  const [draft, setDraft] = React.useState("");
  const [problem, setProblem] = React.useState<ReturnType<typeof typedModelProblem>>(null);
  return (
    <form
      className="flex flex-col gap-1"
      onSubmit={(event) => {
        event.preventDefault();
        const model = draft.trim();
        const found = problemOf(model);
        setProblem(found);
        if (found) return;
        onAdd(model);
        setDraft("");
      }}
    >
      <div className="flex items-center gap-1">
        <Input
          dir="ltr"
          value={draft}
          aria-label={msg("cli_models.settings.model_id")}
          placeholder={msg("cli_models.settings.model_id")}
          aria-invalid={problem !== null || undefined}
          aria-describedby={problem ? `${id}-error` : undefined}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          className={cn(TOUCH_FIELD_SM, "flex-1")}
          onChange={(event) => {
            setDraft(event.target.value);
            setProblem(null);
          }}
        />
        <Button type="submit" variant="outline" size="sm">
          <Plus className="size-4" aria-hidden />
          {msg("cli_models.settings.add")}
        </Button>
      </div>
      {problem && (
        <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
          {msg(`cli_models.settings.error.${problem}`)}
        </p>
      )}
    </form>
  );
}
