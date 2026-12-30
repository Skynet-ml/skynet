"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "react-toastify";

import { useToolNames } from "@/features/agent-panel";
import {
  DevicesSettings,
  DeviceTab,
  type Device,
  type DevicesLoad,
  type PlatformStatus,
} from "@/features/devices";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { AgentThread, ChatTranscript, Composer, type AgentMessage } from "@/shared/ui/agent";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import samples from "./devices-sample.json";
import { FIRST_SCREEN, samplePicture, SampleScreen, touchSample } from "./sample-screen";

const DEVICES: Device[] = [
  {
    id: "a",
    name: "iPhone 17 Pro",
    version: "iOS 26.2",
    platform: "ios",
    physical: false,
    state: "on",
  },
  {
    id: "b",
    name: "Pixel 10",
    version: "Android 16",
    platform: "android",
    physical: true,
    state: "on",
  },
  {
    id: "c",
    name: "iPhone 16",
    version: "iOS 26.2",
    platform: "ios",
    physical: true,
    state: "lost",
  },
  {
    id: "d",
    name: "iPhone SE",
    version: "iOS 18.6",
    platform: "ios",
    physical: false,
    state: "off",
  },
  {
    id: "e",
    name: "iPad Air",
    version: "iPadOS 26.2",
    platform: "ios",
    physical: false,
    state: "off",
  },
  {
    id: "f",
    name: "Pixel Tablet",
    version: "Android 16",
    platform: "android",
    physical: false,
    state: "off",
  },
];

export function DevicesPreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame
      texts={texts}
      states={["ready", "loading", "failed", "empty", "long"]}
      cases={[
        { value: "pane", label: { en: "Side pane", he: samples.he.pane } },
        { value: "agent", label: { en: "Agent at work", he: samples.he.agent } },
        { value: "settings", label: { en: "Settings", he: samples.he.settings } },
      ]}
    >
      {({ state, current, he }) => <View state={state} current={current} he={he} />}
    </PreviewFrame>
  );
}

function View({ state, current, he }: { state: PreviewState; current: string; he: boolean }) {
  const words = samples[he ? "he" : "en"];
  const [load, setLoad] = useState<DevicesLoad>(
    state === "loading" || state === "failed" ? state : "ready",
  );
  const [devices, setDevices] = useState<Device[]>(() =>
    state === "empty"
      ? []
      : DEVICES.map((device) => (state === "long" ? { ...device, name: words.long } : device)),
  );
  const [allowed, setAllowed] = useState(true);
  const timers = useRef<Array<ReturnType<typeof setTimeout>>>([]);
  useEffect(() => {
    const all = timers.current;
    return () => all.forEach(clearTimeout);
  }, []);
  const later = (run: () => void, ms: number) => timers.current.push(setTimeout(run, ms));
  const patch = (id: string, next: Device["state"]) =>
    setDevices((all) => all.map((d) => (d.id === id ? { ...d, state: next } : d)));
  const actions = {
    start: (id: string) => {
      patch(id, "starting");
      // A start that the user stopped stays stopped.
      later(
        () =>
          setDevices((all) =>
            all.map((d) => (d.id === id && d.state === "starting" ? { ...d, state: "on" } : d)),
          ),
        6000,
      );
    },
    stop: (id: string) => patch(id, "off"),
    refresh: () => {
      setLoad("loading");
      later(() => setLoad("ready"), 1200);
    },
  };
  if (current === "settings") {
    const platforms: PlatformStatus[] =
      state === "empty"
        ? [
            { platform: "ios", gap: "xcode" },
            { platform: "android", gap: "android_sdk" },
          ]
        : state === "long"
          ? [
              { platform: "ios", gap: "ios_runtime" },
              { platform: "android", gap: "android_device" },
            ]
          : [
              { platform: "ios", gap: null },
              { platform: "android", gap: null },
            ];
    return (
      <div className="mx-auto w-full max-w-2xl p-5">
        <DevicesSettings
          load={load}
          devices={devices}
          platforms={platforms}
          agentsAllowed={allowed}
          onAgentsAllowed={setAllowed}
          actions={actions}
        />
      </div>
    );
  }
  return (
    <Pane
      words={words}
      he={he}
      load={load}
      devices={devices}
      actions={actions}
      agent={current === "agent"}
    />
  );
}

function Pane({
  words,
  he,
  load,
  devices,
  actions,
  agent,
}: {
  words: typeof samples.en;
  he: boolean;
  load: DevicesLoad;
  devices: Device[];
  actions: Parameters<typeof DeviceTab>[0]["actions"];
  agent: boolean;
}) {
  const toolNames = useToolNames(undefined);
  const [openId, setOpenId] = useState<string | null>(agent ? "a" : null);
  const [drives, setDrives] = useState(agent);
  const [turned, setTurned] = useState(false);
  const [screen, setScreen] = useState(FIRST_SCREEN);
  const [draft, setDraft] = useState("");
  const [pictures, setPictures] = useState<Array<{ id: string; name: string; url: string }>>([]);
  const [messages, setMessages] = useState<AgentMessage[]>([
    { role: "user", content: words.ask },
    { role: "assistant", content: words.reply },
  ]);
  const open = devices.find((device) => device.id === openId);
  const tall = open?.name.startsWith("iPad") ? 3 / 4 : 9 / 19.5;
  return (
    <div className="flex h-full min-h-0 flex-col-reverse md:flex-row">
      <section
        className="flex min-w-0 shrink-0 flex-col md:min-h-0 md:flex-1"
        aria-label={words.chat}
      >
        <div className="hidden min-h-0 flex-1 flex-col md:flex">
          <AgentThread
            streaming={false}
            isEmpty={false}
            emptyState={null}
            scrollDeps={[messages.length]}
          >
            <ChatTranscript
              toolNames={toolNames}
              messages={messages}
              streaming={false}
              editAndResend={() => false}
              editable={false}
            />
          </AgentThread>
        </div>
        <Composer
          value={draft}
          onChange={setDraft}
          onSubmit={() => {
            setMessages((all) => [...all, { role: "user", content: draft }]);
            setDraft("");
            setPictures([]);
          }}
          placeholder={words.placeholder}
          streaming={false}
          attachments={false}
          dictation={false}
          media={{
            items: pictures.map((picture) => ({ ...picture, kind: "image" as const })),
            onRemove: (id) => setPictures((all) => all.filter((picture) => picture.id !== id)),
          }}
        />
      </section>
      <aside
        aria-label={words.pane}
        className="flex min-h-0 w-full min-w-0 flex-1 flex-col border-s border-border/40 md:w-[26rem] md:flex-none"
      >
        <DeviceTab
          load={load}
          devices={devices}
          openId={openId}
          onOpen={setOpenId}
          actions={actions}
          ratio={turned ? 1 / tall : tall}
          screen={<SampleScreen state={screen} words={words} he={he} />}
          onTouch={(_, to) => setScreen((now) => touchSample(now, to))}
          onKey={(key) =>
            setScreen((now) => ({
              ...now,
              typed:
                key === "Backspace"
                  ? now.typed.slice(0, -1)
                  : key.length === 1
                    ? now.typed + key
                    : now.typed,
            }))
          }
          onButton={(button) =>
            setScreen((now) => ({ ...now, touch: null, view: button === "back" ? "app" : "home" }))
          }
          onRotate={() => setTurned((now) => !now)}
          onPicture={() =>
            setPictures((all) => [
              ...all,
              {
                id: crypto.randomUUID(),
                name: words.picture.replace("{name}", open?.name ?? ""),
                url: samplePicture(),
              },
            ])
          }
          agentDrives={drives}
          onTakeOver={() => setDrives(false)}
          onSettings={() => toast.info(words.opens)}
        />
      </aside>
    </div>
  );
}
