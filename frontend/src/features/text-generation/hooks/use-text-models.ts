"use client";

import * as React from "react";

import { PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import {
  readTextModels,
  TEXT_GENERATORS_CHANGED_EVENT,
  TEXT_RULES_CHANGED_EVENT,
  type TextModels,
} from "../lib/text-models";

export interface TextModelsState {
  state: "loading" | "failed" | "ready" | "off";
  models: TextModels | null;
  retry: () => void;
}

/** The models that can write a text. It reads again when the accounts, the model APIs or the general model change. */
export function useTextModels(): TextModelsState {
  const [read, setRead] = React.useState<TextModels | "loading" | "failed" | "off">("loading");
  const latest = React.useRef(0);
  const load = React.useCallback(async () => {
    const turn = ++latest.current;
    const next = await readTextModels();
    // A failed refresh keeps the menu that works.
    if (turn === latest.current) setRead((now) => (next === "failed" && typeof now === "object" ? now : next));
  }, []);
  React.useEffect(() => {
    const reload = () => void load();
    const events = [PROVIDERS_CHANGED_EVENT, TEXT_GENERATORS_CHANGED_EVENT, TEXT_RULES_CHANGED_EVENT];
    reload();
    for (const event of events) window.addEventListener(event, reload);
    return () => {
      latest.current++;
      for (const event of events) window.removeEventListener(event, reload);
    };
  }, [load]);
  const retry = React.useCallback(() => {
    setRead("loading");
    void load();
  }, [load]);
  return typeof read === "object"
    ? { state: "ready", models: read, retry }
    : { state: read, models: null, retry };
}
