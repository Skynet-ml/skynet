"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import {
  engineModelMenu,
  engineReady,
  PROVIDERS_CHANGED_EVENT,
  readEngineLists,
  type EngineModelChoice,
} from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import type { TextGenerationRowProps } from "../types";

interface Loaded {
  lists: NonNullable<Awaited<ReturnType<typeof readEngineLists>>>;
  choices: ReadonlyArray<{ account: string; models: readonly string[] }>;
}

const ignoreRetry = () => {};

/** The engine's model for titles and commit texts, as the props of its row. Null while the engine is off. */
export function useTextGeneration(): TextGenerationRowProps | null {
  const [loaded, setLoaded] = React.useState<Loaded | null>(null);
  const [state, setState] = React.useState<"loading" | "failed" | "ready" | "off">("loading");
  const [choice, setChoice] = React.useState<EngineModelChoice | null>(null);
  // The menu changes the model and the effort in one click, so each change starts from the last one.
  const wanted = React.useRef<EngineModelChoice | null>(null);
  const saved = React.useRef<EngineModelChoice | null>(null);
  const saves = React.useRef<Promise<void>>(Promise.resolve());
  const alive = React.useRef(true);

  const load = React.useCallback(async () => {
    setState("loading");
    const ready = await engineReady();
    const lists = ready ? await readEngineLists() : null;
    if (!alive.current) return;
    if (!lists) return setState(ready ? "failed" : "off");
    try {
      const { model, choices } = await engineCall<{ model: EngineModelChoice; choices: Loaded["choices"] }>(
        "textGeneration",
        "get",
      );
      if (!alive.current) return;
      wanted.current = saved.current = model;
      setChoice(model);
      setLoaded({ lists, choices });
      setState("ready");
    } catch {
      if (alive.current) setState("failed");
    }
  }, []);
  React.useEffect(() => {
    alive.current = true;
    const reload = () => void load();
    reload();
    // It also comes when the engine finishes its start.
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    return () => {
      alive.current = false;
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
    };
  }, [load]);

  const change = React.useCallback(
    (pick: (menu: ReturnType<typeof engineModelMenu>) => EngineModelChoice | null) => {
      if (!loaded || !wanted.current) return;
      const next = pick(engineModelMenu(loaded.lists, loaded.choices, wanted.current));
      if (!next || JSON.stringify(next) === JSON.stringify(wanted.current)) return;
      wanted.current = next;
      setChoice(next);
      saves.current = saves.current.then(async () => {
        try {
          await engineCall("textGeneration", "set", next);
          saved.current = next;
        } catch {
          // A newer pick has its own save.
          if (wanted.current !== next) return;
          wanted.current = saved.current;
          if (!alive.current) return;
          setChoice(saved.current);
          toast.error(msg("settings.upkeep.save_failed"));
        }
      });
    },
    [loaded],
  );
  const onChange = React.useCallback(
    (value: string | null) => change((menu) => (value ? menu.choose(value, menu.effort) : null)),
    [change],
  );
  const onEffortChange = React.useCallback(
    (effort: string | null) => change((menu) => menu.choose(menu.value, effort)),
    [change],
  );
  const menu = loaded && choice ? engineModelMenu(loaded.lists, loaded.choices, choice) : null;
  if (state === "off") return null;
  return {
    menu: {
      models: menu?.models ?? [],
      allModels: menu?.models ?? [],
      side: "local",
      cliModels: { state, onRetry: state === "failed" ? () => void load() : ignoreRetry },
    },
    value: menu?.value ?? null,
    onChange,
    effort: menu?.effort ?? null,
    onEffortChange,
  };
}
