"use client";

import * as React from "react";

import type { LinkedScheduleChoices, ModelChoice } from "@/features/local-engine/types";
import {
  cliAccountName,
  engineAccountId,
  engineModelMenu,
  providerOfEngineAccount,
  readEngineLists,
  useCliAccounts,
  type EngineMenu,
} from "@/features/local-runtime";
import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { ComposerModelMenu } from "@/shared/ui/agent";
import { Switch } from "@/shared/ui/primitives/switch";
import { Bone } from "@/shared/ui/skeleton";

import { ScheduleComputerContext, useScheduleCalls } from "../../lib/schedule-computer";
import { Choice } from "./Choice";

type Lists = NonNullable<Awaited<ReturnType<typeof readEngineLists>>>;

/** The user's default model, or else the first signed-in CLI's own default. */
function defaultModel(lists: Lists, preferred: ModelChoice | null): ModelChoice | null {
  const signedOut = new Set(lists.accounts.filter((a) => a.signIn === "signed_out").map((a) => a.account));
  const usable = lists.clis.filter((cli) => cli.installed && !signedOut.has(cli.account) && cli.models.length);
  if (preferred && usable.some((cli) => cli.account === preferred.account)) return preferred;
  const cli = usable[0];
  const model = cli && (cli.models.find((each) => each.isDefault) ?? cli.models[0]);
  return model ? { account: cli.account, model: model.id } : null;
}

/** The engine's models for a task. `onDefault` gets the model for a task that has none. */
export function useTaskModels(onDefault: (model: ModelChoice) => void) {
  const { call, failure } = useScheduleCalls();
  const linked = React.useContext(ScheduleComputerContext) !== null;
  const [lists, setLists] = React.useState<Lists | "loading" | "failed">("loading");
  const [choices, setChoices] = React.useState<LinkedScheduleChoices | null>(null);
  const [problem, setProblem] = React.useState<string | null>(null);
  const found = React.useRef(onDefault);
  React.useEffect(() => {
    found.current = onDefault;
  });
  const load = React.useCallback(async () => {
    setLists("loading");
    setProblem(null);
    if (linked) {
      const next = await call<LinkedScheduleChoices>("choices").catch((error: unknown) => {
        setProblem(failure(error));
        return null;
      });
      setChoices(next);
      setLists(next ?? "failed");
      const model = next && defaultModel(next, null);
      if (model) found.current(model);
      return;
    }
    const [next, preferred] = await Promise.all([
      readEngineLists().catch(() => null),
      engineCall<{ defaultModel: ModelChoice | null }>("models", "preferences").then(
        (read) => read.defaultModel,
        () => null,
      ),
    ]);
    setLists(next ?? "failed");
    const model = next && defaultModel(next, preferred);
    if (model) found.current(model);
  }, [call, failure, linked]);
  React.useEffect(() => void load(), [load]);
  const names = React.useMemo(
    () =>
      choices
        ? new Map(choices.accounts.flatMap(({ account, email }) => (email ? [[account, email] as const] : [])))
        : undefined,
    [choices],
  );
  return {
    menu: { lists, retry: () => void load(), names },
    /** What a linked computer has; null on this computer and until it answers. */
    choices,
    /** Why a linked computer did not answer. */
    problem,
  };
}

/** The model, its options, and the account when a CLI has more than one. */
export function TaskModelMenu({
  lists,
  retry,
  names,
  model,
  onChange,
}: {
  lists: Lists | "loading" | "failed";
  retry: () => void;
  /** The names of accounts on another computer. Without it, the accounts are those of this computer. */
  names?: ReadonlyMap<string, string>;
  model: ModelChoice | null;
  onChange: (model: ModelChoice) => void;
}) {
  const { data: accounts } = useCliAccounts();
  // The menu changes the model and the effort in one click, so each change starts from the last one.
  const wanted = React.useRef(model);
  React.useEffect(() => {
    wanted.current = model;
  }, [model]);
  if (lists === "loading") return <Bone className="h-6 w-40" />;
  const ready = lists === "failed" ? null : lists;
  const choices = ready?.clis.map((cli) => ({ account: cli.account, models: cli.models.map((m) => m.id) })) ?? [];
  const menuOf = (current: ModelChoice | null) => ready && current && engineModelMenu(ready, choices, current);
  const menu = menuOf(model);
  const cli = model && ready?.clis.find((each) => each.account === model.account);
  const effort = menu?.effort;
  const extras =
    cli?.models
      .find((each) => each.id === model?.model)
      // The menu above has the effort, and a task keeps its own interaction mode.
      ?.options.filter((option) => option.role === undefined && !["effort", "reasoningEffort"].includes(option.id)) ?? [];
  const change = (pick: (from: EngineMenu) => ModelChoice | null) => {
    const last = wanted.current;
    const from = menuOf(last);
    let next = from && pick(from);
    // The menu knows only the effort, so the other options of the same model come from the last choice.
    if (next && last?.options && next.account === last.account && next.model === last.model) {
      const kept = Object.entries(last.options).filter(([id]) => extras.some((option) => option.id === id));
      if (kept.length) next = { ...next, options: { ...Object.fromEntries(kept), ...next.options } };
    }
    if (!next || JSON.stringify(next) === JSON.stringify(wanted.current)) return;
    wanted.current = next;
    onChange(next);
  };
  const setOption = (id: string, value: string | boolean) =>
    model && onChange({ ...model, options: { ...model.options, [id]: value } });
  const signedOut = new Set(ready?.accounts.filter((a) => a.signIn === "signed_out").map((a) => a.account));
  const siblings =
    ready?.clis.filter(
      (each) =>
        model &&
        each.installed &&
        (each.account === model.account || !signedOut.has(each.account)) &&
        providerOfEngineAccount(each.account) === providerOfEngineAccount(model.account),
    ) ?? [];
  const provider = model && providerOfEngineAccount(model.account);
  const rows = (provider && accounts?.accounts[provider]) || [];
  const accountName = (account: string) => {
    const known = names?.get(account);
    if (known) return known;
    const row = !names && rows.find(({ id }) => engineAccountId(provider ?? "", id) === account);
    if (row) return cliAccountName(row, rows);
    // The emails come from another read. Until then the engine's list gives the number.
    const all = ready?.clis.filter((each) => providerOfEngineAccount(each.account) === provider) ?? [];
    return cliAccountName({ id: account, name: "" }, all.map((each) => ({ id: each.account })));
  };
  return (
    <div className="flex flex-col gap-2">
      <ComposerModelMenu
        models={menu?.models ?? []}
        allModels={menu?.models ?? []}
        side="local"
        cliModels={{ state: menu ? "ready" : "failed", onRetry: retry }}
        value={menu?.value ?? null}
        onChange={(value) => change((from) => (value ? from.choose(value, from.effort) : null))}
        effort={effort ?? null}
        onEffortChange={(level) => change((from) => from.choose(from.value, level))}
      />
      {model && siblings.length > 1 && (
        <Choice
          label={msg("engine_schedule.account")}
          value={model.account}
          options={siblings.map(({ account }) => ({ value: account, text: <bdi>{accountName(account)}</bdi> }))}
          // The options are those of one account's model, so another account starts with none, as in T3.
          onChange={(account) => {
            const models = siblings.find((each) => each.account === account)?.models ?? [];
            const same = models.find((each) => each.id === model.model);
            const next = same ?? models.find((each) => each.isDefault) ?? models[0];
            onChange({ account, model: next?.id ?? model.model });
          }}
        />
      )}
      {extras.map((option) => {
        const value = model?.options?.[option.id] ?? option.current;
        return option.type === "boolean" ? (
          <label key={option.id} className="flex items-center justify-between gap-3 text-sm">
            <bdi>{option.label}</bdi>
            <Switch checked={value === true} onCheckedChange={(on) => setOption(option.id, on)} />
          </label>
        ) : (
          <div key={option.id} className="grid grid-cols-2 items-center gap-3 text-sm">
            <bdi>{option.label}</bdi>
            <Choice
              label={option.label}
              value={typeof value === "string" ? value : (option.choices.find((c) => c.isDefault)?.id ?? "")}
              options={option.choices.map((each) => ({ value: each.id, text: <bdi>{each.label}</bdi> }))}
              onChange={(id) => setOption(option.id, id)}
            />
          </div>
        );
      })}
    </div>
  );
}
