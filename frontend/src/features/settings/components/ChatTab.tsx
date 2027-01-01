"use client";

import { OwnerOnly } from "@/shared/ui/owner-only";
import { PairedMay } from "@/shared/ui/paired-may";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import * as React from "react";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";

import { AccessibilityRows } from "@/features/accessibility";
import { DesktopBehaviourRows } from "@/features/desktop-behaviour";
import { ManagedRow } from "@/features/managed-policy";
import { ChatListSection } from "@/features/organise-chats";
import { ReadAloudRows } from "@/features/read-aloud";
import { CaptureRows } from "@/features/snap-shot";
import { CleanUpSettings, DictationSourceSettings, DictationTest } from "@/features/voice-input";
import { VoiceWordsSetting } from "@/features/voice-words";
import { ReviewGuidesSetting } from "@/features/review-guides";
import {
  GeneratorsSetting,
  ProjectRulesSection,
  TextGenerationSetting,
  TextRulesSetting,
} from "@/features/text-generation";
import { isMac } from "@/shared/hooks/use-is-mac";
import { getAgentInstructions, getLocalDictation, updateAgentInstructions } from "@/shared/lib/api";
import {
  CHAT_SIZE_MAX,
  CHAT_SIZE_MIN,
  homePageUrl,
  setDevicePrefs,
  useDevicePrefs,
  type DevicePrefs,
} from "@/shared/lib/device-prefs";
import { hasBuiltInBrowser } from "@/shared/lib/in-app-links";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { languageName } from "@/shared/ui/agent/local-dictation";
import {
  AppWindow,
  ArrowSquareOut,
  ArrowsInLineVertical,
  ArrowsOut,
  ArrowUp,
  BookOpenText,
  Brain,
  Eraser,
  ChatsCircle,
  Clock,
  ClockCountdown,
  Columns,
  CursorText,
  File,
  GitPullRequest,
  Globe,
  House,
  Keyboard,
  Lightbulb,
  Lightning,
  ListChecks,
  Microphone,
  PaperPlaneTilt,
  PencilSimple,
  PlusMinus,
  Repeat,
  SidebarSimple,
  SpeakerSlash,
  Stack,
  TextAlignLeft,
  TextT,
  Translate,
} from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SETTINGS_DESCRIPTION_CLASS, SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { PairedFields } from "@/shared/ui/paired-may";

import { projectOptions } from "../lib/project-options";
import { AgentReportsRow } from "./AgentReportsRow";
import { AnswerStreamingRow } from "./AnswerStreamingRow";
import { ContinueChatsRow } from "./ContinueChatsRow";
import { BrowserAccessRows, BrowserSettings } from "./BrowserSettings";
import { ChatDisplayRows } from "./ChatDisplayRows";
import { CodeModeSetting } from "./CodeModeSetting";
import { CommandSandboxSetting } from "./CommandSandboxSetting";
import { PrefSelect, PrefSwitch } from "./PrefRows";
import { SidebarLinkRows } from "./SidebarLinkRows";
import { DictationModelRow, MicrophoneRows } from "./VoiceRows";

// The server refuses a longer text; AGENT_INSTRUCTIONS_MAX in agent_instructions.py.
const INSTRUCTIONS_MAX = 4000;
const APP_LANGUAGE = "app";

/** The language of offline dictation: one model knows one language, so it cannot guess. */
function DictationLanguageRow({ value }: { value: string }) {
  const [languages, setLanguages] = React.useState<string[]>([]);
  React.useEffect(() => {
    getLocalDictation().then(
      (found) => setLanguages(found.available ? found.languages : []),
      () => undefined,
    );
  }, []);
  if (languages.length === 0) return null;
  return (
    <PrefSelect
      icon={Translate}
      label={msg("settings.chat.dictation_language")}
      description={msg("settings.chat.dictation_language.description")}
      value={value || APP_LANGUAGE}
      options={[
        { value: APP_LANGUAGE, label: msg("settings.chat.dictation_language.app"), icon: Translate },
        ...languages.map((code) => ({ value: code, label: languageName(code), icon: Translate })),
      ]}
      onChange={(next) => setDevicePrefs({ dictationLanguage: next === APP_LANGUAGE ? "" : next })}
    />
  );
}

/** What the user wants the agent to know in every chat. Saved on the account. */
function InstructionsSection({ owner }: { owner: string }) {
  // Null until the server answers, so an unread text is never saved over.
  const [saved, setSaved] = React.useState<string | null>(null);
  const [draft, setDraft] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const [failed, setFailed] = React.useState(false);

  React.useEffect(() => {
    let cancelled = false;
    if (!owner) return;
    getAgentInstructions()
      .then(({ instructions }) => {
        if (cancelled) return;
        setSaved(instructions);
        setDraft(instructions);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [owner]);

  const save = async () => {
    setSaving(true);
    try {
      const { instructions } = await updateAgentInstructions(draft);
      setSaved(instructions);
      setDraft(instructions);
      toast.success(msg("settings.saved"));
    } catch {
      toast.error(msg("settings.chat.instructions.save_error"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <section
      aria-labelledby="settings-chat-instructions"
      className="space-y-3 border-t border-border/40 pt-4"
    >
      <div className="space-y-0.5">
        <SettingsHeading icon={PencilSimple} id="settings-chat-instructions">
          {msg("settings.chat.instructions")}
        </SettingsHeading>
        <p
          id="settings-chat-instructions-hint"
          className={cn(SETTINGS_DESCRIPTION_CLASS, "ps-7 text-pretty")}
        >
          {msg("settings.chat.instructions.description")}
        </p>
      </div>
      <Textarea
        dir="auto"
        rows={5}
        className="resize-y"
        maxLength={INSTRUCTIONS_MAX}
        value={draft}
        disabled={saved === null || saving}
        placeholder={msg("settings.chat.instructions.placeholder")}
        aria-labelledby="settings-chat-instructions"
        aria-describedby="settings-chat-instructions-hint"
        onChange={(e) => setDraft(e.target.value)}
      />
      <div className="flex items-center justify-between gap-3 pb-3">
        <span
          role={failed ? "alert" : undefined}
          className={failed ? "text-xs text-destructive" : SETTINGS_DESCRIPTION_CLASS}
        >
          {failed
            ? msg("settings.chat.instructions.load_error")
            : formatMsg("settings.chat.instructions.count", {
                count: draft.length,
                max: INSTRUCTIONS_MAX,
              })}
        </span>
        <Button
          size="sm"
          disabled={saved === null || saving || draft.trim() === saved}
          onClick={() => void save()}
        >
          {msg("billing.payment_methods.save")}
        </Button>
      </div>
    </section>
  );
}

/** The page that a new tab of the built-in browser opens. Enter or leaving the field saves it. */
function HomePageRow({ value }: { value: string }) {
  const [draft, setDraft] = React.useState(value);
  const [invalid, setInvalid] = React.useState(false);
  React.useEffect(() => setDraft(value), [value]);
  const commit = () => {
    const url = homePageUrl(draft);
    setInvalid(url === null);
    if (url === null) return;
    setDraft(url);
    setDevicePrefs({ browserHome: url });
  };
  return (
    <SettingsRow
      icon={House}
      label={msg("settings.chat.browser_home")}
      description={
        <span id="settings-browser-home-hint" className={invalid ? "text-destructive" : undefined}>
          {msg(
            invalid ? "settings.chat.browser_home.invalid" : "settings.chat.browser_home.description",
          )}
        </span>
      }
    >
      <Input
        dir="ltr"
        inputMode="url"
        spellCheck={false}
        autoComplete="off"
        value={draft}
        placeholder={msg("settings.chat.browser_home.placeholder")}
        aria-label={msg("settings.chat.browser_home")}
        aria-describedby="settings-browser-home-hint"
        aria-invalid={invalid || undefined}
        className={cn(TOUCH_FIELD_SM, "w-full sm:w-64")}
        onChange={(e) => {
          setDraft(e.target.value);
          setInvalid(false);
        }}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit();
        }}
      />
    </SettingsRow>
  );
}

/** Settings > Chat: how to write to the agent, how its replies look and what it always knows. */
export function ChatTab() {
  const paired = usePairedBrowser();
  const prefs = useDevicePrefs();
  const { data: session } = useSession();
  const owner = session?.user?.email ?? "";
  const mod = isMac() ? "⌘" : "Ctrl";

  return (
    <div className="flex flex-col">
      <section>
        <PrefSelect<DevicePrefs["sendKey"]>
          icon={PaperPlaneTilt}
          label={msg("settings.chat.send_key")}
          description={msg("settings.chat.send_key.description")}
          value={prefs.sendKey}
          options={[
            { value: "enter", label: "Enter", icon: Keyboard },
            { value: "mod-enter", label: `${mod} + Enter`, icon: Keyboard },
          ]}
          onChange={(sendKey) => setDevicePrefs({ sendKey })}
        />
        <PrefSelect<DevicePrefs["followUp"]>
          icon={ChatsCircle}
          label={msg("settings.chat.follow_up")}
          description={msg("settings.chat.follow_up.description")}
          value={prefs.followUp}
          options={[
            { value: "queue", label: msg("agent.composer.queue"), icon: Stack },
            { value: "steer", label: msg("agent.pending.steer"), icon: Lightning },
          ]}
          onChange={(followUp) => setDevicePrefs({ followUp })}
        />
        <PrefSwitch
          icon={TextT}
          label={msg("settings.formatted_draft.title")}
          description={msg("settings.formatted_draft.hint")}
          checked={prefs.formattedDraft}
          onChange={(formattedDraft) => setDevicePrefs({ formattedDraft })}
        />
        {isLocalMode() && (
          <PrefSwitch
            icon={BookOpenText}
            label={msg("settings.slash_skills.title")}
            description={msg("settings.slash_skills.hint")}
            checked={prefs.skillsInSlashMenu}
            onChange={(skillsInSlashMenu) => setDevicePrefs({ skillsInSlashMenu })}
          />
        )}
        <ManagedRow paths={["promptSuggestionsEnabled"]}>
          <PrefSwitch
            icon={Lightbulb}
            label={msg("settings.chat.suggestions")}
            description={msg("settings.chat.suggestions.description")}
            checked={prefs.suggestions}
            onChange={(suggestions) => setDevicePrefs({ suggestions })}
          />
        </ManagedRow>
        <ManagedRow paths={["idleCompaction", "compactIdleThreads"]}>
          <PrefSwitch
            icon={ArrowsInLineVertical}
            label={msg("settings.chat.compact_idle")}
            description={msg("settings.chat.compact_idle.description")}
            checked={prefs.compactIdle}
            onChange={(compactIdle) => setDevicePrefs({ compactIdle })}
          />
        </ManagedRow>
        {isLocalMode() && (
          <ManagedRow paths={["backgroundCompactionEnabled"]}>
            <PrefSwitch
              icon={Stack}
              label={msg("settings.chat.compact_background")}
              description={msg("settings.chat.compact_background.description")}
              checked={prefs.compactInBackground}
              onChange={(compactInBackground) => setDevicePrefs({ compactInBackground })}
            />
          </ManagedRow>
        )}
        <MicrophoneRows />
        {isLocalMode() && (
          <PairedMay call="POST /local/engine/v1/speech/keys">
            <DictationSourceSettings />
          </PairedMay>
        )}
        {isLocalMode() && !prefs.dictationSource && (
          <OwnerOnly>
            <DictationLanguageRow value={prefs.dictationLanguage} />
          </OwnerOnly>
        )}
        {isLocalMode() && !prefs.dictationSource && (
          <OwnerOnly>
            <DictationModelRow choice={prefs.dictationLanguage} />
          </OwnerOnly>
        )}
        {isLocalMode() && <DictationTest />}
        {isLocalMode() && (
          <PairedMay call="POST /local/engine/v1/speech/cleanUpModel">
            <CleanUpSettings />
          </PairedMay>
        )}
        {isLocalMode() && (
          <PrefSwitch
            icon={Microphone}
            label={msg("settings.chat.raw_audio")}
            description={msg("settings.chat.raw_audio.description")}
            checked={prefs.rawAudio}
            onChange={(rawAudio) => setDevicePrefs({ rawAudio })}
          />
        )}
        {isLocalMode() && (
          <PrefSwitch
            icon={Eraser}
            label={msg("settings.chat.remove_hesitation")}
            description={msg("settings.chat.remove_hesitation_hint")}
            checked={prefs.removeHesitation}
            onChange={(removeHesitation) => setDevicePrefs({ removeHesitation })}
          />
        )}
        {isLocalMode() && (
          <PrefSwitch
            icon={Repeat}
            label={msg("settings.chat.remove_repeats")}
            description={msg("settings.chat.remove_repeats.description")}
            checked={prefs.removeRepeats}
            onChange={(removeRepeats) => setDevicePrefs({ removeRepeats })}
          />
        )}
        {isLocalMode() && (
          <PrefSwitch
            icon={SpeakerSlash}
            label={msg("settings.chat.skip_silence")}
            description={msg("settings.chat.skip_silence.description")}
            checked={prefs.skipSilence}
            onChange={(skipSilence) => setDevicePrefs({ skipSilence })}
          />
        )}
        {isLocalMode() && (
          <PrefSelect<DevicePrefs["dictationKeyMode"]>
            icon={Keyboard}
            label={msg("settings.chat.dictation_key")}
            description={msg("settings.chat.dictation_key.description")}
            value={prefs.dictationKeyMode}
            options={[
              { value: "auto", label: msg("settings.chat.dictation_key.auto") },
              { value: "toggle", label: msg("settings.chat.dictation_key.toggle") },
              { value: "hold", label: msg("settings.chat.dictation_key.hold") },
            ]}
            onChange={(dictationKeyMode) => setDevicePrefs({ dictationKeyMode })}
          />
        )}
        {isLocalMode() && <VoiceWordsSetting loadProjects={projectOptions} />}
        {isLocalMode() && (
          <ManagedRow paths={["textGenerationModelSelection"]}>
            <PairedFields call="POST /local/engine/v1/textGeneration/set">
              <TextGenerationSetting />
            </PairedFields>
          </ManagedRow>
        )}
        {isLocalMode() && <TextRulesSetting />}
        {isLocalMode() && (
          <ManagedRow paths={["textGenerators"]}>
            <PairedMay call="POST /local/engine/v1/textGeneration/generators">
              <GeneratorsSetting />
            </PairedMay>
          </ManagedRow>
        )}
        {isLocalMode() && (
          <ManagedRow
            paths={["reviewGuidesEnabled", "reviewGuideModelSelection", "reviewGuideInstructions"]}
          >
            <ReviewGuidesSetting />
          </ManagedRow>
        )}
      </section>

      <section className="border-t border-border/40">
        <SettingsRow
          icon={TextT}
          label={msg("settings.chat.size")}
          description={msg("settings.chat.size.description")}
        >
          <span className="flex items-center gap-2">
            <NumberInput
              size="sm"
              min={CHAT_SIZE_MIN}
              max={CHAT_SIZE_MAX}
              step={1}
              value={prefs.chatSize}
              aria-label={msg("settings.chat.size")}
              onChange={(chatSize) => setDevicePrefs({ chatSize })}
              className="w-28"
            />
            <span className="text-xs text-muted-foreground">{msg("settings.code.size.px")}</span>
          </span>
        </SettingsRow>
        <PrefSelect<DevicePrefs["chatWidth"]>
          icon={Columns}
          label={msg("settings.chat.width")}
          description={msg("settings.chat.width.description")}
          value={prefs.chatWidth}
          options={[
            { value: "comfortable", label: msg("settings.chat.width.comfortable"), icon: TextAlignLeft },
            { value: "wide", label: msg("settings.chat.width.wide"), icon: Columns },
            { value: "full", label: msg("settings.chat.width.full"), icon: ArrowsOut },
          ]}
          onChange={(chatWidth) => setDevicePrefs({ chatWidth })}
        />
        <PrefSelect<DevicePrefs["timeFormat"]>
          icon={Clock}
          label={msg("settings.chat.time_format")}
          description={msg("settings.chat.time_format.description")}
          value={prefs.timeFormat}
          options={[
            { value: "locale", label: msg("settings.chat.time_format.locale"), icon: Translate },
            { value: "12-hour", label: msg("settings.chat.time_format.12"), icon: Clock },
            { value: "24-hour", label: msg("settings.chat.time_format.24"), icon: ClockCountdown },
          ]}
          onChange={(timeFormat) => setDevicePrefs({ timeFormat })}
        />
        <PrefSwitch
          icon={ArrowUp}
          label={msg("settings.chat.open_at_last")}
          description={msg("settings.chat.open_at_last.description")}
          checked={prefs.openAtLastMessage}
          onChange={(openAtLastMessage) => setDevicePrefs({ openAtLastMessage })}
        />
        <PrefSwitch
          icon={ListChecks}
          label={msg("settings.chat.steps")}
          description={msg("settings.chat.steps.description")}
          checked={prefs.keepStepsOpen}
          onChange={(keepStepsOpen) => setDevicePrefs({ keepStepsOpen })}
        />
        <PrefSwitch
          icon={Brain}
          label={msg("settings.chat.thinking")}
          description={msg("settings.chat.thinking.description")}
          checked={prefs.showThinking}
          onChange={(showThinking) => setDevicePrefs({ showThinking })}
        />
        <PrefSwitch
          icon={PlusMinus}
          label={msg("settings.chat.math")}
          description={msg("settings.chat.math.description")}
          checked={prefs.renderMath}
          onChange={(renderMath) => setDevicePrefs({ renderMath })}
        />
        <PrefSwitch
          icon={CursorText}
          label={msg("settings.chat.inline_code")}
          description={msg("settings.chat.inline_code.description")}
          checked={prefs.selectInlineCode}
          onChange={(selectInlineCode) => setDevicePrefs({ selectInlineCode })}
        />
        {isLocalMode() && (
          <>
            <AnswerStreamingRow />
            <ContinueChatsRow />
            <AgentReportsRow />
            <ChatDisplayRows />
            <PrefSwitch
              icon={SidebarSimple}
              label={msg("settings.open_panels.title")}
              description={msg("settings.open_panels.hint")}
              checked={prefs.openPanels}
              onChange={(openPanels) => setDevicePrefs({ openPanels })}
            />
            <PrefSwitch
              icon={ArrowsInLineVertical}
              label={msg("settings.fold_updates.title")}
              description={msg("settings.fold_updates.hint")}
              checked={prefs.foldBackgroundUpdates}
              onChange={(foldBackgroundUpdates) => setDevicePrefs({ foldBackgroundUpdates })}
            />
          </>
        )}
      </section>

      {isLocalMode() && (
        <section className="border-t border-border/40 empty:hidden">
          <ReadAloudRows />
        </section>
      )}

      {isLocalMode() && (
        <section className="border-t border-border/40">
          <AccessibilityRows settings={prefs} onChange={setDevicePrefs} />
        </section>
      )}
      {isLocalMode() && <ChatListSection />}
      {isLocalMode() && (
        <section className="border-t border-border/40">
          <SidebarLinkRows />
        </section>
      )}
      {isLocalMode() && <ProjectRulesSection />}

      <OwnerOnly>
        <section className="border-t border-border/40">
          <CodeModeSetting />
          <CommandSandboxSetting />
        </section>

        <InstructionsSection key={owner} owner={owner} />
      </OwnerOnly>

      <section className="border-t border-border/40">
        <PrefSelect<DevicePrefs["fileLinkTarget"]>
          icon={File}
          label={msg("settings.chat.file_links")}
          description={msg("settings.chat.file_links.description")}
          value={prefs.fileLinkTarget}
          options={[
            { value: "panel", label: msg("settings.chat.file_links.panel"), icon: SidebarSimple },
            { value: "dialog", label: msg("settings.chat.file_links.dialog"), icon: AppWindow },
          ]}
          onChange={(fileLinkTarget) => setDevicePrefs({ fileLinkTarget })}
        />
        {isLocalMode() && (
          <PrefSwitch
            icon={GitPullRequest}
            label={msg("settings.chat.pull_links")}
            description={msg("settings.chat.pull_links.description")}
            checked={prefs.pullLinksInApp}
            onChange={(pullLinksInApp) => setDevicePrefs({ pullLinksInApp })}
          />
        )}
        {paired && <BrowserAccessRows />}
        {hasBuiltInBrowser() && (
          <>
            <PrefSelect<DevicePrefs["linkTarget"]>
              icon={ArrowSquareOut}
              label={msg("settings.chat.links")}
              description={msg("settings.chat.links.description")}
              value={prefs.linkTarget}
              options={[
                { value: "system", label: msg("settings.chat.links.system"), icon: ArrowSquareOut },
                { value: "app", label: msg("settings.chat.links.app"), icon: Globe },
              ]}
              onChange={(linkTarget) => setDevicePrefs({ linkTarget })}
            />
            <HomePageRow value={prefs.browserHome} />
            <BrowserSettings />
          </>
        )}
        {isLocalMode() && (
          <PrefSelect<DevicePrefs["sideChatTarget"]>
            icon={ChatsCircle}
            label={msg("settings.chat.side_chats")}
            description={msg("settings.chat.side_chats.description")}
            value={prefs.sideChatTarget}
            options={[
              { value: "panel", label: msg("settings.chat.side_chats.panel"), icon: SidebarSimple },
              { value: "main", label: msg("settings.chat.side_chats.main"), icon: AppWindow },
            ]}
            onChange={(sideChatTarget) => setDevicePrefs({ sideChatTarget })}
          />
        )}
        <CaptureRows />
      </section>
      <section className="border-t border-border/40 empty:hidden">
        <DesktopBehaviourRows />
      </section>
    </div>
  );
}
