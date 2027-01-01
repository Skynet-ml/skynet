"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { PROVIDERS_CHANGED_EVENT, type EngineModelChoice } from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import {
  readTextModels,
  TEXT_GENERATORS_CHANGED_EVENT,
  TEXT_RULES_CHANGED_EVENT,
  textMenu,
  type TextMenu,
  type TextModels,
} from "../lib/text-models";
import type { TextGenerationRowProps } from "../types";

const ignoreRetry = () => {};

/** The engine's model for titles and commit texts, as the props of its row. Null while the engine is off. */
export function useTextGeneration(): TextGenerationRowProps | null {
  const [loaded, setLoaded] = React.useState<TextModels | null>(null);
  const [state, setState] = React.useState<"loading" | "failed" | "ready" | "off">("loading");
  const [choice, setChoice] = React.useState<EngineModelChoice | null>(null);
  // The menu changes the model and the effort in one click, so each change starts from the last one.
  const wanted = React.useRef<EngineModelChoice | null>(null);
  const saved = React.useRef<EngineModelChoice | null>(null);
  const saves = React.useRef<Promise<void>>(Promise.resolve());
  const alive = React.useRef(true);

  const load = React.useCallback(async () => {
    setState("loading");
    const read = await readTextModels();
    if (!alive.current) return;
    if (typeof read === "string") return setState(read);
    wanted.current = saved.current = read.common;
    setChoice(read.common);
    setLoaded(read);
    setState("ready");
  }, []);
  React.useEffect(() => {
    alive.current = true;
    const reload = () => void load();
    reload();
    // It also comes when the engine finishes its start.
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    window.addEventListener(TEXT_GENERATORS_CHANGED_EVENT, reload);
    return () => {
      alive.current = false;
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
      window.removeEventListener(TEXT_GENERATORS_CHANGED_EVENT, reload);
    };
  }, [load]);

  const change = React.useCallback(
    (pick: (menu: TextMenu) => EngineModelChoice | null) => {
      if (!loaded || !wanted.current) return;
      const next = pick(textMenu(loaded, wanted.current));
      if (!next || JSON.stringify(next) === JSON.stringify(wanted.current)) return;
      wanted.current = next;
      setChoice(next);
      saves.current = saves.current.then(async () => {
        try {
          await engineCall("textGeneration", "set", next);
          saved.current = next;
          window.dispatchEvent(new Event(TEXT_RULES_CHANGED_EVENT));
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
    (effort: string | null) => change((menu) => (menu.value ? menu.choose(menu.value, effort) : null)),
    [change],
  );
  const menu = loaded && choice ? textMenu(loaded, choice) : null;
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
