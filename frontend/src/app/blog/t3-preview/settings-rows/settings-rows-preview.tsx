"use client";

import { useEffect, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { toast } from "react-toastify";

import { AccessibilityRows, DEFAULT_ACCESSIBILITY } from "@/features/accessibility";
import {
  BackgroundServiceRow,
  type ServiceAction,
  type ServiceState,
} from "@/features/background-service";
import { BroadcastModeRow, DEFAULT_BROADCAST_MODE } from "@/features/broadcast-mode";
import { CustomFrontendRow } from "@/features/custom-frontends";
import {
  CloseTerminalDialog,
  DEFAULT_DESKTOP_SETTINGS,
  DeleteChatDialog,
  DesktopRows,
  QuitNotice,
} from "@/features/desktop-behaviour";
import { DEFAULT_KEEP_AWAKE, KeepAwakeRow } from "@/features/keep-awake";
import { ManagedSetting } from "@/features/managed-policy";
import { ChatListSettingsRows, DEFAULT_CHAT_LIST_SETTINGS } from "@/features/organise-chats";
import { DEFAULT_TELEMETRY, TelemetryRow, type TelemetryLevel } from "@/features/telemetry";
import { TextGenerationRow } from "@/features/text-generation";
import { noteCliModels } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { screenText, type ScreenTexts } from "@/shared/lib/screen-texts";
import type { CatalogModel } from "@/shared/types/api";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  ArrowClockwise,
  ChartBar,
  Code,
  Desktop,
  HardDrive,
  Eye,
  SlidersHorizontal,
  Trash,
  Tray,
} from "@/shared/ui/icons";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import { SettingsFrame, type Tab } from "./settings-frame";
import samples from "./settings-rows-sample.json";

const EFFORTS = ["low", "medium", "high"];
const model = (value: string, label: string): CatalogModel => ({
  value,
  label,
  display_name: label,
  provider: value.split("/")[0] ?? "",
  supports_thinking: true,
  reasoning_efforts: EFFORTS,
  default_reasoning_effort: "low",
  supports_vision: true,
  available: true,
  featured: true,
});
const MODELS = [
  model("claude-code/haiku", "Haiku 5.5"),
  model("claude-code/sonnet", "Sonnet 5.6"),
  model("codex-cli/gpt-5.4-mini", "GPT-5.4 mini"),
  model("copilot/gpt-5.5", "GPT-5.5"),
];
noteCliModels(MODELS);

type Case = keyof typeof samples.en.cases;
const CASES = (Object.keys(samples.en.cases) as Case[]).map((value) => ({
  value,
  label: { en: samples.en.cases[value], he: samples.he.cases[value] },
}));

interface ViewProps {
  state: PreviewState;
  words: typeof samples.en.words;
}

interface AppSample {
  model: string | null;
  effort: string | null;
  awake: boolean;
  broadcast: boolean;
  telemetry: TelemetryLevel;
  inlineCode: boolean;
  restart: boolean;
  cleanup: boolean;
  analytics: boolean;
}

/** The app puts a choice back and says so when it cannot save it. */
const saveFailed = () => toast.error(msg("settings.upkeep.save_failed"));

function Section({
  icon,
  title,
  children,
}: {
  icon: ComponentProps<typeof SettingsHeading>["icon"];
  title: string;
  children: ReactNode;
}) {
  return (
    <section className="border-t border-border/40 pt-4 pb-2 first:border-t-0 first:pt-0">
      <SettingsHeading icon={icon}>{title}</SettingsHeading>
      {children}
    </section>
  );
}

/** One sample setting: it loads for ever, refuses a change, or keeps it. */
function useSample<T extends object>(state: PreviewState, first: T) {
  const [value, setValue] = useState(first);
  return {
    value: state === "loading" ? null : value,
    change: (patch: Partial<T>) =>
      state === "failed" ? saveFailed() : setValue({ ...value, ...patch }),
  };
}

function useSampleService(state: PreviewState, locked: boolean) {
  const first: ServiceState =
    state === "loading" || state === "failed"
      ? { status: state }
      : state === "empty"
        ? { status: "unavailable", reason: "other_home" }
        : state === "long"
          ? {
              status: "broken",
              logPath:
                "/Users/sample/Library/Application Support/Skynet/logs/background-service.log",
            }
          : locked
            ? { status: "running", version: "1.4.2" }
            : { status: "running", version: "1.4.2", updateReady: true };
  const [service, setService] = useState<ServiceState>(first);
  const [busy, setBusy] = useState<ServiceAction | null>(null);
  const timer = useRef(0);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const onAction = (action: ServiceAction) => {
    setBusy(action);
    timer.current = window.setTimeout(() => {
      setBusy(null);
      setService(action === "remove" ? { status: "off" } : { status: "running", version: "1.5.0" });
    }, 1500);
  };
  return {
    service,
    busy,
    workingChats: 2,
    onAction,
    onRetry: () => setService({ status: "off" }),
  };
}

function SettingsView({
  state,
  words,
  first,
  locked,
}: ViewProps & { first: Tab; locked: boolean }) {
  const [tab, setTab] = useState(first);
  const app = useSample<AppSample>(state, {
    model: "claude-code/haiku",
    effort: "low",
    awake: DEFAULT_KEEP_AWAKE,
    broadcast: DEFAULT_BROADCAST_MODE,
    telemetry: DEFAULT_TELEMETRY,
    inlineCode: true,
    restart: true,
    cleanup: true,
    analytics: false,
  });
  const desktop = useSample(state, DEFAULT_DESKTOP_SETTINGS);
  const access = useSample(state, DEFAULT_ACCESSIBILITY);
  const list = useSample(state, {
    ...DEFAULT_CHAT_LIST_SETTINGS,
    ...(state === "empty" && { doneAfterDays: null, snoozeChoices: [] }),
    ...(state === "long" && {
      snoozeChoices: [
        ...DEFAULT_CHAT_LIST_SETTINGS.snoozeChoices,
        { kind: "after" as const, minutes: 43200 },
        { kind: "after" as const, minutes: 45 },
        { kind: "at" as const, day: "wednesday" as const, time: "13:30" },
      ],
    }),
  });
  const service = useSampleService(state, locked);
  const [source, setSource] = useState<string | null>(
    state === "failed"
      ? "http://localhost:5173"
      : state === "long"
        ? "/Users/sample/Projects/my-own-interface-for-skynet/packages/desktop/dist"
        : null,
  );
  const [checking, setChecking] = useState(false);
  const policy = locked
    ? {
        organization: words.organization,
        reason: state === "long" ? words.long_reason : words.reason,
        supportUrl: "https://example.com/support",
      }
    : null;
  const tabs: Partial<Record<Tab, ReactNode>> = {
    chat: (
      <div className="flex flex-col gap-2">
        <div>
          <ManagedSetting policy={policy}>
            <TextGenerationRow
              value={app.value?.model ?? null}
              onChange={(next) => app.change({ model: next })}
              effort={app.value?.effort ?? null}
              onEffortChange={(effort) => app.change({ effort })}
              menu={{
                models: MODELS,
                allModels: MODELS,
                side: "local",
                cliModels: {
                  state: state === "loading" || state === "failed" ? state : "ready",
                  onRetry: saveFailed,
                },
              }}
            />
          </ManagedSetting>
          <PrefSwitch
            icon={Code}
            label={msg("settings.chat.inline_code")}
            description={msg("settings.chat.inline_code.description")}
            checked={app.value?.inlineCode ?? null}
            onChange={(inlineCode) => app.change({ inlineCode })}
          />
        </div>
        <Section icon={Tray} title={screenText("organise_chats_settings")("title")}>
          <ChatListSettingsRows settings={list.value} onChange={list.change} />
        </Section>
        <Section icon={Desktop} title={words.app}>
          <DesktopRows settings={desktop.value} onChange={desktop.change} />
        </Section>
        <Section icon={Eye} title={screenText("accessibility")("title")}>
          <AccessibilityRows settings={access.value} onChange={access.change} />
        </Section>
      </div>
    ),
    clis: (
      <Section icon={HardDrive} title={msg("settings.upkeep.title")}>
        <ManagedSetting policy={policy}>
          <KeepAwakeRow on={app.value?.awake ?? null} onChange={(awake) => app.change({ awake })} />
        </ManagedSetting>
        <BackgroundServiceRow {...service} />
        <PrefSwitch
          icon={ArrowClockwise}
          label={msg("settings.upkeep.restart")}
          description={msg("settings.upkeep.restart.description")}
          checked={app.value?.restart ?? null}
          onChange={(restart) => app.change({ restart })}
        />
        <PrefSwitch
          icon={Trash}
          label={msg("settings.upkeep.cleanup")}
          description={msg("settings.upkeep.cleanup.description")}
          checked={app.value?.cleanup ?? null}
          onChange={(cleanup) => app.change({ cleanup })}
        />
      </Section>
    ),
    privacy: (
      <div>
        <PrefSwitch
          icon={ChartBar}
          label={msg("settings.privacy.analytics.label")}
          description={msg("settings.privacy.analytics.description")}
          checked={app.value?.analytics ?? null}
          onChange={(analytics) => app.change({ analytics })}
        />
        <ManagedSetting policy={policy}>
          <TelemetryRow
            level={app.value?.telemetry ?? null}
            onChange={(telemetry) => app.change({ telemetry })}
          />
        </ManagedSetting>
        <BroadcastModeRow
          on={app.value?.broadcast ?? null}
          onChange={(broadcast) => app.change({ broadcast })}
        />
      </div>
    ),
    mods: (
      <CustomFrontendRow
        source={source}
        unavailable={state === "failed"}
        checking={checking}
        onUse={setSource}
        onRestore={() => setSource(null)}
        onRetry={() => {
          setChecking(true);
          window.setTimeout(() => setChecking(false), 1500);
        }}
      />
    ),
  };
  return (
    <SettingsFrame tab={tab} onTab={setTab}>
      {tabs[tab] ?? <EmptyState variant="compact" icon={SlidersHorizontal} title={words.nothing} />}
    </SettingsFrame>
  );
}

function QuestionsView({ words }: ViewProps) {
  const [open, setOpen] = useState<"delete" | "terminal" | "hold" | "double-click" | null>(null);
  const [mode, setMode] = useState<"hold" | "double-click">("hold");
  const timer = useRef(0);
  const quit = (next: "hold" | "double-click") => {
    setMode(next);
    setOpen(next);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setOpen(null), 2500);
  };
  const dialog = (name: "delete" | "terminal") => ({
    open: open === name,
    onOpenChange: (next: boolean) => setOpen(next ? name : null),
    onConfirm: () => setOpen(null),
  });
  return (
    <div className="flex flex-wrap gap-2 p-6">
      <Button variant="outline" onClick={() => setOpen("delete")}>
        {words.delete}
      </Button>
      <Button variant="outline" onClick={() => setOpen("terminal")}>
        {words.terminal}
      </Button>
      <Button variant="outline" onClick={() => quit("hold")}>
        {words.quit_hold}
      </Button>
      <Button variant="outline" onClick={() => quit("double-click")}>
        {words.quit_twice}
      </Button>
      <DeleteChatDialog title={words.chat_title} {...dialog("delete")} />
      <CloseTerminalDialog command="npm run dev" {...dialog("terminal")} />
      <QuitNotice open={open === mode} mode={mode} shortcut="⌘Q" />
    </div>
  );
}

export function SettingsRowsPreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame
      texts={texts}
      states={["ready", "loading", "failed", "empty", "long"]}
      cases={CASES}
    >
      {({ state, current, he }) => {
        const { words } = samples[he ? "he" : "en"];
        const name = current as Case;
        if (name === "questions") return <QuestionsView state={state} words={words} />;
        const locked = name === "locked";
        return (
          <SettingsView
            state={state}
            words={words}
            first={locked ? "privacy" : name}
            locked={locked}
          />
        );
      }}
    </PreviewFrame>
  );
}
