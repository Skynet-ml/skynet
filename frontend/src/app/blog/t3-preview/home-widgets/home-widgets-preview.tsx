"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "react-toastify";

import {
  HomeWidgetsSettings,
  type HomeWidget,
  type WidgetElement,
  type WidgetInWork,
  type WidgetsLoad,
} from "@/features/home-widgets";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import samples from "./home-widgets-sample.json";

const MINUTE = 60_000;
const AGES = [4 * MINUTE, 190 * MINUTE, 26 * MINUTE];

export function HomeWidgetsPreview({ texts, now }: { texts: ScreenTexts; now: number }) {
  return (
    <PreviewFrame
      texts={texts}
      states={["ready", "loading", "failed", "empty", "long"]}
      cases={[
        { value: "list", label: { en: samples.en.list_case, he: samples.he.list_case } },
        { value: "making", label: { en: samples.en.making_case, he: samples.he.making_case } },
        { value: "refused", label: { en: samples.en.refused_case, he: samples.he.refused_case } },
      ]}
    >
      {({ state, current, he }) => <View state={state} current={current} he={he} now={now} />}
    </PreviewFrame>
  );
}

function View({
  state,
  current,
  he,
  now,
}: {
  state: PreviewState;
  current: string;
  he: boolean;
  now: number;
}) {
  const words = samples[he ? "he" : "en"];
  const [load, setLoad] = useState<WidgetsLoad>(
    state === "loading" || state === "failed" ? state : "ready",
  );
  const [widgets, setWidgets] = useState<HomeWidget[]>(() =>
    state === "empty"
      ? []
      : words.widgets.map((sample, at) => ({
          id: String(at),
          title: state === "long" && at === 0 ? words.long : sample.title,
          // JSON has no literal types.
          elements: sample.elements as WidgetElement[],
          chat: sample.chat ? { id: String(at), title: sample.chat } : null,
          refreshedAt: new Date(now - (AGES[at] ?? 0)).toISOString(),
          busy: null,
          failure: sample.failure || null,
        })),
  );
  const [inWork, setInWork] = useState<WidgetInWork[]>(() =>
    current === "list"
      ? []
      : [
          {
            id: "work",
            request: state === "long" ? words.long : words.request,
            chatId: "work",
            failure: current === "refused" ? words.refused : null,
          },
        ],
  );
  const timers = useRef<Array<ReturnType<typeof setTimeout>>>([]);
  useEffect(() => {
    const all = timers.current;
    return () => all.forEach(clearTimeout);
  }, []);
  const later = (run: () => void, ms: number) => timers.current.push(setTimeout(run, ms));
  const patch = (id: string, next: Partial<HomeWidget>) =>
    setWidgets((all) => all.map((widget) => (widget.id === id ? { ...widget, ...next } : widget)));
  const work = (id: string, busy: HomeWidget["busy"], ms: number) => {
    patch(id, { busy });
    later(
      () => patch(id, { busy: null, failure: null, refreshedAt: new Date().toISOString() }),
      ms,
    );
  };
  return (
    <div className="mx-auto w-full max-w-3xl p-5">
      <HomeWidgetsSettings
        load={load}
        widgets={widgets}
        inWork={inWork}
        actions={{
          ask: (request, widgetId) => {
            if (widgetId) return work(widgetId, "changing", 4000);
            const id = crypto.randomUUID();
            setInWork((all) => [{ id, request, chatId: id, failure: null }, ...all]);
            later(() => {
              setInWork((all) => all.filter((item) => item.id !== id));
              setWidgets((all) => [
                {
                  id,
                  title: request.slice(0, 60),
                  elements: [{ type: "text", text: request }],
                  chat: { id, title: request },
                  refreshedAt: new Date().toISOString(),
                  busy: null,
                  failure: null,
                },
                ...all,
              ]);
            }, 5000);
          },
          refresh: (id) => work(id, "refreshing", 2000),
          remove: (id) => setWidgets((all) => all.filter((widget) => widget.id !== id)),
          dismiss: (id) => setInWork((all) => all.filter((item) => item.id !== id)),
          openChat: () => toast.info(words.opens),
          reload: () => {
            setLoad("loading");
            later(() => setLoad("ready"), 1200);
          },
        }}
      />
    </div>
  );
}
