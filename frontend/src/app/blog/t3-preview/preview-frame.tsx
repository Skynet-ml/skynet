"use client";

import { useState, useSyncExternalStore, type ReactNode } from "react";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { provideScreenTexts, type ScreenTexts } from "@/shared/lib/screen-texts";
import { Segmented } from "@/shared/ui/segmented";
import bar from "./preview-bar.json";
import { switchTo } from "./preview-switch";

export type PreviewState = keyof typeof bar.en.states;

interface PreviewFrameProps {
  texts: ScreenTexts;
  /** The states this screen has. */
  states?: PreviewState[];
  /** Other places or cases of the same screen, as buttons in the bar. */
  cases?: Array<{ value: string; label: { en: string; he: string } }>;
  /** Draws the screen. A new state or case mounts it again. */
  children: (view: { state: PreviewState; current: string; he: boolean }) => ReactNode;
}

const LINK = "cursor-pointer underline-offset-4 aria-pressed:underline";

/** The bar above a sample screen: its states, the language and the theme. */
export function PreviewFrame(props: PreviewFrameProps) {
  // Sample ages use the clock of the browser, so the page renders only there.
  const inBrowser = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
  return inBrowser && <Frame {...props} />;
}

function Frame({ texts, states = ["ready"], cases = [], children }: PreviewFrameProps) {
  provideScreenTexts(texts);
  const he = getActiveLocale() === "he";
  const words = bar[he ? "he" : "en"];
  const [state, setState] = useState<PreviewState>(states[0] ?? "ready");
  const [current, setCurrent] = useState(cases[0]?.value ?? "");
  return (
    <div className="flex h-dvh flex-col bg-background">
      <style>{"nextjs-portal { display: none }"}</style>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-border/40 px-4 py-2 text-sm">
        {cases.map(({ value, label }) => (
          <button
            key={value}
            type="button"
            data-case={value}
            aria-pressed={value === current}
            className={LINK}
            onClick={() => setCurrent(value)}
          >
            {label[he ? "he" : "en"]}
          </button>
        ))}
        {cases.length > 0 && states.length > 1 && <span className="h-4 w-px bg-border" />}
        {states.length > 1 &&
          states.map((name) => (
            <button
              key={name}
              type="button"
              data-state-button={name}
              aria-pressed={state === name}
              className={LINK}
              onClick={() => setState(name)}
            >
              {words.states[name]}
            </button>
          ))}
        <span className="flex-1" />
        <div className="w-44">
          <Segmented
            label="Language"
            value={he ? "he" : "en"}
            onChange={(next) => switchTo("app_locale", next)}
            options={[
              { value: "he", label: words.hebrew },
              { value: "en", label: "English" },
            ]}
          />
        </div>
        {(["light", "dark"] as const).map((theme) => (
          <button
            key={theme}
            type="button"
            className="cursor-pointer underline underline-offset-4"
            onClick={() => switchTo("app_color_theme", theme)}
          >
            {words[theme]}
          </button>
        ))}
      </div>
      <main key={`${state} ${current}`} className="min-h-0 flex-1 overflow-auto">
        {children({ state, current, he })}
      </main>
    </div>
  );
}
