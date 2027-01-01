"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { useCompletionNotification, useRequestNotification } from "@/shared/hooks/use-completion-notification";
import { useEscapeStop } from "@/shared/hooks/use-escape-stop";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { useWait } from "@/shared/hooks/use-wait";
import { createPortal } from "react-dom";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useSession } from "next-auth/react";
import { AnimatePresence } from "motion/react";
import {
  ArrowClockwise,
  ArrowsIn,
  ArrowsInLineVertical,
  Brain,
  CaretDown,
  CaretUp,
  ChartBar,
  ChatsCircle,
  ClockCounterClockwise,
  Copy,
  CopySimple,
  Cpu,
  DownloadSimple,
  Gear,
  GitFork,
  Key,
  Keyboard,
  ListChecks,
  PencilSimple,
  Plus,
  Power,
  Repeat,
  ShareNetwork,
  SignIn,
  SignOut,
  Wallet,
  X,
} from "@/shared/ui/icons";
import { WORKSPACE_AREAS } from "@/shared/lib/area-focus";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";

import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { AgentThread, CHAT_COLUMN } from "@/shared/ui/agent/agent-thread";
import {
  CHAT_ERROR_ICON_BUTTON_CLASS,
  ChatErrorBanner,
  useErrorIsNew,
} from "@/shared/ui/agent/chat-error-banner";
import { useStableHandlers } from "@/shared/lib/use-stable-handlers";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Spinner } from "@/shared/ui/spinner";
import { CAPACITY_ERROR_CODE, capacityRetryDelay } from "@/shared/ui/agent/capacity-retry";
import { ReconnectingNotice } from "@/shared/ui/agent/reconnecting-notice";
import { ForkedNotice, ModelChangedNotice } from "@/shared/ui/agent/chat-notices";
import { UserMessageRail } from "@/shared/ui/agent/user-message-rail";
import { ChatTranscript } from "@/shared/ui/agent/chat-transcript";
import { RewindDialog } from "@/shared/ui/agent/rewind-dialog";
import { UiActionsContext, type UiActions } from "@/shared/ui/agent/ui-block-view";
import { Composer, type TypedText } from "@/shared/ui/agent/composer";
import {
  NO_PARTS,
  asMessage,
  asWritten,
  byModel,
  changed,
  joinWritten,
  type Message,
} from "@/shared/ui/agent/model-parts";
import { splitPastes, withFilePaths } from "@/shared/ui/agent/pasted-text";
import { preloadMessageMarkdown } from "@/shared/ui/agent/lazy-message-markdown";
import { quoteMarkdown } from "@/shared/ui/agent/selection-markdown";
import { LineCommentLinkContext } from "@/shared/ui/agent/user-bubble";
import { MediaUrlContext } from "@/shared/ui/agent/media-attachments";
import { SkillsContext } from "@/shared/ui/agent/skill-names";
import { ChatFileLinks } from "./chat-file-links";
import { AddSecretDialog } from "./AddSecretDialog";
import { ChatThreadSkeleton } from "./ChatThreadSkeleton";
import {
  joinLineComments,
  lineCommentId,
  withLineComments,
  type LineComment,
} from "@/shared/ui/agent/line-comments";
import { SubagentDefaultsContext, subagentFallbacks, subagentTurnModels } from "@/shared/ui/agent/subagent-model";
import {
  ComposerModelMenu,
  menuDefaultModel,
  type ModelMenuHandle,
} from "@/shared/ui/agent/composer-model-menu";
import {
  labelsOnlyValue,
  resolveSlashOption,
  slashEfforts,
  slashKeepsFast,
  slashModels as slashListedModels,
  type SlashCommand,
} from "@/shared/ui/agent/slash-commands";
import { downloadChatMarkdown } from "@/shared/lib/chat-export";
import { SubagentItemsContext } from "./AgentToolBody";
import { ChatHeader } from "./ChatHeader";
import { HeaderGitActions, MoveProjectMenu } from "./HeaderFolderActions";
import { CommandBox } from "./CommandBox";
import { ChatShareDialog } from "./ChatShareDialog";
import { cliEffort, liveEffort } from "@/shared/lib/effort-slider";
import {
  cachedCatalog,
  getChatKeyCatalog,
  getModelCatalog,
  isSavedKeyPick,
  onByokModelCatalogChange,
  savedKeyRows,
} from "@/shared/lib/model-catalog";
import { effortLabel, effortsFor, supportsEffortSlider } from "@/shared/lib/model-efforts";
import {
  modelDisplayName,
  modelLogoSlug,
  modelProviderSlug,
} from "@/shared/lib/model-provider";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import type { CatalogModel } from "@/shared/types/api";
import { AskQuestions } from "@/shared/ui/agent/question-choices";
import type {
  AgentMessage,
  AgentToolCall,
  AskAnswer,
  ChatCompaction,
  ModelTag,
  TurnAccount,
} from "@/shared/ui/agent/types";
import { tagsAfter } from "@/shared/ui/agent/model-tags";
import { SnapSources, useSnapShot } from "@/features/snap-shot";
import { useAgentTheme } from "@/features/agent-theme";
import { useVoiceWords } from "@/features/voice-words";
import { FloatingBrowser, useBrowserPicks } from "@/features/artifacts";
import { FloatingDevice, useAgentDevices, useDevicePictures } from "@/features/devices";
import { SubmitSplashOverlay, SUBMIT_SPLASH_HOLD_MS } from "@/shared/ui/submit-splash-overlay";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { cn } from "@/shared/lib/utils";
import { SETUP_SUBMITTED_EVENT } from "@/shared/lib/setup-draft";
import { readOptionPicks, turnModelOptions } from "@/shared/lib/model-options";
import { requestNextChat } from "@/shared/lib/sidebar-toggle";
import { sessionIdentity } from "@/shared/lib/session-identity";
import { secretReference } from "@/shared/lib/pasted-secrets";
import { formatMsg } from "@/shared/lib/messages";

import {
  chatAccountNote,
  chatAccountRows,
  engineAccountId,
  useEngineAccounts,
  useLiveEngineAccount,
  AgentSignInAddress,
  hostCliCapabilities,
  hostCliChatModes,
  hostCliProvider,
  isHostCliModelId,
  listPickedCli,
  localAgentEffort,
  localTurnRow,
  MENU_GROUP_LABELS,
  menuPickState,
  modelMentions,
  RETIRED_AUTO_MODEL,
  skillsAccount,
  turnAccount,
  turnAccountName,
  useChatCliAccount,
  useChatCliAccounts,
  useLocalAgentMenuModels,
  useCliCommands,
  useLocalSkills,
  useEngineChatSettings,
  useEngineReady,
  useEngineSuggestion,
} from "@/features/local-runtime";
import {
  SETTINGS_TABS,
  parseAgentPreferencePatch,
  reloadMods,
  useSettingsActions,
  useUserPrefs,
} from "@/features/settings";
import { ChatAnnouncer, chatMoment } from "@/features/accessibility";
import { engineCall } from "@/features/local-engine";
import { isKnownEngineChat } from "@/features/local-engine/chats";
import { linkedProblemText } from "@/features/computer-links/linked-chats";
import { HERE } from "@/features/computer-links/weights";
import { wslSystem } from "@/features/computer-links/wsl-folders";
import { ChatHandoff } from "@/features/machine-handoff";
import { MovedChatDialog } from "@/features/machine-handoff/moved-chat";
import { cliPolicy, useManagedPolicy, usePolicySummary } from "@/features/managed-policy";
import { McpScopeButton, useMcpScope, type McpOverrides } from "@/features/mcp-scope";
import { CopyPromptLink, LinkedDraftNote, showLinkDraft } from "@/features/prompt-links";
import { ReadAloudDock, renderReadAloud } from "@/features/read-aloud";
import { ChatIssues } from "@/features/issues";
import { useBalance } from "@/features/billing";
import { useLastCliUsage } from "@/features/local-usage";
import { I18N_KEY } from "@/shared/lib/i18n";
import { isColorTheme } from "@/shared/lib/color-theme";
import { EngineVisual, ProjectActionsMenu, openPaneTab, paneTabAction, requestSetupLaunch, runInTerminal, setTerminalAccounts, usePictureTheme } from "@/features/artifacts";
import {
  openSubagents,
  runningTasks,
  publishSubagents,
  stableShellLister,
  worksInBackground,
  unpublishSubagents,
  type SubagentsSource,
} from "@/features/artifacts/tabs/subagents-tab";
import { useTakesSideChats } from "@/features/artifacts/tabs/side-chats-tab";
import { isLocale } from "@/shared/lib/locale";
import { useLocale } from "@/shared/providers/locale-provider";
import { useColorTheme } from "@/shared/providers/theme-provider";

import { useChatEnvironment } from "../hooks/use-chat-environment";
import { isMarkedUnread, useConversationStore } from "../hooks/use-conversation-store";
import { useFork } from "../hooks/use-fork";
import { useRewind } from "../hooks/use-rewind";
import { useWorktreeError } from "../hooks/use-worktree-error";
import { useWorktreeQuestion } from "../hooks/use-worktree-question";
import { AUTO, useStartComputer } from "../hooks/use-start-computer";
import { settledWorkspace, useWorktreeSetup } from "../hooks/use-worktree-setup";
import { composeTurn } from "../hooks/compose-turn";
import { useChatMedia } from "../hooks/use-chat-media";
import { useInputFiles } from "../hooks/use-input-files";
import { LOCAL_OWNER, useComposerDrafts, type ComposerDrafts } from "../hooks/use-composer-drafts";
import { useFolderFiles } from "../hooks/use-folder-files";
import { useDraftStash } from "../hooks/use-draft-stash";
import { useKeptMedia } from "../hooks/use-kept-media";
import { useKeptQueue } from "../hooks/use-kept-queue";
import { freeChatMediaUrls, resolveChatMediaUrl } from "../lib/chat-media";
import { cliCommands, commandsWhileOpening, type CliCommandTexts } from "../lib/cli-commands";
import { isCodeRun } from "../lib/code-run";
import {
  autoReviewAvailable,
  savedKeyOf,
  spentKeysAfterTurn,
  type SpentKeys,
} from "../lib/auto-review";
import { latestCompactionIndex } from "../lib/compaction";
import { engineFiles, PERMISSION_MODES } from "../lib/engine-turn-input";
import { idleCompactAt } from "../lib/idle-compact";
import { rollbackRefused } from "../lib/edit-turn";
import { chatNeedsUser, expandOnAttention } from "../lib/float-attention";
import { ownTurnsFrom } from "../lib/fork";
import { isGuestChat, watchGuestChats } from "../lib/guest-chats";
import { modelChanges } from "../lib/model-changes";
import { adoptPaneTabs } from "../lib/pane-tabs-api";
import { railItemsOf } from "../lib/rail-items";
import { sessionStats } from "../lib/session-stats";
import { stableSubagentLister, subagentChildren } from "../lib/subagent-calls";
import { listTurn } from "../lib/todo-view";
import { noticeRecovered, noticesBeforeCalls } from "../lib/notice-order";
import { CHAT_DELETED } from "../lib/pending-tool-calls";
import { advanceInput, carriesPicks, userInputAnswers, withCustomAnswer, withLatePicks } from "../lib/user-input";
import { useIdleCompact } from "../hooks/use-idle-compact";
import { useToolNames } from "../hooks/use-tool-names";
import { toolStepLabel } from "../lib/tool-meta";
import type { CompactBlock, ContextCompactControls } from "./ChatContextPopover";
import { ChatContextUsage } from "./ChatContextUsage";
import { IdleCompactChip } from "./IdleCompactChip";
import { QueuedComments } from "./QueuedComments";
import { FOLDER_PICKED_EVENT } from "./FolderRequestCard";
import { EngineQueue } from "./EngineQueue";
import { EngineResumeNote } from "./EngineResumeNote";
import { CliVersionNote } from "./CliVersionNote";
import { FallbackModelNote } from "./FallbackModelNote";
import { ForceStopNote } from "./ForceStopNote";
import { CloudCostNotice } from "./CloudCostNotice";
import { PullRequestFollowUps } from "./PullRequestFollowUps";
import { WorkspaceChanges } from "./WorkspaceChangesCard";
import { ChatBranchPicker } from "./ChatBranchPicker";
import { ADD_TO_CHAT_EVENT } from "@/shared/lib/file-tabs";
import { ComputerChip } from "./ComputerChip";
import { WorkspaceChip } from "./WorkspaceChip";
import {
  parseWorkspace,
  withExtras,
  workspaceFolder,
  type ChatWorkspace,
} from "../lib/chat-workspace";
import { previousWorktree, withWorktreeDefaults } from "../lib/worktrees";
import { CompactionHold, CompactionMarker, CompactionStatus } from "./CompactionRow";
import { ChatGreeting } from "./ChatGreeting";
import { useLinkedAccount } from "@/shared/hooks/use-linked-account";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { SessionStatsCard, useSessionCard } from "./SessionStatsCard";
import { HooksCard } from "./HooksCard";
import { HotkeysCard } from "./HotkeysCard";
import {
  SCHEDULE_RUNNING_CODE,
  useGeneralistAgent,
  type SavedMessages,
  type SessionEventContext,
  type UseGeneralistAgentArgs,
} from "../hooks/use-generalist-agent";
import { useGeneralistPanelState } from "../hooks/use-panel-state";
import { CHAT_PATH, newChatHref, useChatDeepLinks } from "../hooks/use-chat-deep-links";
import { useNewChatModel } from "../hooks/use-new-chat-model";
import { useLoadingChat } from "../hooks/use-loading-chat";
import { usePopOut } from "../hooks/use-pop-out";
import {
  useFollowStartSteps,
  useOneReadAtATime,
  useReloadOnServerTurn,
  useResyncOnTurnEnd,
  useSeenOnLeave,
} from "../hooks/use-seen-on-leave";
import {
  CONVERSATION_DELETED_EVENT,
  isHostedConversation,
  loadConversation as loadSavedChat,
  type ConversationDetail,
  type ForkSource,
} from "../lib/conversation-api";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { useChatMode } from "../hooks/use-chat-mode";
import { useModeLimits } from "../hooks/use-mode-limits";
import { useComposerKeys } from "../hooks/use-composer-keys";
import { useLinkedChats } from "../hooks/use-linked-chats";
import { useOpenPanels } from "../hooks/use-open-panels";
import { availableChatModes, CHAT_MODE_HUE, effectiveChatMode, supportedChatMode } from "@/shared/lib/chat-mode";
import { extractWizardPatch, useWizardStateOptional } from "../hooks/use-wizard-state";
import {
  FORM_TOOLS,
  SCREEN_MOVE_TOOLS,
  SCREEN_KICKOFF,
  SETUP_CHAT_KEY,
  adoptedSetupChatId,
  autoFeedbackAction,
  backRequest,
  decodeSetupChat,
  encodeSetupChat,
  handedOverSetupChat,
  hideKickoffs,
  isSavedSetupChat,
  keepHiddenTurns,
  legacySetupChatId,
  newSetupChatId,
  newSetupChatStart,
  opensSetup,
  opensWithKickoff,
  parseScreenNav,
  reachedReturnScreen,
  setupChatGone,
  setupChatLedger,
  setupChatUnchanged,
  setupTurnFollows,
  storedKickedScreens,
  trackAutoTurn,
  trackKickoffTurn,
  unansweredTurn,
  type AutoTurn,
  type KickoffTurn,
  type SetupChat,
} from "../lib/screen-agent";
import { messageEdits } from "../lib/turn-edits";
import { isArtifactTool, isImageGeneration } from "../lib/tool-meta";
import { replacedArtifactCalls } from "./ArtifactCard";
import { isSetupCardCall } from "../lib/tool-results";
import {
  isWizardWrite,
  isWizardWriteStep,
  liveValues,
  mergedPatch,
  writingFields,
} from "../lib/wizard-write";
import {
  ASK_USER_TOOL,
  DECLINED_ANSWER,
  answeredQuestion,
  answersMessage,
  askedQuestions,
  emptyAnswers,
  withAnswersSoFar,
} from "../lib/ask-user";
import type { ProviderNotice, ToolEndPayload, WizardState } from "../lib/types";
import { stageDatasetForAgent } from "@/shared/lib/api";
import { DATASET_UPLOAD_EXTENSIONS } from "@/shared/lib/parse-dataset";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { useSameData } from "@/shared/lib/same-data";

import { ApprovalCard } from "./ApprovalCard";
import { SideChatsHost, askSideChat, draftSideChat } from "./SideChatsHost";
import { ComputerAccessCards, ComputerUseBar, useChatComputer } from "./ComputerUse";
import { GuestStrip } from "./GuestStrip";
import { ScheduleStrip } from "./ScheduleStrip";
import { TodoProgressPanel } from "./TodoProgressPanel";
import {
  CliTurnParts,
  hasCliTurnParts,
  GoalLine,
  NoticeRow,
  RunPlanButton,
} from "./CliTurnParts";
import { StartSteps } from "./StartSteps";
import { UploadProgress } from "./UploadProgress";
import { UserInputCard } from "./UserInputCard";
import {
  DatasetUploadCard,
  useComposerDatasetAttach,
  useDatasetDraft,
  useSendAfterRender,
  type ConfirmedDataset,
} from "./DatasetUploadCard";
import { EditedFilesCard } from "./EditedFilesCard";
import { LibraryDatasetCard, type ConfirmedLibraryDataset } from "./LibraryDatasetCard";
import { PresenceStrip } from "./PresenceStrip";
import { CallRow } from "./CodeRunRow";
import { ToolCallRow, formatElapsed } from "./ToolCallRow";
import { ChatSourceContext } from "./JobSummaryCard";
import { ChatModeControl } from "./ChatModeControl";
import { getToolKind, getToolRenderer } from "./tool-renderers";
import { noteText } from "./WizardNoteCard";
import { AGENT_PROMPT_EVENT, takeQueuedAgentPrompt } from "../lib/prompt-queue";
import {
  parseAgentNavigation,
  parseAppearancePatch,
  parseCustomThemePatch,
} from "../lib/settings-actions";
import { useTitleReloads } from "../lib/title-reload";

// The plan card's Markdown parser stays out of the panel's first-load chunk.
const ProposedPlanCard = React.lazy(() =>
  import("./ProposedPlanCard").then((m) => ({ default: m.ProposedPlanCard })),
);

// T3 Code's prefix for the turn that runs a proposed plan.
const PLAN_IMPLEMENTATION_PROMPT_PREFIX = "PLEASE IMPLEMENT THIS PLAN:\n";

const REQUEST_DATASET_TOOL = "request_user_dataset_datasets_request_upload_post";
const REQUEST_LIBRARY_TOOL = "request_user_dataset_from_library";
const NOTE_TOOL = "remember_for_later";

// Tools that keep their own interactive card instead of folding into the
// turn's activity line as a plain step.
const RICH_CARD_TOOLS = new Set<string>([
  REQUEST_DATASET_TOOL,
  REQUEST_LIBRARY_TOOL,
  "request_folder",
]);

// Tools whose result may carry `client_patch.custom_theme` (the app's colors).
const CUSTOM_THEME_TOOLS: ReadonlySet<string> = new Set([
  "set_app_theme",
  "write_mod",
  "set_mod_enabled",
  "delete_mod",
]);

// Submit tools whose success should mirror the manual wizard submit button:
// play the splash banner, then route to the new optimization's details.
const SUBMIT_TOOLS: ReadonlySet<string> = new Set(["submit_unified_run_optimize_post"]);
const NO_COMMENTS: readonly LineComment[] = [];

/** The words beside a CLI's commands, in the language on screen. */
function cliCommandTexts(cli: string): CliCommandTexts {
  // The isolates keep the names whole between right-to-left words.
  const refusal = (key: "agent.slash.cli.terminal_only" | "agent.slash.cli.no_control") => (command: string) =>
    formatMsg(key, { command: `\u2066/${command}\u2069`, cli: `\u2068${cli}\u2069` });
  return {
    described: {
      compact: msg("agent.slash.compact"),
      goal: msg("agent.slash.cli.goal"),
      init: msg("agent.slash.cli.init"),
      rename: msg("agent.slash.name"),
      review: msg("agent.slash.cli.review"),
    },
    screens: {
      fast: msg("agent.slash.model"),
      usage: msg("settings.tab.usage"),
      mcp: msg("connectors.mcp.heading"),
      plan: msg("agent.slash.plan"),
      changes: msg("agent.slash.changes"),
      background: msg("agent.background.tab"),
      terminal: msg("settings.terminal.title"),
      theme: msg("settings.account.theme.title"),
      sound: msg("settings.tab.notifications"),
      providers: msg("settings.tab.providers"),
      voice: msg("agent.composer.record"),
      folder: msg("agent.slash.folder"),
      hooks: msg("agent.slash.hooks"),
      stop_terminals: msg("agent.slash.stop_terminals"),
      delete: msg("agent.slash.delete"),
    },
    instead: {
      permissions: msg("agent.slash.cli.permissions"),
      attach: msg("agent.slash.cli.attach"),
      rewind: msg("agent.slash.cli.rewind"),
    },
    terminalOnly: refusal("agent.slash.cli.terminal_only"),
    noControl: refusal("agent.slash.cli.no_control"),
  };
}

/**
 * Cut a slash-menu row label at 80 code points, so a surrogate pair is never
 * split. Typed text longer than the cut matches no row; the user picks it from the menu.
 */
function cutLabel(text: string): string {
  const chars = Array.from(text);
  return chars.length > 80 ? `${chars.slice(0, 80).join("")}…` : text;
}

/** Whether a composer file is read into dataset rows before it becomes a file card. */
function isDatasetFile(file: File): boolean {
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
  return (DATASET_UPLOAD_EXTENSIONS as readonly string[]).includes(ext);
}

/**
 * Pull the new optimization's id out of a submit tool result. The backend's
 * ``OptimizationSubmissionResponse`` carries ``optimization_id``; results may
 * arrive raw or nested under ``result``, and ``id`` is accepted as a defensive
 * fallback for any reshaped payload.
 */
function extractOptimizationId(result: unknown): string | null {
  if (!result || typeof result !== "object") return null;
  const top = result as Record<string, unknown>;
  const inner =
    top.result && typeof top.result === "object" ? (top.result as Record<string, unknown>) : top;
  const candidate = inner.optimization_id ?? inner.id;
  return typeof candidate === "string" && candidate.length > 0 ? candidate : null;
}

const renderCompaction = (entry: ChatCompaction) => <CompactionMarker entry={entry} />;

/** What the chat of a background start runs in. */
interface BackgroundStart {
  workspace: ChatWorkspace | null;
  environment: string | null;
}

interface GeneralistPanelProps {
  /** Optional wizard-state override. Defaults to the shared context. */
  wizardState?: WizardState;
}

/**
 * The generalist agent's chat. It renders only into the dock a surface
 * registers: the full-screen /chat page or the wizard's Auto pane.
 * Mounted once in the app shell so the thread and its streams survive route changes.
 */
export function GeneralistPanel({ wizardState }: GeneralistPanelProps = {}) {
  const { panelDock, reportChats, reportWorkspace } = useGeneralistPanelState();
  // The chat on view. Set below, where the agent is known: a policy can give an old chat another mode than a new one.
  const [modeChat, setModeChat] = React.useState<string | null>(null);
  // Its folder. A project can have a mode of its own.
  const [modeFolder, setModeFolder] = React.useState<string | null>(null);
  const {
    mode: savedMode,
    setMode: setTrustMode,
    allowed: allowedModes,
    policy: modePolicy,
    pending: modePending,
    ofProject: projectMode,
  } = useChatMode(modeChat, modeFolder);
  // Set below, where the model is known. The saved pick stays, so Auto comes back with its review.
  const [autoReview, setAutoReview] = React.useState(true);
  const { updatePrefs } = useUserPrefs();
  const dir = getActiveDir();

  const wizardCtx = useWizardStateOptional();
  const effectiveWizard: WizardState = (() => {
    const base = wizardCtx?.state ?? {};
    const merged = wizardState ? { ...base, ...wizardState } : base;
    const screen = wizardCtx?.wizardScreen;
    if (screen == null) return merged;
    const issue = wizardCtx?.screenIssue;
    const back = wizardCtx?.returnScreen;
    const next = wizardCtx?.nextScreen;
    return {
      ...merged,
      wizard_screen: screen,
      ...(issue ? { screen_issue: issue } : {}),
      ...(back ? { return_screen: back } : {}),
      ...(next ? { next_screen: next } : {}),
      ...(wizardCtx?.wizardInPane ? { setup_tab: true } : {}),
    };
  })();
  // The setup has one agent and one chat, which lives as long as the draft:
  // a reload or a return to a left setup brings it back, and submitting or
  // starting a new setup drops it from the setup. The server saves it like
  // any other chat, the run it starts keeps it, and the tab's copy finds it
  // again.
  // Each screen the wizard reaches gives the agent a turn of its own; an
  // agent's Back leaves the earlier screen its request.
  // Only the /submit wizard has a setup chat. A chat's Setup tab shows the
  // wizard of the chat on view, so its screens must not swap the chat (SKY-1160).
  const inSetup = (wizardCtx?.wizardScreen ?? null) !== null;
  const shownScreen = wizardCtx?.wizardInPane ? null : (wizardCtx?.wizardScreen ?? null);
  const setupChat = shownScreen !== null;
  const chatFloat = wizardCtx?.chatFloat ?? null;
  const setupChatRef = React.useRef<string | null>(null);
  // The chat whose agent opened the setup: the wizard keeps it as the setup chat (SKY-631).
  const setupHandoffRef = React.useRef<{ id: string | null } | null>(null);
  const pathname = usePathname();
  const pathnameRef = React.useRef(pathname);
  React.useEffect(() => {
    pathnameRef.current = pathname;
  }, [pathname]);
  // A user who leaves /submit before the wizard mounts (the draft dialog) drops
  // the mark, so a setup opened by hand later starts its own chat.
  React.useEffect(() => {
    if (!opensSetup(pathname ?? "")) setupHandoffRef.current = null;
  }, [pathname]);
  const setupMessagesRef = React.useRef<AgentMessage[]>([]);
  const screenOpeningRef = React.useRef<string | null>(null);
  const shownScreenRef = React.useRef<string | null>(null);
  // The screen a wizard frame shows. A closed Setup tab's screen scopes the
  // agent, but it gets no kickoff or move turn: the user cannot see it.
  const framedScreen = wizardCtx?.wizardFramed ? (wizardCtx.wizardScreen ?? null) : null;
  // The Setup tab's screen. Only the agent's own move there sends it a turn:
  // a user who moves the tab's wizard has not asked the agent for anything.
  const paneScreen = wizardCtx?.wizardInPane ? framedScreen : null;
  const paneScreenRef = React.useRef(paneScreen);
  const paneMoveRef = React.useRef<{ to: string | null } | null>(null);
  // The chat whose agent just opened its Setup tab with start_optimization. That
  // turn writes no field, so the first screen gets a kickoff turn of its own.
  const setupStartRef = React.useRef<string | null>(null);
  const kickedScreensRef = React.useRef(new Set<string>());
  // Counts each setup chat opening, so a late server load can tell it is stale.
  const setupRunRef = React.useRef(0);
  // A kickoff turn counts as done for the tab's copy only once it finished,
  // so a reload in the middle of it runs it again.
  const kickoffTurnRef = React.useRef<KickoffTurn | null>(null);
  const [kickoffScreen, setKickoffScreen] = React.useState<string | null>(null);
  // The copy keeps each write's before-state, so a reload still shows what each turn edited.
  const writeBeforeRef = React.useRef(wizardCtx?.writeBefore ?? {});
  React.useEffect(() => {
    writeBeforeRef.current = wizardCtx?.writeBefore ?? {};
  }, [wizardCtx?.writeBefore]);
  const restoreWriteBefore = wizardCtx?.restoreWriteBefore;
  const keepSetupChat = React.useCallback((id: string | null) => {
    setupChatRef.current = id;
    try {
      if (id) {
        const messages = setupMessagesRef.current;
        const chat = {
          id,
          kicked: storedKickedScreens(kickedScreensRef.current, kickoffTurnRef.current),
          messages,
          ledger: setupChatLedger(messages, writeBeforeRef.current),
        };
        try {
          window.sessionStorage.setItem(SETUP_CHAT_KEY, encodeSetupChat(chat));
        } catch {
          // Storage full: the screens already started still count after a
          // reload, even though the messages do not fit.
          window.sessionStorage.setItem(
            SETUP_CHAT_KEY,
            encodeSetupChat({ id, kicked: chat.kicked, messages: [] }),
          );
        }
      } else window.sessionStorage.removeItem(SETUP_CHAT_KEY);
    } catch {
      // Storage full or blocked: a reload then starts the setup's chat fresh,
      // not from an older copy.
      try {
        window.sessionStorage.removeItem(SETUP_CHAT_KEY);
      } catch {}
    }
  }, []);

  // Agent-submit splash: a successful submit tool plays the same full-screen
  // banner the manual wizard button shows, then routes to the new job's
  // details. The panel is mounted in the app shell (survives route changes),
  // so it owns this overlay regardless of which page the agent submitted from.
  const router = useRouter();
  const searchParams = useSearchParams();
  const { data: session } = useSession();
  const account = sessionIdentity(session) || null;
  // The Mac app's session user is a placeholder; the person is the linked hosted account.
  const linkedAccount = useLinkedAccount();
  const [submitSplash, setSubmitSplash] = React.useState(false);
  const splashTimersRef = React.useRef<Array<ReturnType<typeof setTimeout>>>([]);
  React.useEffect(() => () => splashTimersRef.current.forEach(clearTimeout), []);

  const startSubmitSplash = React.useCallback(
    (optimizationId: string, conversationId: string | null) => {
      setSubmitSplash(true);
      // The run started: a wizard that shows this chat deletes its server
      // draft, else the root does.
      window.dispatchEvent(
        new CustomEvent(SETUP_SUBMITTED_EVENT, { detail: { account, conversationId } }),
      );
      // Drop the replay cache now so a later /submit visit can't re-stage the
      // just-submitted dataset (the backend evicts it on submit anyway).
      try {
        window.sessionStorage.removeItem("wizard:staged-dataset");
      } catch {
        // sessionStorage can be unavailable under private-mode policy.
      }
      const routeTimer = setTimeout(() => {
        router.push(`/optimizations/${optimizationId}`);
        const liftTimer = setTimeout(() => {
          // Lift the splash once the details route has had a beat to paint
          // underneath it, mirroring how the wizard's splash unmounts on nav.
          setSubmitSplash(false);
          // Reset the shared wizard state *after* navigation has unmounted any
          // mounted /submit form, so the wizard's outgoing sync effects can't
          // immediately re-push the stale values back into the context.
          wizardCtx?.reset();
        }, 600);
        splashTimersRef.current.push(liftTimer);
      }, SUBMIT_SPLASH_HOLD_MS);
      splashTimersRef.current.push(routeTimer);
    },
    [account, router, wizardCtx],
  );

  const { openTo: openSettingsTo, setOpen: setSettingsOpen } = useSettingsActions();
  const { setTheme, setCustomTheme } = useColorTheme();
  const { locale, setLocale } = useLocale();

  // The form's state as of the last write, so a write's card shows what each
  // field held when it landed rather than when the turn began.
  const liveStateRef = React.useRef<Record<string, unknown>>({ ...wizardCtx?.state });
  React.useEffect(() => {
    liveStateRef.current = { ...wizardCtx?.state };
  }, [wizardCtx?.state]);

  // Set after the store exists; the tool handler below runs before that line.
  const environmentChangedRef = React.useRef<(id: string, workspace: ChatWorkspace | null) => void>(
    () => {},
  );
  const handleToolEnd = React.useCallback(
    (ev: ToolEndPayload, ctx: SessionEventContext) => {
      // A connector or a CLI can give its tool any name and its result any field, so only Skynet's own tools act here.
      if (!ev.own) return;
      // Background chats keep streaming, but only the chat on screen may drive
      // panel-level side effects: preference patches, the submit splash (which
      // navigates!), and shared-wizard writes. The dashboards still refresh on
      // background mutations via the hook-level "optimizations-changed" event.
      if (ev.status === "ok" && ev.tool === "set_environment") {
        // The server already saved the agent's change; the chip only shows it.
        const result = ev.result as { workspace?: unknown } | null;
        if (ctx.conversationId && result && "workspace" in result) {
          environmentChangedRef.current(ctx.conversationId, parseWorkspace(result.workspace));
        }
      }
      // A mod saved turned off changes no color, so the open Mods tab needs its own signal.
      // The account already holds the new colors, so a chat in the background applies them too.
      if (ev.status === "ok" && CUSTOM_THEME_TOOLS.has(ev.tool)) {
        reloadMods();
        const custom = parseCustomThemePatch(ev.result);
        if (custom !== undefined) setCustomTheme(custom);
      }
      if (!ctx.isActive) return;
      // Live events only: a history replay does not reach this handler, so it opens no tabs.
      const tabAction = paneTabAction(ev.tool, ev.status, ev.result, ctx.isActive);
      if (tabAction?.type === "open") openPaneTab(tabAction.tab);
      else if (tabAction?.type === "launch") requestSetupLaunch();
      if (ev.status === "ok" && ev.tool === "update_user_preferences") {
        const patch = parseAgentPreferencePatch(ev.result);
        if (Object.keys(patch).length > 0) updatePrefs(patch);
      }
      if (ev.status === "ok" && ev.tool === "change_setting") {
        const { theme, locale } = parseAppearancePatch(ev.result);
        if (isColorTheme(theme)) setTheme(theme);
        if (isLocale(locale)) setLocale(locale);
      }
      if (ev.status === "ok" && ev.tool === "open_page") {
        const nav = parseAgentNavigation(ev.result);
        if (nav?.kind === "settings" && Object.hasOwn(SETTINGS_TABS, nav.tab))
          openSettingsTo(nav.tab);
        else if (nav?.kind === "route") {
          // A chat's Setup tab is not the /submit setup, so its chat still hands over.
          if ((wizardCtx?.wizardInPane || !wizardCtx?.wizardScreen) && opensSetup(nav.path)) {
            setupHandoffRef.current = { id: ctx.conversationId };
          }
          router.push(nav.path);
        }
      }
      if (ev.status === "ok" && SUBMIT_TOOLS.has(ev.tool)) {
        const optimizationId = extractOptimizationId(ev.result);
        if (optimizationId) startSubmitSplash(optimizationId, ctx.conversationId);
      }
      if (!wizardCtx) return;
      // A start writes the chat's draft on the server and sends no field, so the wizard reads it (SKY-1164).
      if (tabAction?.type === "open" && ev.tool === "start_optimization") {
        wizardCtx.noteSetupStart();
        setupStartRef.current = ctx.conversationId;
      }
      const patch = ev.status === "ok" && FORM_TOOLS.has(ev.tool) ? extractWizardPatch(ev.result) : {};
      if (Object.keys(patch).length > 0) {
        // Every write, not only the form's own tool: the workspace tools' files
        // need their before-state for the "Edited N files" card.
        wizardCtx.noteWriteBefore(ev.id, liveValues(liveStateRef.current, Object.keys(patch)));
        wizardCtx.applyAgentPatch(patch);
        liveStateRef.current = {
          ...liveStateRef.current,
          ...mergedPatch(liveStateRef.current, patch),
        };
      }
      const nav = ev.status === "ok" && SCREEN_MOVE_TOOLS.has(ev.tool) ? parseScreenNav(ev.result) : null;
      if (nav) {
        screenOpeningRef.current = nav.action === "back" && nav.request ? nav.request : null;
        if (wizardCtx.wizardInPane) {
          // Only a back names the screen for sure: a continue's ``to`` is a
          // turn-start guess, and a jump can fall back to a plain continue.
          paneMoveRef.current = { to: nav.action === "back" ? nav.screen : null };
        }
        wizardCtx.navigateScreen(nav);
      }
    },
    [
      updatePrefs,
      wizardCtx,
      startSubmitSplash,
      setTheme,
      setCustomTheme,
      setLocale,
      openSettingsTo,
      router,
    ],
  );

  const store = useConversationStore({ enabled: panelDock !== null, poll: true });
  const reloadTitleLater = useTitleReloads(store.reloadTitle);
  // A new chat keeps its repository or folder here until its first turn creates it.
  const [draftWorkspace, setDraftWorkspace] = React.useState<ChatWorkspace | null>(null);
  const { setup: worktreeSetup, refresh: refreshWorktrees } = useWorktreeSetup(
    isLocalMode() && !setupChat && draftWorkspace?.provider === "local"
      ? draftWorkspace.path
      : null,
  );
  // Derived, not stored: a default that loads late must not replace the user's choice.
  const newChatWorkspace = React.useMemo(
    () => withWorktreeDefaults(draftWorkspace, worktreeSetup),
    [draftWorkspace, worktreeSetup],
  );
  const draftWorkspaceRef = React.useRef(newChatWorkspace);
  React.useEffect(() => {
    draftWorkspaceRef.current = newChatWorkspace;
  }, [newChatWorkspace]);
  // The binding of a chat whose list row does not have it yet (a new chat, or one opened by link).
  const [workspaceOverride, setWorkspaceOverride] = React.useState<{
    id: string;
    workspace: ChatWorkspace | null;
  } | null>(null);
  React.useEffect(() => {
    environmentChangedRef.current = (id, chosen) => {
      // The agent chose the chat's own repository; the added ones stay.
      const row = store.conversations.find((c) => c.id === id);
      const workspace = withExtras(chosen, row?.workspace?.extras);
      store.noteWorkspace(id, workspace);
      setWorkspaceOverride({ id, workspace });
    };
  });
  const environment = useChatEnvironment({
    conversations: store.conversations,
    save: store.setEnvironment,
  });
  const { adopt: adoptEnvironment, remember: rememberEnvironment, reset: resetEnvironment } = environment;

  // The first turns that started in the background, by session key, with what their chats run in.
  const backgroundStartsRef = React.useRef(
    new Map<string, BackgroundStart>(),
  );

  const shownChatRef = React.useRef<string | null>(null);
  // The drafts follow the agent's chat, so the agent's callbacks reach them through a ref.
  const draftOpsRef = React.useRef<ComposerDrafts | null>(null);
  const handleConversationMeta = React.useCallback(
    (id: string, title: string, ctx: SessionEventContext, updatedAt?: string) => {
      store.upsertFromMeta(id, title, updatedAt);
      draftOpsRef.current?.adoptChat(ctx.sessionKey, id);
      const adopted = adoptedSetupChatId(setupChatRef.current, id, ctx.isActive);
      if (adopted) keepSetupChat(adopted);
      const started = backgroundStartsRef.current.get(ctx.sessionKey);
      backgroundStartsRef.current.delete(ctx.sessionKey);
      if (!ctx.isActive) {
        if (started) {
          store.noteWorkspace(id, started.workspace);
          rememberEnvironment(id, started.environment);
        }
        return;
      }
      // A blank chat on screen became this chat, so the pane keeps the tabs it opened (SKY-1150).
      if (shownChatRef.current === null) adoptPaneTabs(id);
      store.setActiveId(id);
      // The first turn sent the draft binding, and the server saved it with the new chat.
      if (draftWorkspaceRef.current) {
        setWorkspaceOverride({ id, workspace: draftWorkspaceRef.current });
        setDraftWorkspace(null);
      }
      adoptEnvironment(id);
      // The user is actively in this conversation — every new turn is "seen"
      // by definition. Without this, the row would render as unread the
      // moment the server bumps its updated_at.
      store.markSeen(id);
    },
    [store, keepSetupChat, adoptEnvironment, rememberEnvironment],
  );

  // Chats whose turn followed one that the server ran by itself, so the chat on view may lack its reply.
  const missedRepliesRef = React.useRef(new Set<string>());
  const noteMissedReply = React.useCallback((id: string) => {
    missedRepliesRef.current.add(id);
  }, []);

  // The saved keys whose budget is used up. They serve every chat, so a chat change keeps the marks.
  const [spentKeys, setSpentKeys] = React.useState<SpentKeys>(() => new Map());
  // A turn can start before the last end renders, so it reads the marks here.
  const spentKeysRef = React.useRef(spentKeys);
  const markSpentKeys = React.useCallback((next: SpentKeys) => {
    spentKeysRef.current = next;
    setSpentKeys(next);
  }, []);
  const turnKeyRef = React.useRef<string | null>(null);
  const keyChangesRef = React.useRef(0);
  React.useEffect(
    () =>
      onByokModelCatalogChange(() => {
        keyChangesRef.current += 1;
        markSpentKeys(new Map());
      }),
    [markSpentKeys],
  );
  // Any chat can start a turn, so on the Mac the key comes from the turn's own side, not from the menu.
  const trackTurnKey = React.useCallback<NonNullable<UseGeneralistAgentArgs["onTurnStart"]>>(
    (source, model) => {
      const web = source === "hosted";
      const atStart = spentKeysRef.current;
      const changes = keyChangesRef.current;
      const key = isLocalMode()
        ? localTurnRow(model, web).then((row) => savedKeyOf(row, web ? "web" : "local"))
        : Promise.resolve(turnKeyRef.current);
      return (code) =>
        void key.then((ranOn) => {
          // The turn ran on a key that the user replaced or removed since then.
          if (changes !== keyChangesRef.current) return;
          markSpentKeys(spentKeysAfterTurn(spentKeysRef.current, ranOn, code, atStart));
        });
    },
    [markSpentKeys],
  );

  // The accounts load below from the chat of this hook, so its events read them through a ref.
  const accountRowsRef = React.useRef<typeof chatAccounts.data>(null);
  const mcpDraft = React.useRef<McpOverrides>({});
  const rollsBackRef = React.useRef<boolean | undefined>(undefined);
  const agent = useGeneralistAgent({
    wizardState: effectiveWizard,
    trustMode: modePending ? "supervised" : effectiveChatMode(savedMode, autoReview),
    workspace: setupChat ? null : newChatWorkspace,
    environmentId: setupChat ? null : environment.draft,
    mcpServers: mcpDraft,
    rollsBack: rollsBackRef,
    onToolEnd: handleToolEnd,
    onConversationMeta: handleConversationMeta,
    onAfterWake: noteMissedReply,
    onConversationTitle: store.applyTitle,
    onConversationTitleMissed: reloadTitleLater,
    onTurnStart: trackTurnKey,
    onAccountSwitched: ({ provider, to }) => {
      const cli = runCliLabel(provider);
      const name = turnAccountName(accountRowsRef.current, { provider, id: to });
      toast.error(
        name
          ? formatMsg("cli_accounts.switched", { cli, name })
          : formatMsg("cli_accounts.switched_unknown", { cli }),
        { position: "top-center" },
      );
    },
  });
  if (modeChat !== agent.conversationId) setModeChat(agent.conversationId);
  // Declared before the screen effect: a setup chat's server load reads it.
  const liveChatRef = React.useRef({
    id: agent.conversationId,
    messages: agent.messages,
    busy: false,
    // The account picks of the chat, and what a chat that replaces it must keep.
    picks: agent.cliAccounts,
    accounts: agent.cliAccounts,
  });
  const streaming = agent.status === "streaming";
  const asked = React.useMemo(() => askedQuestions(agent.messages), [agent.messages]);
  // The answers belong to the questions on view; new questions, or another
  // chat, start empty. The composer reads them too, to send them with its text.
  const askedKey = asked ? `${agent.conversationId}:${agent.messages.length}` : null;
  const [askState, setAskState] = React.useState<{ key: string | null; answers: AskAnswer[] }>({
    key: null,
    answers: [],
  });
  const askCount = asked?.questions.length ?? 0;
  const askAnswers = React.useMemo(
    () => (askState.key === askedKey ? askState.answers : emptyAnswers(askCount)),
    [askState, askedKey, askCount],
  );
  const computer = useChatComputer(agent.conversationId);
  // A minimized floating chat hides its thread, so a turn that ends in an
  // error, a question or an approval request opens it again.
  const needsUser = chatNeedsUser({
    error: agent.error,
    approvals: agent.pendingApprovals.length + computer.pending.length,
    inputs: agent.pendingInputs.length + (streaming ? 0 : agent.lateInputs.length),
    asked: !!asked,
    streaming,
  });
  const neededUser = React.useRef(needsUser);
  React.useEffect(() => {
    expandOnAttention(neededUser.current, needsUser, chatFloat);
    neededUser.current = needsUser;
  }, [needsUser, chatFloat]);
  // Each conversation on view gets fresh turn components, so one chat's
  // timers and "already shown" text never carry into another. A new chat
  // getting its id from its first turn is still the same chat.
  const [chatView, setChatView] = React.useState({ id: agent.conversationId, key: 0 });
  if (chatView.id !== agent.conversationId) {
    const sameChat = chatView.id === null && streaming;
    setChatView({ id: agent.conversationId, key: sameChat ? chatView.key : chatView.key + 1 });
  }
  const errorIsNew = useErrorIsNew(chatView.key, agent.error);
  // A layout effect, so the old chat's files are freed before the new chat's tiles fetch theirs.
  React.useLayoutEffect(() => freeChatMediaUrls, [chatView.key]);
  // Any conversation still streaming or waiting its turn keeps the user's
  // notification pending; it fires once they have all settled.
  useCompletionNotification(
    streaming || agent.status === "queued" || agent.backgroundBusyCount > 0,
    () => msg(agent.status === "error" ? "notify.agent.failed" : "notify.agent.replied"),
  );
  const waitingRequests = React.useMemo(
    () => [...agent.waitingRequests, ...computer.pending.map(({ id }) => ({ id, shown: true }))],
    [agent.waitingRequests, computer.pending],
  );
  useRequestNotification(waitingRequests, () => msg("notify.agent.waiting"));
  // A queued turn locks the composer like a streaming one — its stop button
  // cancels the queued run before it ever reaches the server.
  const activeBusy = streaming || agent.status === "queued";

  // These two reads give the chat only to the newest pick, so a late answer opens nothing.
  const {
    loadingChat,
    loadSubject,
    loadBegan,
    loadOpened,
    asPick,
    getConversation,
    loadConversation,
    dropLoad,
  } = useLoadingChat(setupChat, loadSavedChat, draftOpsRef);
  const loadWait = useWait({
    key: "chat-open",
    // Only a chat on view waits: the user does not see a load without a dock.
    active: loadingChat !== null && panelDock !== null,
    subject: loadSubject,
    startedAt: loadBegan,
    failed: !loadOpened,
    skeletonFirst: true,
  });
  // The link names the chat before the load starts, and the thread must not greet the user in between.
  const linkedChat = !setupChat && pathname === CHAT_PATH ? searchParams.get("chat") : null;
  // Until a picked chat answers, `agent` is still the chat before it. Its thread and its composer
  // must not show under the new chat's name: a message sent then would go to the old chat.
  // A rewind to the first message leaves the open chat with no messages, and it is still open.
  const openingChat =
    loadingChat !== null ||
    (linkedChat !== null && agent.messages.length === 0 && agent.conversationId !== linkedChat);
  const composerRef = React.useRef<HTMLDivElement>(null);
  useEscapeStop(activeBusy && !openingChat ? agent.stop : undefined, composerRef);

  // The sources of the forks opened here. A chat's row in the history can come later, or never.
  const [forkSources, setForkSources] = React.useState<Record<string, ForkSource | null>>({});
  const noteForkSource = React.useCallback(
    (id: string, detail: Pick<ConversationDetail, "forkedFrom">) =>
      setForkSources((sources) => ({ ...sources, [id]: detail.forkedFrom ?? null })),
    [],
  );
  const handlePickConversation = React.useCallback(
    async (id: string) => {
      // A conversation with a live session (streaming, queued, or just kept
      // in memory) re-attaches instantly — its stream was never interrupted.
      // Only session-less conversations need a server round-trip.
      if (!agent.activateConversation(id)) {
        const { detail, missing, dropped } = await loadConversation(id);
        if (!detail) {
          // The user can leave the chat page during the load.
          if (dropped || pathnameRef.current !== CHAT_PATH) return;
          if (missing) toast.error(msg("agent.tool.chat_tab.error.chat_not_found"));
          // Without a network, the offline notice already says why.
          else if (navigator.onLine) toast.error(msg("sidebar.chats.open_failed"));
          return;
        }
        agent.openConversation(id, hideKickoffs(detail.messages), {
          savedAt: detail.updatedAt,
          keyPick: detail.keyPick,
          goal: detail.goal,
        });
        setWorkspaceOverride({ id, workspace: detail.workspace ?? null });
        rememberEnvironment(id, detail.environmentId ?? null);
        noteForkSource(id, detail);
      } else {
        dropLoad();
        // The server may have run a turn of the kept chat while another chat showed.
        noteMissedReply(id);
      }
      store.setActiveId(id);
      store.markSeen(id);
    },
    [agent, store, noteMissedReply, rememberEnvironment, noteForkSource, getConversation, loadConversation, dropLoad],
  );
  const openHere = React.useCallback(
    (id: string) => {
      preloadMessageMarkdown();
      asPick(() => void handlePickConversation(id));
    },
    [asPick, handlePickConversation],
  );
  const { keepsChat, keepsNew } = usePopOut({
    shownChatId: agent.conversationId ?? store.activeId,
    busyChatIds: agent.busyConversationIds,
    showBlank: () => {
      dropLoad();
      agent.newSession();
      store.setActiveId(null);
    },
    leave: agent.leaveConversation,
    pick: openHere,
    push: (href) => router.push(href),
  });
  const pickConversation = React.useCallback(
    (id: string) => {
      if (!keepsChat(id)) openHere(id);
    },
    [keepsChat, openHere],
  );

  const handleNewConversation = React.useCallback(() => {
    if (keepsNew(newChatHref(null))) return;
    dropLoad();
    agent.newSession();
    store.setActiveId(null);
    setDraftWorkspace(null);
    resetEnvironment();
  }, [agent, store, resetEnvironment, dropLoad, keepsNew]);
  const startedInBackground = React.useCallback(
    (sessionKey: string) => {
      backgroundStartsRef.current.set(sessionKey, {
        workspace: newChatWorkspace,
        environment: environment.draft,
      });
      agent.newSession();
    },
    [agent, newChatWorkspace, environment.draft],
  );
  // The notice can stay for long, so its click reads the latest functions.
  const showLostChat = React.useRef((_key: string, _started: BackgroundStart) => {});
  React.useLayoutEffect(() => {
    showLostChat.current = (sessionKey, started) => {
      dropLoad();
      if (!agent.showSession(sessionKey)) return;
      store.setActiveId(null);
      // A retry runs where the first try did, not where the next new chat was going to.
      setDraftWorkspace(started.workspace);
      environment.change(null, started.environment);
    };
  });
  // Such a chat is in no list, so the notice is the only way back to its message.
  const showLostStart = React.useEffectEvent((sessionKey: string) => {
    const started = backgroundStartsRef.current.get(sessionKey);
    if (!started) return;
    backgroundStartsRef.current.delete(sessionKey);
    toast.error(msg("agent.background_start.failed"), {
      autoClose: false,
      onClick: () => showLostChat.current(sessionKey, started),
    });
  });
  const { lostStarts } = agent;
  React.useEffect(() => lostStarts.forEach((key) => showLostStart(key)), [lostStarts]);
  const newChatFromLink = React.useCallback(
    (workspace: ChatWorkspace | null) => {
      if (keepsNew(newChatHref(workspace))) return;
      handleNewConversation();
      setDraftWorkspace(workspace);
    },
    [handleNewConversation, keepsNew],
  );

  // ?chat=<id> is how every surface opens one chat (the sidebar's Chats view,
  // the storage page's chat rows), and ?new=1 is the sidebar's "New chat".
  const openChatLink = React.useCallback(
    (id: string) => pickConversation(id),
    [pickConversation],
  );
  const stripChatLink = React.useCallback(
    (href: string) => router.replace(href, { scroll: false }),
    [router],
  );
  useChatDeepLinks({
    pathname,
    searchParams,
    inSetup: setupChat,
    onOpen: openChatLink,
    onNew: newChatFromLink,
    replace: stripChatLink,
  });

  // The conversation id is read through a ref so a turn landing mid-switch
  // cannot re-run the screen effect for the same screen.
  const reopenedScreen = wizardCtx?.reopenedScreen ?? null;
  const reopenedScreenRef = React.useRef(reopenedScreen);
  // Declared before the screen effect, so it is current when that runs.
  React.useEffect(() => {
    reopenedScreenRef.current = reopenedScreen;
  }, [reopenedScreen]);
  const restoredSetupRef = React.useRef(wizardCtx?.restoredSetup ?? false);
  React.useEffect(() => {
    restoredSetupRef.current = wizardCtx?.restoredSetup ?? false;
  }, [wizardCtx?.restoredSetup]);
  const autoFeedback = wizardCtx?.autoFeedback ?? null;
  const autoFeedbackRef = React.useRef(autoFeedback);
  const sentFeedbackRef = React.useRef(autoFeedback?.id ?? 0);
  const autoTurnRef = React.useRef<AutoTurn | null>(null);
  React.useEffect(() => {
    autoFeedbackRef.current = autoFeedback;
  }, [autoFeedback]);
  const {
    activateConversation,
    openConversation,
    newSession,
    discardConversation,
    discardActive,
    send: sendToAgent,
  } = agent;
  const setActiveConversation = store.setActiveId;
  const removeConversation = store.remove;
  // The server has no conversation under the setup chat's id (deleted
  // elsewhere). Its messages move to a new browser id, so the next turn saves
  // a new conversation and does not fail on the old one.
  const restartSetupChat = React.useCallback(
    (messages: AgentMessage[]) => {
      setupMessagesRef.current = messages;
      keepSetupChat(newSetupChatId());
      draftOpsRef.current?.restartSetup();
      // The new chat has no record of the old chat's accounts, so they move with the messages.
      openConversation(null, messages, { moveQueue: true, cliAccounts: liveChatRef.current.accounts });
    },
    [keepSetupChat, openConversation],
  );
  // The server refuses a turn as not_found before it does any work, so the
  // new chat can send the refused turn again.
  const retryInNewSetupChat = React.useCallback(
    (messages: AgentMessage[]) => {
      const { kept, turn } = unansweredTurn(messages);
      restartSetupChat(kept);
      if (!turn) return;
      const screen = shownScreenRef.current;
      // Tracked like the first kickoff, so a reload while it runs sends it again.
      if (turn.hidden && turn.content === SCREEN_KICKOFF && screen) {
        kickoffTurnRef.current = { screen, from: kept.length, started: false };
      }
      sendToAgent(asMessage({ text: turn.content, modelParts: turn.modelParts ?? NO_PARTS }), undefined, { hidden: turn.hidden ?? false });
    },
    [restartSetupChat, sendToAgent],
  );
  // The server's copy of a reopened setup chat replaces the tab's copy only
  // while no turn changed it. A 404 restarts the chat on view, even after a
  // turn; a running turn on it fails with not_found and restarts it then.
  // Any other failure keeps the id, so a server error starts no second chat.
  const settleSetupLoad = React.useCallback(
    (
      opened: { id: string; messages: AgentMessage[] },
      load: { detail: SavedMessages | null; missing: boolean },
    ) => {
      const live = liveChatRef.current;
      if (load.detail) {
        if (setupChatUnchanged(setupChatRef.current, live, opened)) {
          openConversation(
            opened.id,
            keepHiddenTurns(hideKickoffs(load.detail.messages), opened.messages),
            {
              cliAccounts: live.picks,
              savedAt: load.detail.updatedAt,
              keyPick: load.detail.keyPick,
            },
          );
        }
      } else if (
        load.missing &&
        setupChatRef.current === opened.id &&
        live.id === opened.id &&
        !live.busy
      ) {
        restartSetupChat(live.messages);
      }
    },
    [openConversation, restartSetupChat],
  );
  // Before the first turn saves it, the setup chat has only a browser id, so
  // it is found as the chat on view: the setup's panel shows no other chat.
  const endSetupChat = React.useCallback(
    (id: string | null) => {
      if (!id) return;
      if (isSavedSetupChat(id)) discardConversation(id);
      else discardActive();
    },
    [discardConversation, discardActive],
  );
  // Open the setup's chat: a new one, or the tab's copy. A copy the server
  // saved shows at once, so a turn sent meanwhile goes to it; its kickoff
  // waits for the server's copy, which may replace it.
  const openSetupChat = React.useCallback(
    async (saved: { id: string; messages: AgentMessage[] } | null, kickoff: string | null) => {
      const run = ++setupRunRef.current;
      if (!saved || isSavedSetupChat(saved.id)) draftOpsRef.current?.dropSetup();
      if (!saved) {
        // The first turn saves the chat and gives it the server's id.
        keepSetupChat(newSetupChatId());
        newSession();
      } else if (!isSavedSetupChat(saved.id)) {
        openConversation(null, saved.messages);
      } else if (!activateConversation(saved.id)) {
        openConversation(saved.id, saved.messages);
        const load = await loadConversation(saved.id);
        // A load for a setup that closed or opened again must not touch the
        // new one. A restart to a new id during the load keeps the setup.
        if (run !== setupRunRef.current || setupChatRef.current === null) return;
        settleSetupLoad(saved, load);
      } else {
        // The server may have run a turn of the kept chat while another chat showed.
        noteMissedReply(saved.id);
      }
      // A screen change during the load set that screen's own kickoff, and a
      // return to this screen during the load already sent its kickoff.
      if (kickoff && shownScreenRef.current === kickoff && !kickedScreensRef.current.has(kickoff)) {
        setKickoffScreen(kickoff);
      }
    },
    [keepSetupChat, newSession, openConversation, activateConversation, settleSetupLoad, noteMissedReply],
  );
  React.useEffect(() => {
    const from = shownScreenRef.current;
    shownScreenRef.current = shownScreen;
    if (from === shownScreen) return;
    const opening = screenOpeningRef.current;
    screenOpeningRef.current = null;
    if (shownScreen === null) {
      // The wizard closed without a reload. Its chat ends too; a setup the
      // user left keeps a copy in its draft for a return.
      const id = setupChatRef.current;
      keepSetupChat(null);
      kickedScreensRef.current = new Set();
      kickoffTurnRef.current = null;
      sentFeedbackRef.current = autoFeedbackRef.current?.id ?? 0;
      autoTurnRef.current = null;
      endSetupChat(id);
      newSession();
      setActiveConversation(null);
      return;
    }
    if (from !== null) {
      if (opening) sendToAgent(backRequest(opening), undefined, { hidden: true });
      else if (!kickedScreensRef.current.has(shownScreen) && opensWithKickoff(shownScreen)) {
        setKickoffScreen(shownScreen);
      }
      return;
    }
    // The wizard just mounted. Gate on its restored flag rather than the
    // reopened screen: this panel's chunk loads lazily, so the wizard may
    // already have moved off that screen (clearing it) before this runs.
    let saved: SetupChat | null = null;
    try {
      const raw = window.sessionStorage.getItem(SETUP_CHAT_KEY);
      saved = decodeSetupChat(raw);
      // A much older build kept only the id of a setup chat it saved on the
      // server, and that chat goes. Setup chats this build saves stay in the
      // chat history, like other chats.
      const legacy = legacySetupChatId(raw);
      if (legacy) void removeConversation(legacy);
    } catch {
      // Blocked storage: the setup starts a new chat.
    }
    const handoff = setupHandoffRef.current;
    setupHandoffRef.current = null;
    if (!saved || !restoredSetupRef.current) {
      // A kept chat this setup does not reopen lost its draft (a cloned run
      // reloads from its source run, not the tab's draft), so it goes too.
      const handed = handedOverSetupChat(handoff, liveChatRef.current);
      if (saved && saved.id !== handed?.id) discardConversation(saved.id);
      const start = newSetupChatStart(shownScreen, reopenedScreenRef.current);
      kickedScreensRef.current = new Set(start.kicked);
      if (handed) {
        // The chat that asked for the setup goes on in it, with its turn
        // still running; the screen's kickoff waits for that turn to end.
        setupRunRef.current++;
        setupMessagesRef.current = handed.messages;
        keepSetupChat(handed.id);
        if (start.kickoff) setKickoffScreen(shownScreen);
        return;
      }
      setActiveConversation(null);
      setupMessagesRef.current = [];
      void openSetupChat(null, start.kickoff ? shownScreen : null);
      return;
    }
    setActiveConversation(null);
    const id = saved.id;
    kickedScreensRef.current = new Set(saved.kicked);
    setupMessagesRef.current = saved.messages;
    if (saved.ledger) {
      writeBeforeRef.current = { ...saved.ledger, ...writeBeforeRef.current };
      restoreWriteBefore?.(saved.ledger);
    }
    keepSetupChat(id);
    // A reload in the middle of this screen's kickoff left it out of the copy.
    const kickoff = !saved.kicked.includes(shownScreen) && opensWithKickoff(shownScreen);
    void openSetupChat({ id, messages: saved.messages }, kickoff ? shownScreen : null);
  }, [
    shownScreen,
    newSession,
    discardConversation,
    sendToAgent,
    setActiveConversation,
    removeConversation,
    keepSetupChat,
    restoreWriteBefore,
    openSetupChat,
    endSetupChat,
  ]);

  // The tab's copy of the setup chat follows each settled turn, not a turn
  // still streaming, since its text changes with every chunk.
  const agentMessages = agent.messages;
  const agentConversationId = agent.conversationId;
  // A chat on the web account must not stage rows or act on the Mac's data.
  // A new chat starts on the side picked in the header.
  const { web } = useResourceMode();
  const webChat = agentConversationId !== null ? isHostedConversation(agentConversationId) : web;
  // The text of a drawn page is in its own frame, so only the engine can look for it.
  const findEntries = React.useMemo(
    () =>
      agentConversationId && !webChat && isLocalMode()
        ? (query: string) => engineCall<readonly string[]>("threads", "find", agentConversationId, query)
        : undefined,
    [agentConversationId, webChat],
  );
  const rowWorkspace =
    agentConversationId === null
      ? undefined
      : store.conversations.find((c) => c.id === agentConversationId)?.workspace;
  const shownWorkspace =
    agentConversationId === null
      ? newChatWorkspace
      : rowWorkspace !== undefined
        ? rowWorkspace
        : workspaceOverride?.id === agentConversationId
          ? workspaceOverride.workspace
          : null;
  const shownFolder = shownWorkspace?.provider === "local" ? (shownWorkspace.path ?? null) : null;
  if (modeFolder !== shownFolder) setModeFolder(shownFolder);
  // A saved chat with no message yet can still pick its worktree.
  const savedChat = agentConversationId !== null;
  const emptyChatWorktrees = useWorktreeSetup(
    isLocalMode() &&
      !setupChat &&
      savedChat &&
      !openingChat &&
      agent.messages.length === 0 &&
      shownWorkspace?.provider === "local" &&
      !shownWorkspace.worktreePath
      ? shownWorkspace.path
      : null,
  );
  const guestChat = React.useSyncExternalStore(
    watchGuestChats,
    () => isGuestChat(agentConversationId),
    () => false,
  );
  const changeWorkspace = (workspace: ChatWorkspace | null) => {
    if (agentConversationId === null) {
      setDraftWorkspace(workspace);
      return;
    }
    // A chat stays on its computer, and the engine in Windows cannot use this folder.
    if (engineOn && workspace?.provider === "local" && wslSystem(workspace.path ?? "") !== null) {
      toast.error(msg("agent.workspace.linux_new_chat"));
      return;
    }
    const id = agentConversationId;
    const before = shownWorkspace;
    setWorkspaceOverride({ id, workspace });
    void store.setWorkspace(id, workspace).then((ok) => {
      if (!ok) setWorkspaceOverride({ id, workspace: before });
    });
  };
  const setCliAccount = agent.setCliAccount;
  const sideChats = useTakesSideChats(agentConversationId) && !webChat && !setupChat;
  const cliPicks = agent.cliAccounts;
  const localFolder = shownWorkspace?.provider === "local" ? workspaceFolder(shownWorkspace) : null;
  const chatAccounts = useChatCliAccounts({
    chat: webChat ? null : agentConversationId,
    picks: cliPicks,
    folder: localFolder,
    // A turn records the chat's account, so the list loads again when one ends.
    turn: activeBusy,
    onPick: setCliAccount,
  });
  const accountRows = chatAccounts.data;
  React.useEffect(() => {
    accountRowsRef.current = accountRows;
  }, [accountRows]);
  const carriedAccounts = chatAccounts.carried;
  // Before the Terminal tab's own effect, which can start a shell in the same commit.
  React.useLayoutEffect(() => {
    setTerminalAccounts(agentConversationId, cliPicks);
  }, [agentConversationId, cliPicks]);
  const localMenu = useLocalAgentMenuModels(
    agent.model,
    webChat,
    false,
    chatAccounts.listAccounts,
    chatAccounts.error && !chatAccounts.data ? chatAccounts.reload : undefined,
  );
  // Until the CLI models are known, the first row is not what a turn with no pick runs.
  const cliKnown = !localMenu.cliList || localMenu.cliList === "ready";
  // Not in activeBusy: that also locks the composer, which stays open during /compact.
  // It counts as busy for the live chat, so a fork that returns during it does not
  // switch away, and a 404 on a setup chat's load waits for the next turn to restart it.
  const compacting = agent.compacting?.reason === "manual";
  React.useEffect(() => {
    liveChatRef.current = {
      id: agentConversationId,
      messages: agentMessages,
      busy: activeBusy || compacting,
      picks: cliPicks,
      accounts: carriedAccounts,
    };
    kickoffTurnRef.current = trackKickoffTurn(kickoffTurnRef.current, activeBusy);
    const id = setupChatRef.current;
    if (!id || agentConversationId !== id || activeBusy) return;
    setupMessagesRef.current = agentMessages;
    keepSetupChat(id);
  }, [agentMessages, agentConversationId, activeBusy, compacting, keepSetupChat, cliPicks, carriedAccounts]);
  const agentErrorCode = agent.errorCode;
  React.useEffect(() => {
    if (setupChatGone(setupChatRef.current, agentConversationId, agentErrorCode)) {
      retryInNewSetupChat(liveChatRef.current.messages);
    }
  }, [agentConversationId, agentErrorCode, retryInNewSetupChat]);

  // A kickoff or a move mark for one chat's Setup tab must not go to the chat
  // the user opens next. It runs before the move effect, so a mark that lands
  // in the same commit as the switch is gone first.
  const inPane = wizardCtx?.wizardInPane ?? false;
  React.useEffect(() => {
    if (!inPane) return;
    setKickoffScreen(null);
    paneMoveRef.current = null;
    screenOpeningRef.current = null;
  }, [agentConversationId, inPane]);

  // In a chat's Setup tab only the agent's own move earns it a turn, as in
  // /submit: the hidden back request, or the new screen's kickoff. The tab
  // keeps no list of kicked screens: it has no setup chat to scope one to.
  React.useEffect(() => {
    const from = paneScreenRef.current;
    paneScreenRef.current = paneScreen;
    if (from === paneScreen) return;
    const move = paneMoveRef.current;
    paneMoveRef.current = null;
    if (!move || from === null || paneScreen === null) return;
    if (move.to !== null && move.to !== paneScreen) return;
    // A continue names no screen, so only a forward landing is its own: a held
    // move can outlast the turn, and the user's Back meanwhile is not it.
    if (move.to === null && !reachedReturnScreen(from, paneScreen)) return;
    const opening = screenOpeningRef.current;
    screenOpeningRef.current = null;
    if (opening) sendToAgent(backRequest(opening), undefined, { hidden: true });
    else if (opensWithKickoff(paneScreen)) setKickoffScreen(paneScreen);
  }, [paneScreen, sendToAgent]);
  // The screen a start opened gets its kickoff once the start's turn ended
  // and the tab shows it. The move effect above skips it: it comes from no screen.
  React.useEffect(() => {
    if (activeBusy || paneScreen === null || setupStartRef.current === null) return;
    const started = setupStartRef.current;
    setupStartRef.current = null;
    if (started === agentConversationId && opensWithKickoff(paneScreen))
      setKickoffScreen(paneScreen);
  }, [activeBusy, paneScreen, agentConversationId]);
  // A move the wizard refused leaves no screen change. Its mark ends with the
  // turn, so a later move by the user does not answer for it. An agent move
  // the wizard still holds while pricing loads keeps its mark: it may land
  // after the turn ends.
  const moveHeld = wizardCtx?.moveHeld ?? false;
  React.useEffect(() => {
    if (activeBusy || moveHeld || !paneMoveRef.current) return;
    paneMoveRef.current = null;
    screenOpeningRef.current = null;
  }, [activeBusy, moveHeld, paneScreen]);

  // A screen the agent has not had a turn on (Check aside) opens with one: it fills the
  // screen from what it already knows and continues, or asks the one thing
  // it lacks. It waits for the chat to be on view (Manual hides it) and for
  // every turn to finish: two turns running tool calls at once left one of
  // them hanging on a call that never returned. A cloned run arrives filled
  // in, so its agent stays silent until the user writes to it.
  const cloned = searchParams.has("clone");
  const userSpoke = agent.messages.some((m) => m.role === "user" && !m.hidden && !m.scheduled);
  const backgroundBusy = agent.backgroundBusyCount > 0;
  // A setup pass that moves across screens runs one turn per screen. The
  // chat shows it as one working turn, so it does not end and open again.
  // A kickoff counts only when the effect below can send it once the turn ends.
  // Both read this one gate, so the chat never shows a kickoff that never goes out.
  const kickoffDropped = kickoffScreen !== framedScreen || (cloned && !userSpoke);
  const kickoffReady = !kickoffDropped && panelDock !== null && !backgroundBusy && !compacting;
  // Stop and a failed turn leave a held move in place. It may land when pricing
  // loads, and the new screen's kickoff may follow, so the chat still shows it
  // as working.
  const turnFollows = setupTurnFollows({ kickoff: kickoffScreen, kickoffReady, moveHeld });
  const shownStreaming = streaming || turnFollows;
  React.useEffect(() => {
    if (kickoffScreen === null) return;
    if (kickoffDropped) {
      setKickoffScreen(null);
      return;
    }
    if (!kickoffReady || activeBusy) return;
    setKickoffScreen(null);
    kickedScreensRef.current.add(kickoffScreen);
    kickoffTurnRef.current = {
      screen: kickoffScreen,
      from: liveChatRef.current.messages.length,
      started: false,
    };
    sendToAgent(SCREEN_KICKOFF, undefined, { hidden: true });
  }, [kickoffScreen, kickoffDropped, kickoffReady, activeBusy, sendToAgent]);

  // What the wizard tells the agent by itself (a failed setup check) goes out
  // as a turn once the chat is on view and the agent is free, so the user
  // sees the whole exchange. A cloned run's agent stays silent until the
  // user writes to it, so it gets none of them. A chat deleted in another page
  // gets none either: only the user's own message may start a new setup chat.
  const chatDeleted = agentErrorCode === CHAT_DELETED;
  React.useEffect(() => {
    if (!inSetup || !autoFeedback || autoFeedback.id === sentFeedbackRef.current) return;
    const action = autoFeedbackAction({
      docked: panelDock !== null,
      busy: activeBusy || backgroundBusy || compacting,
      silent: (cloned && !userSpoke) || chatDeleted,
    });
    if (action === "wait") return;
    sentFeedbackRef.current = autoFeedback.id;
    if (action === "skip") return;
    autoTurnRef.current = { id: autoFeedback.id, started: false };
    sendToAgent(autoFeedback.text);
  }, [
    inSetup,
    autoFeedback,
    panelDock,
    activeBusy,
    backgroundBusy,
    compacting,
    cloned,
    userSpoke,
    chatDeleted,
    sendToAgent,
  ]);
  // The wizard checks the code again only once the agent finished the turn
  // the failed check started, not on the end of some other turn.
  const setFinishedAutoFeedback = wizardCtx?.setFinishedAutoFeedback;
  React.useEffect(() => {
    const next = trackAutoTurn(autoTurnRef.current, activeBusy);
    autoTurnRef.current = next.turn;
    if (next.ended !== null) setFinishedAutoFeedback?.(next.ended);
  }, [activeBusy, setFinishedAutoFeedback]);

  // The form holds the fields a running write is changing, and the Metric
  // screen waits for the agent before it checks its code again.
  const setAgentBusy = wizardCtx?.setAgentBusy;
  React.useEffect(() => {
    if (!inSetup || !setAgentBusy) return;
    setAgentBusy(activeBusy);
    return () => setAgentBusy(false);
  }, [inSetup, activeBusy, setAgentBusy]);
  const setAgentWritingFields = wizardCtx?.setAgentWritingFields;
  const writingKey = inSetup ? writingFields(agent.messages).join(",") : "";
  React.useEffect(() => {
    setAgentWritingFields?.(writingKey ? writingKey.split(",") : []);
  }, [writingKey, setAgentWritingFields]);
  const writeBefore = wizardCtx?.writeBefore;
  const repoBase = wizardCtx?.repoBase;
  const renderEditedFiles = React.useCallback(
    (message: AgentMessage) => {
      if (!writeBefore) return null;
      const edits = messageEdits(message, writeBefore, repoBase);
      if (edits.length === 0) return null;
      return <EditedFilesCard edits={edits} onView={wizardCtx?.viewChanges ?? null} />;
    },
    [writeBefore, repoBase, wizardCtx?.viewChanges],
  );
  const changedModels = useSameData(
    React.useMemo(() => modelChanges(agent.messages), [agent.messages]),
  );
  const shownChatId = agent.conversationId ?? store.activeId;
  React.useEffect(() => {
    shownChatRef.current = shownChatId;
  }, [shownChatId]);
  React.useEffect(() => {
    reportChats(shownChatId, agent.busyConversationIds, agent.waitingConversationIds);
  }, [reportChats, shownChatId, agent.busyConversationIds, agent.waitingConversationIds]);
  React.useEffect(() => {
    reportWorkspace(shownWorkspace);
  }, [reportWorkspace, shownWorkspace]);
  // The skeleton hides the old chat, so a reply that ends under it stays unread.
  useSeenOnLeave(
    shownChatId,
    activeBusy,
    panelDock !== null && !openingChat,
    store.markSeen,
    isMarkedUnread,
  );
  useResyncOnTurnEnd(agent.busyConversationIds, store.resync);
  // A background-agent reply that the server ran by itself shows without a reopen.
  const reloadLiveChat = agent.reloadConversation;
  const reloadShownChat = React.useCallback(
    async (id: string) => {
      const taken = await reloadLiveChat(id, async () => {
        const detail = await getConversation(id);
        return (
          detail && {
            messages: hideKickoffs(detail.messages),
            updatedAt: detail.updatedAt,
            keyPick: detail.keyPick,
            goal: detail.goal,
          }
        );
      });
      if (!taken) noteMissedReply(id);
      return taken;
    },
    [reloadLiveChat, noteMissedReply],
  );
  const refusedForRun = agent.errorCode === SCHEDULE_RUNNING_CODE;
  const readShownChat = useOneReadAtATime(reloadShownChat);
  useReloadOnServerTurn(
    shownChatId,
    activeBusy,
    store.serverActivity.busy,
    store.conversations,
    agent.savedAt,
    readShownChat,
    refusedForRun,
  );
  useFollowStartSteps(shownChatId, activeBusy, store.conversations, readShownChat);
  // An error stays on view with its Retry, so the read waits for a turn that ends well. After a
  // refusal for a scheduled run, Retry needs the run's reply first.
  const turnFailed = Boolean(agent.error) && !refusedForRun;
  React.useEffect(() => {
    if (!shownChatId || activeBusy || compacting || turnFailed) return;
    if (missedRepliesRef.current.delete(shownChatId)) void readShownChat(shownChatId);
  }, [shownChatId, activeBusy, compacting, turnFailed, readShownChat]);

  // The sidebar's Chats view deletes through its own store. It asks first, so the
  // stream stops before the delete request, as a running turn would save to the chat.
  React.useEffect(() => {
    const onDeleted = (e: Event) => {
      const id = (e as CustomEvent<string>).detail;
      const wasActive = id === (agent.conversationId ?? store.activeId);
      agent.discardConversation(id);
      if (wasActive) store.setActiveId(null);
    };
    window.addEventListener(CONVERSATION_DELETED_EVENT, onDeleted);
    return () => window.removeEventListener(CONVERSATION_DELETED_EVENT, onDeleted);
  }, [agent, store]);

  // Each chat has its own text, model tags and files. The Mac app has one user.
  const discardFilesRef = React.useRef<(draftId: string) => void>(() => {});
  const holdsFilesRef = React.useRef<(draftId: string) => boolean>(() => false);
  const clearLineComments = wizardCtx?.clearLineComments;
  // While a saved chat loads over an open one, the composer already has that chat's draft, so the
  // text typed for it does not go to the chat before it. Over a blank chat, `catchDraft` moves the text.
  const draftChat =
    loadingChat !== null && (agent.conversationId !== null || agent.messages.length > 0)
      ? loadingChat
      : null;
  const drafts = useComposerDrafts(
    {
      owner: isLocalMode() ? LOCAL_OWNER : account,
      conversationId: draftChat ?? agent.conversationId,
      // Another key than the open chat's: its running turn can still get an id for its own draft.
      sessionKey: draftChat === null ? agent.sessionKey : `load:${draftChat}`,
      blank: agent.messages.length === 0,
      setup: setupChat,
    },
    (id) => {
      discardFilesRef.current(id);
      clearLineComments?.(id);
    },
    (id) => holdsFilesRef.current(id) || Boolean(wizardCtx?.hasLineComments(id)),
  );
  const { draftId, draft, setDraft, modelTags, modelParts, changeDraft, setDraftOf, hasDraft, addToChat } =
    drafts;
  const [citeFocus, setCiteFocus] = React.useState(0);
  /** Quotes a reply's text after the draft, and lets the user write below it. */
  const citeText = (text: string) => {
    const kept = draft.trim() ? [{ text: draft.trimEnd(), modelParts }] : [];
    const next = joinWritten([...kept, byModel(quoteMarkdown(text)), ""], "\n\n");
    changeDraft(next.text, modelTags, next.modelParts);
    setCiteFocus((n) => n + 1);
  };
  /** Quotes a reply's text in the message box of a new side chat. The draft here stays. */
  const askSideAbout = (text: string) => {
    if (!agentConversationId) return;
    if (openPaneTab({ kind: "side-chats", ref: null, preview: false }))
      draftSideChat(agentConversationId, `${quoteMarkdown(text)}\n\n`);
    else toast.error(msg("side_chats.create_failed"));
  };
  // The steps of a turn stay memoized, so the use of a visual's text keeps one identity.
  const { cite: citeVisual, askSide: askSideVisual } = useStableHandlers({ cite: citeText, askSide: askSideAbout });
  // The Files tab adds a file to the message as its path.
  const addPathRef = React.useRef<(token: string) => void>(() => {});
  React.useLayoutEffect(() => {
    addPathRef.current = (token) => {
      const kept = draft.trim() ? [{ text: draft.trimEnd(), modelParts }] : [];
      const next = joinWritten([...kept, token, ""], " ");
      changeDraft(next.text, modelTags, next.modelParts);
      setCiteFocus((n) => n + 1);
    };
  });
  React.useEffect(() => {
    const onAdd = (event: Event) => {
      const token: unknown = (event as CustomEvent).detail;
      if (typeof token === "string") addPathRef.current(token);
    };
    window.addEventListener(ADD_TO_CHAT_EVENT, onAdd);
    return () => window.removeEventListener(ADD_TO_CHAT_EVENT, onAdd);
  }, []);
  const { holdDraft } = drafts;
  const holdShownDraft = React.useCallback(() => holdDraft(draftId), [holdDraft, draftId]);
  React.useLayoutEffect(() => {
    draftOpsRef.current = drafts;
  });
  const setLineCommentsDraft = wizardCtx?.setLineCommentsDraft;
  // A layout effect, so the other chat's comments never paint.
  React.useLayoutEffect(() => setLineCommentsDraft?.(draftId), [setLineCommentsDraft, draftId]);
  const [catalogAll, setCatalogAll] = React.useState<CatalogModel[] | undefined>(undefined);
  React.useEffect(() => {
    let cancelled = false;
    const cached = cachedCatalog();
    if (cached) setCatalogAll(cached.models);
    getModelCatalog()
      .then((c) => {
        if (!cancelled) setCatalogAll(c.models);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);
  // The models of the account's saved keys. The Mac app lists its keys through localMenu.
  const [keyModels, setKeyModels] = React.useState<CatalogModel[]>([]);
  React.useEffect(() => {
    if (isLocalMode()) return;
    let latest = 0;
    let closed = false;
    const load = () => {
      const asked = ++latest;
      getChatKeyCatalog()
        .then((catalog) => {
          // An older answer can still list a deleted key.
          if (!closed && asked === latest) setKeyModels(savedKeyRows(catalog));
        })
        .catch(() => {});
    };
    load();
    const unsubscribe = onByokModelCatalogChange(load);
    return () => {
      closed = true;
      unsubscribe();
    };
  }, []);
  const listedAll = React.useMemo(
    () => (keyModels.length ? [...(catalogAll ?? []), ...keyModels] : catalogAll),
    [catalogAll, keyModels],
  );
  const catalogModels = React.useMemo(() => slashListedModels(listedAll ?? []), [listedAll]);
  // The model menu's pick rule: a retired "auto" pick, or one the list does
  // not show, counts as no pick.
  const savedModel = agent.model === RETIRED_AUTO_MODEL ? null : agent.model;
  const pickSource = localMenu.allModels ?? localMenu.models ?? listedAll;
  // As in the model menu: a hosted pick of a saved key stays also when no key lists it now.
  const keepsKeyPick = !localMenu.side && isSavedKeyPick(savedModel);
  const slashPick =
    !keepsKeyPick && menuPickState(savedModel, pickSource, localMenu.side).unlisted ? null : savedModel;
  // "@" lists the user's other chats too. The agent of a setup or web chat has no tool that reads them.
  const mentionChats = React.useMemo(
    () =>
      setupChat || webChat
        ? undefined
        : store.conversations.filter((c) => c.id !== agent.conversationId && c.title),
    [setupChat, webChat, store.conversations, agent.conversationId],
  );
  // "@" lists the model menu's own rows. The setup chat's agent has no subagents.
  const mentionModels = React.useMemo(
    () =>
      setupChat
        ? undefined
        : modelMentions(
            localMenu.allModels ?? localMenu.models ?? catalogModels,
            slashPick,
            localMenu.side !== "local",
            msg(MENU_GROUP_LABELS.credits),
            localMenu.signedOut,
          ).map((m) => ({
            ...m,
            icon: <ProviderLogo slug={modelLogoSlug(m.value)} size={16} />,
          })),
    [setupChat, localMenu.allModels, localMenu.models, localMenu.side, localMenu.signedOut, catalogModels, slashPick],
  );
  const {
    open: sessionCardOpen,
    show: showSessionCard,
    close: closeSessionCard,
  } = useSessionCard(chatView.key);
  const {
    open: hotkeysCardOpen,
    show: showHotkeysCard,
    close: closeHotkeysCard,
  } = useSessionCard(chatView.key);
  const {
    open: hooksCardOpen,
    show: showHooksCard,
    close: closeHooksCard,
  } = useSessionCard(chatView.key);
  // The chat that `/delete` asks about, which stays the same when another chat comes on screen.
  const [deletingChat, setDeletingChat] = React.useState<string | null>(null);
  const [addingSecret, setAddingSecret] = React.useState(false);
  // The engine keeps the private files of its own chats. Every other chat uses the backend's.
  const storeSecret =
    agentConversationId !== null && isKnownEngineChat(agentConversationId)
      ? (value: string) =>
          engineCall<{ file: string }>("requests", "storeSecret", agentConversationId, value)
      : undefined;
  const { removeChat, question: worktreeQuestion } = useWorktreeQuestion();
  const chatMedia = useChatMedia(draftId);
  useKeptMedia(
    chatMedia,
    draftId,
    isLocalMode() && !webChat && !setupChat
      ? { owner: LOCAL_OWNER, conversationId: draftChat ?? agent.conversationId, blank: agent.messages.length === 0 }
      : null,
  );
  const engineOn = useEngineReady();
  // The words belong to the project, also when the chat works in a worktree.
  useVoiceWords(shownWorkspace?.provider === "local" ? shownWorkspace.path : null);
  useAgentTheme();
  const snapShot = useSnapShot(webChat ? undefined : chatMedia.addFiles);
  useDevicePictures(webChat ? undefined : chatMedia.addFiles);
  useBrowserPicks(
    webChat
      ? undefined
      : (files, text) => {
          chatMedia.addFiles(files);
          setDraft((prev) => (prev ? `${prev}\n${text}` : text));
        },
  );
  const { forking, handleFork, forkPlaceQuestion } = useFork({
    agent,
    store,
    liveChatRef,
    onLoaded: noteForkSource,
  });
  // A fork during a manual /compact would copy the rows without the summary.
  // A pairing link that only reads. T3 disables the same controls for it.
  const maySend = usePairedMay("POST /local/engine/turns");
  const mayReference = usePairedMay("POST /local/engine/v1/requests/storeReference");
  const canFork =
    maySend && !setupChat && !openingChat && !activeBusy && !compacting && !forking && !!agent.conversationId;
  const confirmedDatasetCallsRef = React.useRef<Set<string>>(new Set());
  // A confirmed upload card renders nothing, so the turn must drop it, or it
  // splits the steps around it (SKY-743). State, so the turn redraws.
  const [confirmedUploadCalls, setConfirmedUploadCalls] = React.useState<ReadonlySet<string>>(
    () => new Set(),
  );
  // A new key remounts a tool card whose dataset left the draft unsent, so
  // the user can pick again.
  const [reopenedCards, setReopenedCards] = React.useState<Record<string, number>>({});
  const reopenDatasetCard = React.useCallback((callId: string) => {
    confirmedDatasetCallsRef.current.delete(callId);
    setConfirmedUploadCalls((calls) => {
      if (!calls.has(callId)) return calls;
      const next = new Set(calls);
      next.delete(callId);
      return next;
    });
    setReopenedCards((cards) => ({ ...cards, [callId]: (cards[callId] ?? 0) + 1 }));
  }, []);

  const sendAfterRender = useSendAfterRender(agent.send);
  // Stage the rows on the backend at once, so the turn that carries the
  // card has ``staged_dataset_id``. The submit wizard's own staging path only
  // runs when its form is mounted; without this call an agent-panel-only flow
  // ends up calling ``submit_unified_run_optimize_post`` with no dataset and 422s.
  const stageDataset = React.useCallback(
    async (confirmed: ConfirmedDataset) =>
      (
        await stageDatasetForAgent({
          dataset: confirmed.rows,
          dataset_filename: confirmed.fileName,
        })
      ).staged_dataset_id,
    [],
  );
  const datasetDraft = useDatasetDraft({
    draftId,
    draft,
    setDraft: setDraftOf,
    stage: stageDataset,
    wizard: wizardCtx,
    onRelease: reopenDatasetCard,
  });
  const holdsMedia = chatMedia.holds;
  const discardMedia = chatMedia.discard;
  const discardDataset = datasetDraft.discard;
  React.useEffect(() => {
    discardFilesRef.current = (id) => {
      discardMedia(id);
      discardDataset(id);
    };
    holdsFilesRef.current = holdsMedia;
  }, [discardMedia, discardDataset, holdsMedia]);
  const addOriginals = chatMedia.addOriginals;
  const handleDatasetConfirm = React.useCallback(
    (callId: string | undefined, confirmed: ConfirmedDataset, file: File, chat = draftId) => {
      // A web chat must not stage rows or change the Mac's wizard. A file that
      // another chat read is that chat's: a web chat starts no read.
      if (webChat && chat === draftId) return;
      // A composer attach has no tool card to mark or reopen.
      if (callId) {
        setConfirmedUploadCalls((calls) => new Set(calls).add(callId));
      }
      // The file waits in the composer as a card, as a PDF does (SKY-780).
      const card = datasetDraft.attach(confirmed, callId, chat);
      // The card keeps its original as every attached file does (SKY-782),
      // so the viewer shows the real workbook of an XLSX.
      addOriginals([{ file, card }], chat);
    },
    [webChat, datasetDraft, addOriginals, draftId],
  );

  // A read that ends after a chat change puts the file in the chat it started in.
  const attachComposerDataset = useComposerDatasetAttach(
    draftId,
    React.useCallback(
      (confirmed: ConfirmedDataset, file: File, chat: string) => {
        if (hasDraft(chat)) handleDatasetConfirm(undefined, confirmed, file, chat);
      },
      [hasDraft, handleDatasetConfirm],
    ),
    holdDraft,
  );

  const handleLibraryPick = React.useCallback(
    (callId: string, picked: ConfirmedLibraryDataset) => {
      if (webChat) return;
      confirmedDatasetCallsRef.current.add(callId);
      datasetDraft.attachLibrary(picked, callId);
    },
    [webChat, datasetDraft],
  );

  const lineComments = wizardCtx?.lineComments ?? NO_COMMENTS;
  const readCommentFiles = wizardCtx?.readCommentFiles;
  // A comment with no line in its file now would name a wrong line, so nothing goes out with it.
  const commentsReady = React.useCallback(() => {
    const lost = lineComments.find((c) => c.lost);
    if (!lost) return true;
    // The text says "Try again", so a file whose read failed is read for the next Send.
    readCommentFiles?.();
    toast.info(formatMsg("agent.line_comments.lost", { file: lost.path }));
    return false;
  }, [lineComments, readCommentFiles]);
  // A file card's id links its stored original, so a card that leaves the
  // draft takes its original out of the message (SKY-782).
  const draftFiles = React.useMemo(() => splitPastes(draft).files, [draft]);
  const shownOriginals = chatMedia.shownOriginals;
  const draftOriginals = React.useMemo(
    () => shownOriginals(draftFiles),
    [draftFiles, shownOriginals],
  );
  // Keyed by request id, so a chat the user leaves keeps its half-answered
  // card. Request ids are unique, and an entry is a few answers, so old
  // entries stay until the panel unmounts.
  const [inputStates, setInputStates] = React.useState<
    Record<string, { answers: AskAnswer[]; step: number }>
  >({});
  const uiBusy = activeBusy || shownStreaming;
  // The server refuses a rewind while it runs a turn, also one that another tab started.
  const rewindBusy =
    uiBusy ||
    openingChat ||
    compacting ||
    (shownChatId !== null && store.serverActivity.busy.has(shownChatId));
  const {
    rewind,
    working: rewindWorks,
    rewinding,
    dialog: rewindDialog,
    focusKey,
  } = useRewind({
    agent,
    busy: rewindBusy,
    drafts,
    adoptMedia: chatMedia.adopt,
    addComment: wizardCtx?.addLineComment,
  });
  const worktreeError = useWorktreeError({
    agent,
    busy: activeBusy,
    drafts,
    adoptMedia: chatMedia.adopt,
    addComment: wizardCtx?.addLineComment,
    onNewChat: () => {
      const { conversationId, cliAccounts, openConversation, discardConversation } = agent;
      openConversation(null, [], { moveQueue: true, cliAccounts });
      if (conversationId) discardConversation(conversationId);
      store.setActiveId(null);
      // The server removed the chat, and its row goes with the next read.
      store.resync();
      setDraftWorkspace(shownWorkspace);
    },
  });
  const railItems = React.useMemo(() => railItemsOf(agent.messages), [agent.messages]);
  // The sent message runs on in its chat, which leaves the screen.
  const leaveChat = React.useCallback(
    (to: "new" | "next") => {
      if (agent.conversationId === null) startedInBackground(agent.sessionKey);
      else if (to === "new") handleNewConversation();
      if (to === "next") requestNextChat();
    },
    [agent, startedInBackground, handleNewConversation],
  );
  // The CLI that the chip shows and the turn runs: the pick when it is a CLI model or the list has
  // it, else the first row.
  const cliRows = localMenu.allModels ?? localMenu.models;
  const cliModel =
    isHostCliModelId(agent.model) || cliRows?.some((m) => m.value === agent.model)
      ? agent.model
      : cliKnown
        ? localMenu.models?.[0]?.value
        : undefined;
  const cliTakesAudio = Boolean(cliRows?.find((m) => m.value === cliModel)?.acceptsAudio);
  const sendCli = localMenu.side === "local" ? hostCliProvider(cliModel) : null;
  const orgPolicy = usePolicySummary();
  /** Says that the organization does not allow the CLI of this turn or of a tagged model. False when the turn can go. */
  const refusesCli = React.useCallback((tags: readonly ModelTag[] = []) => {
    for (const cli of [sendCli, ...tags.map(({ value }) => hostCliProvider(value))]) {
      const refused = cli && cliPolicy(orgPolicy, cli).refused;
      if (!refused) continue;
      toast.error(formatMsg("managed_policy.cli_refused", { organization: refused.organization, cli: runCliLabel(cli) }));
      return true;
    }
    return false;
  }, [sendCli, orgPolicy]);
  // Set below: it needs the mode and the account of the turn.
  const startElsewhereRef = React.useRef<
    ((turn: NonNullable<ReturnType<typeof composeTurn>>, compactFirst: boolean, then?: "background" | "new" | "next") => boolean) | null
  >(null);
  const handleSubmit = React.useCallback((compactFirst = false, then?: "background" | "new" | "next", here = false) => {
    const turn = composeTurn({
      draft,
      chatMedia,
      staging: datasetDraft.staging,
      lineComments,
      modelTags,
      modelParts,
      compacting,
    });
    if (!turn || !commentsReady()) return;
    const { files, media } = turn;
    const emptyComposer = () => {
      setDraft("");
      chatMedia.clear(files);
      clearLineComments?.();
    };
    // The draft stays: the turn would not start with this model.
    if (localMenu.refusal) {
      toast.error(localMenu.refusal.message);
      if (localMenu.cliList === "failed") localMenu.reload?.();
      return;
    }
    if (refusesCli(modelTags)) return;
    if (!here && startElsewhereRef.current?.(turn, compactFirst, then)) return;
    // Text typed while questions show carries the answers picked so far.
    const answered =
      asked && !streaming ? withAnswersSoFar(asked.questions, askAnswers, turn.message) : turn.message;
    const lateShown = agent.pendingInputs.length === 0;
    const message = withLatePicks(agent.lateInputs, inputStates, answered, msg("agent.input.choose"), lateShown);
    const options = turn.options?.modelTags
      ? { ...turn.options, modelTags: tagsAfter(turn.message, turn.options.modelTags, message) }
      : turn.options;
    // A slash command goes on its own: it can be the /compact itself.
    const sendOptions = compactFirst && carriesPicks(message) ? { ...options, compactFirst: true } : options;
    const dataset = datasetDraft.take(draft);
    if (dataset) {
      // Sent after the cleared roles render, so the turn's wizard state does
      // not carry the earlier file's roles.
      sendAfterRender(message, dataset.override, sendOptions);
    } else {
      const sent = agent.send(message, undefined, sendOptions);
      if (!sent && media.length) {
        toast.info(msg("agent.media.wait_compact"));
        return;
      }
      if (!sent && modelTags.length) {
        toast.info(msg("agent.model_tags.wait_compact"));
        return;
      }
    }
    emptyComposer();
    // The new-chat screen stays with its folder and its environment. A dataset's turn goes after the
    // next render, in the chat on screen, so that chat cannot leave the screen here.
    if (!then || dataset) return;
    if (then === "background") startedInBackground(agent.sessionKey);
    else leaveChat(then);
  }, [
    agent,
    startedInBackground,
    leaveChat,
    draft,
    setDraft,
    lineComments,
    commentsReady,
    clearLineComments,
    chatMedia,
    datasetDraft,
    compacting,
    sendAfterRender,
    asked,
    askAnswers,
    inputStates,
    streaming,
    modelTags,
    localMenu,
    modelParts,
    refusesCli,
  ]);
  // A local CLI's questions wait mid-turn; the first one shows its card.
  // A question the CLI stopped waiting for shows after the live ones.
  const pendingInput = agent.pendingInputs[0] ?? agent.lateInputs[0] ?? null;
  const inputLate = pendingInput !== null && agent.lateInputs.includes(pendingInput);
  // The context popover's compact button: the same /compact as the slash command.
  // A request that waits for an answer comes first: its turn also counts as busy.
  const compactBlock: CompactBlock | null =
    agent.pendingApprovals.length > 0 || agent.pendingInputs.length > 0
      ? "answer"
      : activeBusy
        ? "turn"
        : chatMedia.tiles.length > 0 || draftFiles.length > 0
          ? "files"
          : null;
  const lastCompactedAt =
    agent.messages[latestCompactionIndex(agent.messages)]?.compaction?.createdAt || null;
  const agentCompact = agent.compact;
  const contextCompact = React.useMemo<ContextCompactControls>(
    () => ({
      onCompact: () => agentCompact(""),
      blocked: compactBlock,
      compacting: Boolean(agent.compacting),
      lastCompactedAt,
    }),
    [agentCompact, compactBlock, agent.compacting, lastCompactedAt],
  );
  const setInputState = React.useCallback(
    (id: string, answers: AskAnswer[], step: number) =>
      setInputStates((states) => ({ ...states, [id]: { answers, step } })),
    [],
  );
  const inputState = pendingInput ? inputStates[pendingInput.requestId] : undefined;
  const inputAnswerList = pendingInput
    ? (inputState?.answers ?? emptyAnswers(pendingInput.questions.length))
    : [];
  const inputStep = inputState?.step ?? 0;
  const agentAnswerInput = agent.answerInput;
  // Only this Mac's backend stores files for an answer.
  const inputFiles = useInputFiles(pendingInput, inputStep, !webChat && !inputLate);
  const sendInput = React.useCallback(
    (answers: AskAnswer[]) => {
      if (!pendingInput) return;
      const { requestId, questions } = pendingInput;
      const { attachments, blockedStep, discard } = inputFiles;
      // The CLI that still asks runs already; a late answer can start a new turn.
      if (inputLate && refusesCli()) return;
      if (blockedStep >= 0) {
        // The card of that question says why it waits.
        setInputState(requestId, answers, blockedStep);
        return;
      }
      void agentAnswerInput(requestId, userInputAnswers(questions, answers), attachments).then(
        // A failed submit brings the card back, with its files.
        (done) => done && discard(),
      );
    },
    [pendingInput, inputLate, refusesCli, agentAnswerInput, inputFiles, setInputState],
  );
  // A draft with the pending dataset card skips the mid-turn queue: only
  // handleSubmit applies the dataset, and its send stops the running reply.
  // While a local CLI asks, the text sent answers the question on screen and
  // moves on, as T3 Code's custom answer; the last one sends every answer.
  const acceptsMidTurn = React.useCallback(
    (message: Message) => {
      const { text } = asWritten(message);
      // Under a late question or a consent card, typed text is a normal message.
      if (pendingInput && !inputLate && !pendingInput.questions[inputStep]?.confirm && text.trim()) {
        if (inputFiles.blocked) {
          toast.info(inputFiles.blocked);
          return false;
        }
        const { questions, requestId } = pendingInput;
        const answers = withCustomAnswer(inputAnswerList, inputStep, message, questions.length);
        const next = advanceInput(questions, answers, inputStep, inputFiles.attached);
        // The card keeps the typed answer, so a failed submit brings it back with the card.
        setInputState(requestId, answers, next === "submit" ? inputStep : next);
        if (next === "submit") sendInput(answers);
        setDraft("");
        return false;
      }
      if (!datasetDraft.holds(text)) return !refusesCli(modelTags) && commentsReady();
      handleSubmit();
      return false;
    },
    [datasetDraft, commentsReady, refusesCli, modelTags, handleSubmit, setDraft, pendingInput, inputLate, sendInput, inputAnswerList, inputStep, inputFiles, setInputState],
  );
  // A turn of the local chat engine can take files; every other chat sends them after the reply.
  const takesFiles = Boolean(agent.midTurn.files) && !(pendingInput && !inputLate) && modelTags.length === 0;
  const composeMidTurn = React.useCallback(() => {
    const turn = composeTurn({
      draft,
      chatMedia,
      staging: datasetDraft.staging,
      // `midTurn` adds the line comments.
      lineComments: [],
      modelTags: [],
      modelParts,
      compacting,
    });
    if (!turn) return null;
    chatMedia.clear(turn.files);
    return { message: turn.message, extra: turn.options };
  }, [draft, chatMedia, datasetDraft, modelParts, compacting]);
  useKeptQueue(agent.midTurn, isLocalMode() ? LOCAL_OWNER : account, agent.conversationId);
  const lateInputs = agent.lateInputs;
  const closeLateInputs = agent.closeLateInputs;
  const midTurn = React.useMemo(() => {
    const controls = withLineComments(agent.midTurn, lineComments, clearLineComments);
    if (!controls || lateInputs.length === 0) return controls;
    const carry = (send: typeof controls.steer): typeof controls.steer => (message, extra) => {
      send(withLatePicks(lateInputs, inputStates, message, msg("agent.input.choose"), inputLate), extra);
      // A slash command goes without the picks, so the cards keep them.
      if (carriesPicks(message)) closeLateInputs();
    };
    return {
      ...controls,
      steer: carry(controls.steer),
      queue: carry(controls.queue),
      interruptWith: carry(controls.interruptWith),
    };
  }, [agent.midTurn, lineComments, clearLineComments, lateInputs, inputStates, inputLate, closeLateInputs]);

  // Prompts other features queue (global search's "ask") go out as if typed;
  // the caller shows the chat. One queued before the lazy panel mounted drains here.
  const agentSend = agent.send;
  // Each send but a slash command closes the late cards, so it takes their picks along.
  const withPicks = React.useCallback(
    (message: Message) => withLatePicks(lateInputs, inputStates, message, msg("agent.input.choose")),
    [lateInputs, inputStates],
  );
  const sendWithPicks = React.useCallback(
    (message: Message) => maySend && !refusesCli() && agentSend(withPicks(message)),
    [maySend, refusesCli, agentSend, withPicks],
  );
  const agentRetry = agent.retry;
  const retryWithPicks = React.useCallback(
    (automatic: boolean) => agentRetry(automatic, withPicks),
    [agentRetry, withPicks],
  );
  // A button in an answer's ui block sends its label as the user's next message.
  // It is off while the chat shows the agent working: a send would stop that turn.
  // Off during a rewind too: it would take the new message out of the chat.
  const uiOff = uiBusy || rewinding || openingChat || !maySend;
  // Like Send, it carries the answers picked in open questions and the line comments.
  const uiActions = React.useMemo<UiActions>(
    () => ({
      send: (message) => {
        if (uiOff || !commentsReady()) return;
        const typed = changed(message, (text) => joinLineComments(text, lineComments));
        const withAsked = asked ? withAnswersSoFar(asked.questions, askAnswers, typed) : typed;
        if (sendWithPicks(withAsked)) clearLineComments?.();
      },
      busy: uiOff,
      conversationId: shownChatId,
      // Only the Mac app has a terminal, and only a chat on this Mac runs in it.
      runCommand:
        isLocalMode() && !webChat && shownChatId
          ? (command) => void runInTerminal(shownChatId, command)
          : undefined,
    }),
    [sendWithPicks, uiOff, lineComments, commentsReady, clearLineComments, asked, askAnswers, shownChatId, webChat],
  );
  React.useEffect(() => {
    // The prompt waits for the chat that loads: `agent` is still the chat before it.
    if (openingChat) return;
    const drain = () => {
      const prompt = takeQueuedAgentPrompt();
      if (!prompt) return;
      // The prompt left its queue, so it shows in the chat also when the engine refuses the turn.
      agentSend(withPicks(prompt));
    };
    drain();
    window.addEventListener(AGENT_PROMPT_EVENT, drain);
    return () => window.removeEventListener(AGENT_PROMPT_EVENT, drain);
  }, [agentSend, withPicks, openingChat]);

  // The agent's folder card (request_folder) binds the picked folder, then the chat goes on there,
  // as Claude Code goes on after request_directory. The next turn has the folder's shell.
  const setChatWorkspace = store.setWorkspace;
  React.useEffect(() => {
    const onPicked = (event: Event) => {
      const path = (event as CustomEvent<{ path?: unknown }>).detail?.path;
      if (typeof path !== "string" || agentConversationId === null) return;
      const id = agentConversationId;
      const workspace: ChatWorkspace = { provider: "local", repository: null, path };
      void setChatWorkspace(id, workspace).then((ok) => {
        if (ok) setWorkspaceOverride({ id, workspace });
        if (ok) sendWithPicks(formatMsg("agent.folder_request.picked", { path }));
      });
    };
    window.addEventListener(FOLDER_PICKED_EVENT, onPicked);
    return () => window.removeEventListener(FOLDER_PICKED_EVENT, onPicked);
  }, [agentConversationId, sendWithPicks, setChatWorkspace]);

  const pendingApprovalIds = React.useMemo(
    () => new Set(agent.pendingApprovals.map((pa) => pa.id)),
    [agent.pendingApprovals],
  );
  // Each streamed token gives new messages. What a finished turn draws from them keeps its
  // identity while its data stays the same, so a token does not draw every turn of the chat.
  const replacedArtifacts = useSameData(
    React.useMemo(() => replacedArtifactCalls(agent.messages, isArtifactTool), [agent.messages]),
  );
  const subagentCalls = useSameData(
    React.useMemo(() => subagentChildren(agent.messages), [agent.messages]),
  );
  const agentStopSubagent = agent.stopSubagent;
  const cliCaps = localMenu.capabilities?.get(cliModel ?? "");
  const {
    provider: cliProvider,
    account: cliAccount,
    failed: cliAccountsFailed,
  } = useChatCliAccount({
    accounts: chatAccounts,
    model: localMenu.side === "local" ? cliModel : null,
    picks: cliPicks,
  });
  const cliAccountText = React.useCallback(
    (used: TurnAccount) => turnAccountName(chatAccounts.data, used),
    [chatAccounts.data],
  );
  const folderFiles = useFolderFiles(localFolder);
  const stash = useDraftStash(isLocalMode() ? LOCAL_OWNER : account);
  const inPlanMode = agent.interactionMode === "plan" && Boolean(cliCaps?.has("plan_mode"));
  // The running turn keeps its own model, also when the user picks another one for the next turn.
  const turnSteers =
    (webChat || hostCliCapabilities(agent.turnModel || cliModel)?.has("steer") !== false) &&
    (!inPlanMode || Boolean(midTurn?.takesPlans));
  const composerMidTurn = React.useMemo(
    () => midTurn && { ...midTurn, canSteer: midTurn.canSteer && turnSteers },
    [midTurn, turnSteers],
  );
  const localSkills = useLocalSkills(
    localFolder,
    skillsAccount(chatAccounts.data, localMenu.side === "local" ? (cliModel ?? agent.model) : null, cliPicks),
    { provider: cliProvider, account: cliAccount?.current?.id ?? null },
    setupChat || guestChat,
  );
  const shownSkills = React.useMemo(() => localSkills ?? [], [localSkills]);
  // A mode that this CLI lacks shows, and runs, as its strictest one; the saved pick stays for the other CLIs.
  const chatModes = availableChatModes(autoReview, hostCliChatModes(cliModel));
  const trustMode = supportedChatMode(modePending ? "supervised" : savedMode, chatModes);
  const hue = CHAT_MODE_HUE[trustMode];
  const linksOff = useManagedPolicy("limits.linkedEnvironments") !== null;
  const turnCliAccount = turnAccount(chatAccounts.data, cliModel, cliPicks);
  const chatComputer = useStartComputer(
    agent.sessionKey,
    isLocalMode() &&
      engineOn &&
      sendCli &&
      (!linksOff || wslSystem(localFolder ?? "") !== null) &&
      !webChat &&
      !setupChat &&
      !guestChat &&
      !openingChat &&
      agentConversationId === null &&
      agent.messages.length === 0 &&
      shownWorkspace?.provider === "local" &&
      !shownWorkspace.worktreePath
      ? shownWorkspace.path
      : null,
    { id: cliModel, account: turnCliAccount },
  );
  // The draft whose chat now starts on another computer.
  const [startingDraft, setStartingDraft] = React.useState<string | null>(null);
  const startingRef = React.useRef(false);
  const [startedThere, setStartedThere] = React.useState<{ id: string; name: string } | null>(null);
  const submitRef = React.useRef({ submit: handleSubmit, draftId });
  const startElsewhere: NonNullable<typeof startElsewhereRef.current> = (turn, compactFirst, then) => {
    if (!chatComputer || chatComputer.picked === HERE) return false;
    if (startingRef.current) return true;
    if (datasetDraft.holds(draft)) {
      if (chatComputer.picked === AUTO) return false;
      toast.error(msg("agent.computer.dataset"));
      return true;
    }
    const ids = turn.media.map(({ id }) => id);
    const start = async () => {
      const [workspace, attachments] = await Promise.all([settledWorkspace(shownWorkspace), engineFiles(ids)]);
      return chatComputer.start(
        {
          // The paths of the stored files are on this computer only.
          text: withFilePaths(asWritten(turn.message).text, []),
          permissionMode: PERMISSION_MODES[trustMode],
          interactionMode: inPlanMode ? "plan" : "default",
          ...(attachments.length ? { attachments } : {}),
          ...(workspace?.envMode === "worktree"
            ? {
                worktree: {
                  ...(workspace.worktreeBase ? { baseRef: workspace.worktreeBase } : {}),
                  ...(workspace.worktreeFromOrigin ? { fromOrigin: true } : {}),
                },
              }
            : {}),
        },
        {
          account: turnCliAccount,
          effort: localAgentEffort(agent.model, agent.reasoningEffort, cliModel ?? null),
          options: turnModelOptions(cliModel ?? null, readOptionPicks()),
        },
        ids,
      );
    };
    startingRef.current = true;
    setStartingDraft(draftId);
    start()
      .then(
        (started) => {
          if (started.id === null) {
            // The least busy computer is this one, so the message goes the usual way.
            if (submitRef.current.draftId === draftId) submitRef.current.submit(compactFirst, then, true);
            else toast.info(msg("agent.computer.kept"));
            return;
          }
          setDraft("");
          chatMedia.clear(turn.files);
          clearLineComments?.(draftId);
          if (!then) setStartedThere(started);
          else toast.info(formatMsg("agent.computer.started", { name: started.name }));
          if (then === "next") requestNextChat();
        },
        (error: unknown) => {
          toast.error(linkedProblemText(error));
          setCiteFocus((n) => n + 1);
        },
      )
      .finally(() => {
        startingRef.current = false;
        setStartingDraft(null);
      });
    return true;
  };
  React.useLayoutEffect(() => {
    submitRef.current = { submit: handleSubmit, draftId };
    startElsewhereRef.current = startElsewhere;
  });
  const engineAccount =
    cliProvider && !webChat && !setupChat && !guestChat
      ? engineAccountId(cliProvider, cliAccount?.current?.id)
      : null;
  const { rows: engineRows } = useEngineAccounts("");
  const rollsBack = engineRows.find((row) => row.account === engineAccount)?.rollsBack;
  React.useLayoutEffect(() => {
    rollsBackRef.current = rollsBack;
  }, [rollsBack]);
  // Only an agent of the ACP protocol asks for a page, and only while it works.
  const askingAccount = useLiveEngineAccount(
    streaming && engineAccount?.startsWith("acp-") ? engineAccount : null,
    undefined,
  );
  const { limits: modeLimits, check: checkModeLimits } = useModeLimits(engineAccount, localFolder);
  const mcpScope = useMcpScope({
    chatId: agentConversationId,
    sessionKey: agent.sessionKey,
    account: engineAccount,
    permissionMode: PERMISSION_MODES[trustMode],
    folder: shownWorkspace?.provider === "local" ? shownWorkspace.path : null,
    busy: activeBusy,
    draftRef: mcpDraft,
  });
  const cliCommandList = useCliCommands(
    cliProvider,
    // The backend's name for the account of a CLI with one account.
    cliAccount ? (cliAccount.current?.id ?? null) : "first",
    localFolder,
    activeBusy,
    localMenu.models,
  );
  // T3 shows a subagent's Stop only where a stop can reach it. The server marks each such
  // subagent when it registers the stop, so a CLI or chat that cannot stop it shows no Stop.
  // A turn's own subagent stops only in the last turn; one that works on after its launch, at any time.
  const lastTurnSubagents = useSameData(
    React.useMemo(() => {
      const calls = agent.messages.at(-1)?.toolCalls ?? [];
      return new Set(calls.filter((c) => c.payload?.kind === "subagent").map((c) => c.id));
    }, [agent.messages]),
  );
  const subagentStoppable = React.useCallback(
    (call: AgentToolCall) =>
      maySend &&
      call.payload?.kind === "subagent" &&
      call.payload?.stoppable === true &&
      ((call.status === "running" && lastTurnSubagents.has(call.id)) || worksInBackground(call)),
    [lastTurnSubagents, maySend],
  );
  const [shellLister] = React.useState(stableShellLister);
  const shellItems = React.useMemo(
    () => {
      const shells = shellLister(agent.messages);
      return maySend ? shells : shells.map((shell) => ({ ...shell, canStop: false }));
    },
    [shellLister, agent.messages, maySend],
  );
  const shellsByCall = React.useMemo(() => new Map(shellItems.map((s) => [s.id, s])), [shellItems]);
  // Every call is a step in the turn's activity group except the ones the
  // user acts on: the request cards and the submit summary, which links to the
  // new run. A wizard write is a step row that opens to its old and new values,
  // except a finished write that changed nothing, which renders nothing.
  const isPlainStep = React.useCallback(
    (call: AgentToolCall) => {
      if (RICH_CARD_TOOLS.has(call.tool) || call.tool === ASK_USER_TOOL) return false;
      // An artifact's card stands apart, so the user can open it from the chat.
      if (isArtifactTool(call.tool)) return false;
      // A made image is part of the answer, so the steps' fold must not hide it.
      if (isImageGeneration(call)) return false;
      if (call.payload?.visual) return false;
      // The agent shows this message to the user, so the fold must not hide it.
      if (call.tool === "send_to_user") return false;
      // The setup's card stands apart too; a start that failed stays a step (SKY-1164).
      if (call.tool === "start_optimization") return !isSetupCardCall(call);
      if (isWizardWrite(call.tool)) return isWizardWriteStep(call, writeBefore?.[call.id]);
      return !(SUBMIT_TOOLS.has(call.tool) && call.status !== "running");
    },
    [writeBefore],
  );
  // A card that a script made is for the user as much as any other card.
  const isScriptCard = React.useCallback(
    (call: AgentToolCall) => !isWizardWrite(call.tool) && !isPlainStep(call),
    [isPlainStep],
  );
  const renderCall = React.useCallback(
    function draw(call: AgentToolCall): React.ReactNode {
      // The turn's last write of an artifact shows its one card.
      if (replacedArtifacts.has(call.id)) return null;
      if (call.tool === REQUEST_DATASET_TOOL) {
        if (confirmedUploadCalls.has(call.id)) return null;
        // Intentionally NOT gated on ``streaming``: the agent's expected
        // flow is to call request_user_dataset and then submit in the
        // same turn, but MiniMax sometimes stops after the dataset
        // request without finishing — that would freeze the card in
        // disabled state while the user waits for a stream that already
        // hung up. Keeping the card live lets the upload proceed; the
        // dataset's send cancels any in-flight stream before starting the
        // next turn.
        return (
          <DatasetUploadCard
            key={`${call.id}:${reopenedCards[call.id] ?? 0}`}
            call={call}
            disabled={webChat}
            onConfirm={(confirmed, file) => handleDatasetConfirm(call.id, confirmed, file)}
          />
        );
      }
      // A web chat's library card would act on the Mac's data.
      if (webChat && call.tool === REQUEST_LIBRARY_TOOL) {
        return <ToolCallRow call={call} summary={null} />;
      }
      if (call.tool === REQUEST_LIBRARY_TOOL) {
        return (
          <LibraryDatasetCard
            key={`${call.id}:${reopenedCards[call.id] ?? 0}`}
            call={call}
            alreadyConfirmed={confirmedDatasetCallsRef.current.has(call.id)}
            onConfirm={(picked) => handleLibraryPick(call.id, picked)}
          />
        );
      }
      // The question shows as the reply; its answers show under the chat.
      if (call.tool === ASK_USER_TOOL) return null;
      // A finished setup write with nothing to show renders nothing, so the turn drops it.
      if (isWizardWrite(call.tool) && !isWizardWriteStep(call, writeBefore?.[call.id])) return null;
      // The same for a finished note, so a script does not count a row that nobody sees.
      if (call.tool === NOTE_TOOL && call.status !== "running" && !noteText(call)) return null;
      if (call.payload?.visual && agentConversationId && !webChat)
        return (
          <div key={call.id} className="space-y-2">
            <ToolCallRow call={call} summary={null} />
            <EngineVisual
              chatId={agentConversationId}
              itemId={call.id}
              onCite={citeVisual}
              onAskSide={sideChats ? askSideVisual : undefined}
            />
          </div>
        );
      const renderer = getToolRenderer(call.tool);
      if (renderer?.card && (call.status !== "running" || renderer.live)) {
        return renderer.card(call);
      }
      return (
        <CallRow
          key={call.id}
          call={call}
          childCalls={subagentCalls}
          pendingApprovalIds={pendingApprovalIds}
          summaryOf={(c) => getToolRenderer(c.tool)?.summary?.(c) ?? null}
          shellOf={(c) => shellsByCall.get(c.id)}
          onStopOf={(c) => (subagentStoppable(c) ? () => void agentStopSubagent(c.id) : undefined)}
          onOpenOf={(c) => (c.payload?.kind === "subagent" ? () => openSubagents(c.id) : undefined)}
          renderScriptCall={draw}
          stands={(c) => !["read", "search", "check"].includes(getToolKind(c.tool))}
          isCard={isScriptCard}
        />
      );
    },
    [
      agentConversationId,
      askSideVisual,
      citeVisual,
      isScriptCard,
      pendingApprovalIds,
      replacedArtifacts,
      shellsByCall,
      subagentCalls,
      agentStopSubagent,
      subagentStoppable,
      confirmedUploadCalls,
      handleDatasetConfirm,
      handleLibraryPick,
      reopenedCards,
      sideChats,
      webChat,
      writeBefore,
    ],
  );
  // A CLI notice shows before the first call that started after it, so the turn reads in order.
  const noticesNow = React.useMemo(() => {
    const out = new Map<string, Array<{ notice: ProviderNotice; recovered: boolean }>>();
    const owner = new Map(agent.messages.flatMap((m) => (m.toolCalls ?? []).map((c) => [c.id, m] as const)));
    for (const [callId, notices] of noticesBeforeCalls(agent.messages)) {
      const m = owner.get(callId);
      if (!m) continue;
      out.set(callId, notices.map((notice) => ({ notice, recovered: noticeRecovered(notice, m, false) })));
    }
    return out;
  }, [agent.messages]);
  const noticesBefore = useSameData(noticesNow);
  const renderToolCall = React.useCallback(
    (call: AgentToolCall) => {
      const node = renderCall(call);
      const notices = noticesBefore.get(call.id);
      if (!notices) return node;
      return (
        <>
          {notices.map(({ notice, recovered }, i) => (
            <NoticeRow key={`notice-${i}`} notice={notice} recovered={recovered} />
          ))}
          {node}
        </>
      );
    },
    [renderCall, noticesBefore],
  );

  // A saved proposed plan gets T3 Code's action: the next turn carries it out.
  const { setInteractionMode } = agent;
  const renderAfterContent = React.useCallback(
    (message: AgentMessage, last: boolean) => {
      const edits = inSetup ? renderEditedFiles(message) : null;
      const plan = message.proposedPlan ? message.plan?.trim() : "";
      if (!plan) return edits;
      return (
        <>
          {edits}
          <React.Suspense
            fallback={
              <SkeletonStatus
                label={msg("shared.agent.ui_loading")}
                className="rounded-2xl border border-border/80 bg-card/70 p-4 sm:p-5"
              >
                <Bone className="h-6 w-2/5" />
                <div className="mt-4 space-y-3">
                  <Bone className="h-3.5 w-11/12" />
                  <Bone className="h-3.5 w-full" />
                  <Bone className="h-3.5 w-3/5" />
                </div>
              </SkeletonStatus>
            }
          >
            <ProposedPlanCard planMarkdown={plan}>
              {last && (
                <RunPlanButton
                  disabled={activeBusy || rewinding || !maySend}
                  onRun={() => {
                    if (refusesCli()) return;
                    // In plan mode the CLI would only plan again.
                    setInteractionMode("default");
                    sendWithPicks(joinWritten([PLAN_IMPLEMENTATION_PROMPT_PREFIX, byModel(plan)]));
                  }}
                />
              )}
            </ProposedPlanCard>
          </React.Suspense>
        </>
      );
    },
    [inSetup, renderEditedFiles, rewinding, activeBusy, maySend, refusesCli, sendWithPicks, setInteractionMode],
  );
  // A turn that another tab or the time before a reload started still runs on the server.
  const chatWorks =
    activeBusy || (shownChatId !== null && store.serverActivity.busy.has(shownChatId));
  const openedDevice = useAgentDevices(
    webChat ? null : agentConversationId,
    chatWorks,
    agent.messages.at(-1)?.toolCalls,
  );
  const renderBeforeAnswer = React.useCallback(
    (message: AgentMessage, last: boolean) =>
      message.startSteps || hasCliTurnParts(message) ? (
        <>
          {message.startSteps && (
            <StartSteps
              steps={message.startSteps}
              streaming={last && chatWorks}
            />
          )}
          {hasCliTurnParts(message) && (
            <CliTurnParts
              message={message}
              streaming={last && activeBusy}
            />
          )}
        </>
      ) : null,
    [activeBusy, chatWorks],
  );
  const forkedFrom =
    (agent.conversationId &&
      (store.conversations.find((c) => c.id === agent.conversationId)?.forkedFrom ??
        forkSources[agent.conversationId])) ||
    null;
  const ownFrom = forkedFrom ? ownTurnsFrom(agent.messages, forkedFrom.userTurns) : 0;
  const forkSourceId = forkedFrom?.id ?? null;
  // Each update of a running turn makes a new `pickConversation`; the turns must not draw again for it.
  const { pick } = useStableHandlers({ pick: pickConversation });
  const openForkSource = React.useMemo(
    () => (forkSourceId === null ? null : () => pick(forkSourceId)),
    [forkSourceId, pick],
  );
  const forked = forkedFrom !== null;
  const forkedNotice = React.useMemo(
    () => forked && <ForkedNotice onOpenSource={openForkSource ?? undefined} />,
    [forked, openForkSource],
  );
  const renderBeforeUser = React.useCallback(
    (index: number) => {
      const change = changedModels.get(index);
      return (
        <>
          {index === ownFrom && forkedNotice}
          {change && (
            <ModelChangedNotice
              fromModel={modelDisplayName(change.from, catalogAll)}
              toModel={modelDisplayName(change.to, catalogAll)}
            />
          )}
        </>
      );
    },
    [changedModels, catalogAll, ownFrom, forkedNotice],
  );
  const answered = useSameData(
    React.useMemo(
      () => agent.messages.map((_, index) => answeredQuestion(agent.messages, index)),
      [agent.messages],
    ),
  );
  const answeredAt = React.useCallback((index: number) => answered[index] ?? null, [answered]);
  const rollbackBlocked = !maySend || rollbackRefused(cliCaps, rollsBack);

  // A script with a card in it stands apart with that card, so the group cannot fold it away.
  const isStepCall = React.useCallback(
    (call: AgentToolCall) =>
      isPlainStep(call) && !(isCodeRun(call) && subagentCalls.get(call.id)?.some(isScriptCard)),
    [isPlainStep, isScriptCard, subagentCalls],
  );
  const stepKind = React.useCallback((call: AgentToolCall) => getToolKind(call.tool), []);
  const stepLabel = React.useCallback(
    (call: AgentToolCall) =>
      toolStepLabel(call, getToolRenderer(call.tool)?.summary?.(call) ?? null),
    [],
  );
  const approvalId = agent.pendingApprovals[0]?.id ?? computer.pending[0]?.id ?? null;
  const inputId = agent.pendingInputs[0]?.requestId ?? null;
  const moment = React.useMemo(
    () =>
      openingChat
        ? null
        : chatMoment({
            chat: String(chatView.key),
            status: agent.status,
            approval: approvalId,
            input: inputId,
            messages: agent.messages,
            stepLabel,
          }),
    [openingChat, chatView.key, agent.status, approvalId, inputId, agent.messages, stepLabel],
  );
  // The Subagents tab reads the chat's subagents (SKY-1341).
  // Each streamed token gives new messages; the lister keeps its last list while the calls stay the
  // same, so the tab does not publish and render again on every token.
  const [subagentLister] = React.useState(stableSubagentLister);
  const subagentItems = React.useMemo(
    () => subagentLister(agent.messages),
    [subagentLister, agent.messages],
  );
  const agentStopAllSubagents = agent.stopAllSubagents;
  // The row renderers can change often; the source calls the newest ones through this ref. The tab's
  // finished turns draw again only when the source is new, so it also publishes when data that the
  // renderers draw changes.
  const subagentRenderers = React.useRef({ renderToolCall, isStepCall, stepLabel });
  React.useEffect(() => {
    subagentRenderers.current = { renderToolCall, isStepCall, stepLabel };
  });
  const stoppableSubagents = React.useMemo(
    () =>
      subagentItems
        .filter((item) => subagentStoppable(item.call))
        .map((item) => item.call.id)
        .join(" "),
    [subagentItems, subagentStoppable],
  );
  // Pi runs its built-in slash commands only in its own terminal, so the
  // composer runs the ones that fit a hosted chat on this panel's controls
  // (SKY-604). /model and /thinking list what the model menu lists.
  const localModels = React.useMemo(
    () => localMenu.models?.filter((m) => m.available !== false),
    [localMenu.models],
  );
  const slashModels = localModels ?? catalogModels;
  // The model menu's `available`: the full side list, so an empty shortlist
  // still names the first side row, as the chip does.
  const localAvailable = React.useMemo(
    () =>
      (localMenu.allModels ?? localMenu.models)?.filter((m) => m.available !== false) ?? [],
    [localMenu.allModels, localMenu.models],
  );
  // The model that the chip names runs the turn, so its source is the one that must pay for a review.
  const { shown: shownBalance } = useBalance();
  const cliUsage = useLastCliUsage();
  const turnModel =
    slashPick ??
    menuDefaultModel(localMenu.models, localModels ? localAvailable : slashModels)?.value ??
    null;
  const turnRow = pickSource?.find((m) => m.value === turnModel);
  const turnKey = savedKeyOf(turnRow, localMenu.side);
  // A layout effect runs before the agent hook's effects, which start the queued turns.
  React.useLayoutEffect(() => {
    turnKeyRef.current = turnKey;
  }, [turnKey]);
  const canAutoReview = autoReviewAvailable({
    cli: hostCliProvider(turnModel),
    account: turnAccount(chatAccounts.data, turnModel, cliPicks),
    capabilities: localMenu.capabilities?.get(turnModel ?? ""),
    cliUsage,
    row: turnRow,
    balance: shownBalance,
    keySpent: turnKey !== null && spentKeys.has(turnKey),
    now: Date.now(),
  });
  if (canAutoReview !== autoReview) setAutoReview(canAutoReview);
  // /model offers what the model menu lists: its featured shortlist (the
  // first 50 when the catalog flags none) and a current pick outside it.
  const slashMenuModels = React.useMemo(() => {
    if (localModels) return localModels;
    const featured = catalogModels.filter((m) => m.featured);
    const shown = featured.length ? featured : catalogModels.filter((m) => !m.byok_provider).slice(0, 50);
    const rows = [...shown, ...catalogModels.filter((m) => m.byok_provider)];
    const extra =
      slashPick && !rows.some((m) => m.value === slashPick)
        ? catalogModels.find((m) => m.value === slashPick)
        : undefined;
    return extra ? [extra, ...rows] : rows;
  }, [localModels, catalogModels, slashPick]);
  // Named from the list the composer's model chip names it from.
  const turnModels = React.useMemo(() => subagentTurnModels(agent.messages), [agent.messages]);
  const subagentDefaults = React.useMemo(
    () => subagentFallbacks(turnModels, (id) => modelDisplayName(id, pickSource)),
    [turnModels, pickSource],
  );
  const slashCommands = React.useMemo(() => {
    const effective =
      slashPick ??
      (cliKnown
        ? menuDefaultModel(localMenu.models, localModels ? localAvailable : slashModels)?.value
        : null) ??
      null;
    const current = slashModels.find((m) => m.value === effective);
    const efforts = slashEfforts(effective, slashModels);
    // As the model menu shows it: a local CLI model checks the level it runs,
    // so a saved level above the model's top checks the top.
    const shownEffort =
      current && isHostCliModelId(current.value)
        ? cliEffort(agent.reasoningEffort, efforts)
        : liveEffort(agent.reasoningEffort);
    const hasMessages = !openingChat && agent.messages.length > 0;
    const forkable = canFork && agent.messages.at(-1)?.role === "assistant";
    const others = setupChat
      ? []
      : store.conversations.filter((c) => c.id !== agent.conversationId);
    const desktop = typeof window !== "undefined" && "skynetDesktop" in window;
    // Pi's own order and names. A command the chat cannot run now is hidden,
    // not left out: a typed call then shows an error instead of going to the
    // agent as text.
    const commands: SlashCommand[] = [
      { name: "settings", description: msg("agent.slash.settings"), icon: Gear },
      {
        name: "model",
        argHint: "<model>",
        description: msg("agent.slash.model"),
        icon: Cpu,
        picker: true,
        current: effective ?? undefined,
        options: slashMenuModels.map((m) => ({
          value: m.value,
          label: modelDisplayName(m.value, slashModels),
          icon: <ProviderLogo slug={modelProviderSlug(m.value)} size={16} />,
        })),
      },
      {
        name: "thinking",
        argHint: "<level>",
        description: msg("agent.slash.thinking"),
        icon: Brain,
        picker: true,
        hidden: !efforts.length,
        current: shownEffort ?? "default",
        options: [
          { value: "default", label: msg("agent.model_menu.effort_default"), icon: <Brain /> },
          ...efforts.map((e) => ({ value: e, label: effortLabel(e), icon: <Brain /> })),
        ],
      },
      {
        name: "export",
        description: msg("agent.slash.export"),
        icon: DownloadSimple,
        hidden: !hasMessages,
      },
      // Pi shares a GitHub gist; here it opens the chat's Share dialog, as the header's Share link does.
      {
        name: "share",
        description: msg("agent.slash.share"),
        icon: ShareNetwork,
        hidden: setupChat || !agent.conversationId || !hasMessages,
      },
      { name: "copy", description: msg("agent.slash.copy"), icon: Copy, hidden: !hasMessages },
      {
        name: "name",
        argHint: "<name>",
        description: msg("agent.slash.name"),
        icon: PencilSimple,
        needsText: true,
        hidden: setupChat || !agent.conversationId,
      },
      // A CLI's chat keeps its own /loop: the text goes to the CLI as it is.
      ...(effective && isHostCliModelId(effective)
        ? []
        : [
            {
              name: "loop",
              argHint: msg("chat_schedule.slash_hint"),
              description: msg("chat_schedule.slash"),
              icon: Repeat,
              needsText: true,
              hidden: setupChat,
            },
          ]),
      {
        name: "side",
        aliases: ["btw"],
        argHint: msg("side_chats.command_hint"),
        description: msg("side_chats.command"),
        icon: ChatsCircle,
        needsText: true,
        hidden: !sideChats,
      },
      {
        name: "secret",
        description: msg("agent.slash.secret"),
        icon: Key,
        hidden: setupChat || !isLocalMode(),
      },
      // Pi's name stays a typed alias; the menu shows one row, as the app says "chats".
      {
        name: "chat",
        aliases: ["session"],
        description: msg("agent.slash.chat"),
        icon: ChartBar,
        hidden: !hasMessages,
      },
      { name: "hotkeys", description: msg("agent.slash.hotkeys"), icon: Keyboard },
      {
        name: "fork",
        description: msg("agent.slash.fork"),
        icon: GitFork,
        hidden: !forkable,
        notice: forkable ? undefined : msg("agent.fork.no_response"),
      },
      {
        name: "clone",
        description: msg("agent.slash.clone"),
        icon: CopySimple,
        hidden: !forkable,
      },
      {
        name: "login",
        description: msg("agent.slash.login"),
        icon: SignIn,
        hidden: setupChat,
      },
      {
        name: "logout",
        description: msg("agent.slash.logout"),
        icon: SignOut,
        hidden: setupChat,
      },
      { name: "new", description: msg("agent.slash.new"), icon: Plus, hidden: setupChat },
      {
        name: "compact",
        argHint: "<instructions>",
        description: msg("agent.slash.compact"),
        icon: ArrowsInLineVertical,
        // Shown while a reply streams too: a run then waits for the reply to end.
        hidden: !hasMessages,
      },
      {
        name: "resume",
        argHint: "<chat>",
        description: msg("agent.slash.resume"),
        icon: ClockCounterClockwise,
        hidden: !others.length,
        labelsOnly: true,
        options: others.map((c) => ({
          value: c.id,
          label: cutLabel(c.title || msg("agent.slash.untitled")),
        })),
      },
      { name: "reload", description: msg("agent.slash.reload"), icon: ArrowClockwise },
      // Closing the last window quits the app through its normal shutdown.
      { name: "quit", description: msg("agent.slash.quit"), icon: Power, hidden: !desktop },
    ];
    return commands;
  }, [
    slashPick,
    agent.reasoningEffort,
    agent.conversationId,
    agent.messages,
    canFork,
    store.conversations,
    localMenu.models,
    cliKnown,
    localModels,
    localAvailable,
    slashModels,
    slashMenuModels,
    sideChats,
    setupChat,
    openingChat,
    locale,
  ]);

  const toolNames = useToolNames(agent.messages, agent.conversationId);
  const pendingApprovalKey = [...pendingApprovalIds].join(" ");
  const waitingSubagents = [...agent.pendingApprovals, ...agent.pendingInputs]
    .flatMap((request) => request.parentId ?? [])
    .join(" ");
  React.useEffect(() => {
    const source: SubagentsSource = {
      items: subagentItems,
      renderToolCall: (call) => subagentRenderers.current.renderToolCall(call),
      isStepCall: (call) => subagentRenderers.current.isStepCall(call),
      toolNames,
      stepKind,
      stepLabel: (call) => subagentRenderers.current.stepLabel(call),
      formatElapsed,
      // While a picked chat loads, these are the subagents of the chat before it.
      canStop: (call) => !openingChat && stoppableSubagents.split(" ").includes(call.id),
      isWaiting: (call) => waitingSubagents.split(" ").includes(call.id),
      stop: (id) => void agentStopSubagent(id),
      stopAll: () => void agentStopAllSubagents(),
      defaults: subagentDefaults,
      shells: openingChat ? shellItems.map((s) => ({ ...s, canStop: false })) : shellItems,
      renderShell: (shell) => (
        <CommandBox
          command={shell.command}
          output={shell.output ?? ""}
          exitCode={shell.exitCode}
          isError={shell.state === "failed"}
        />
      ),
    };
    publishSubagents(source);
    return () => unpublishSubagents(source);
  }, [
    subagentItems,
    stoppableSubagents,
    waitingSubagents,
    pendingApprovalKey,
    confirmedUploadCalls,
    reopenedCards,
    writeBefore,
    noticesBefore,
    toolNames,
    stepKind,
    agentStopSubagent,
    agentStopAllSubagents,
    subagentDefaults,
    shellItems,
    openingChat,
  ]);

  const modelMenuRef = React.useRef<ModelMenuHandle>(null);
  const setAgentModel = agent.setModel;
  const pickModel = React.useCallback(
    (model: string | null) => {
      setAgentModel(model);
      listPickedCli(model);
    },
    [setAgentModel],
  );
  // The same rule as a pick in the model menu: a level or fast mode
  // the new model does not take goes back to its default.
  const chooseModel = (value: string) => {
    setAgentModel(value);
    const picked = slashModels.find((m) => m.value === value);
    const levels = effortsFor(value, slashModels);
    const effort = liveEffort(agent.reasoningEffort, levels);
    const kept = picked && supportsEffortSlider(picked) && effort !== null && levels.includes(effort);
    agent.setReasoningEffort(kept ? effort : null);
    const cliRow = isHostCliModelId(value);
    if (agent.fastMode && !slashKeepsFast(value, picked, cliRow)) agent.setFastMode(false);
    if (agent.ultrafastMode && !value.startsWith("openrouter/")) agent.setUltrafastMode(false);
  };
  const localChat = isLocalMode() && !setupChat && !webChat && localMenu.side === "local";
  const newChatFallback = useNewChatModel({
    folder: localFolder,
    chat:
      localChat && !openingChat && agent.conversationId === null && agent.messages.length === 0
        ? agent.sessionKey
        : null,
    models: cliKnown && localAvailable.length > 0 ? localAvailable : null,
    model: agent.model,
    choose: chooseModel,
  });
  const linkModel = cliModel ?? savedModel;
  const linkRepo = shownWorkspace?.provider === "github" ? shownWorkspace.repository : undefined;
  const showsDraft = isLocalMode() && !setupChat && pathname === CHAT_PATH;
  React.useEffect(() => {
    if (!showsDraft) return;
    showLinkDraft({ prompt: draft, repo: linkRepo, model: linkModel });
    return () => showLinkDraft(null);
  }, [showsDraft, draft, linkRepo, linkModel]);
  // The chat to share. The dialog closes when another chat opens, and does not go on to that chat.
  const [sharing, setSharing] = React.useState<string | null>(null);
  if (sharing !== null && (openingChat || sharing !== agent.conversationId)) setSharing(null);
  const modelMenuLists = {
    models: localMenu.models,
    allModels: localMenu.allModels,
    keyModels: localMenu.side ? undefined : keyModels,
    side: localMenu.side,
    // The Web side has no CLI list, but a running sign-in can still be cancelled there.
    cliModels: (localMenu.cliList || localMenu.cancelAntigravity) && {
      state: localMenu.cliList ?? ("ready" as const),
      onRetry: () => localMenu.reload?.(),
      pickName: localMenu.pickName,
      notes: localMenu.notes,
      onCancelAntigravity: localMenu.cancelAntigravity,
      onRetryAntigravity: localMenu.retryAntigravity,
    },
  };
  const sideTranscript = { renderToolCall, isStepCall, stepKind, stepLabel };
  const thinking = slashCommands.find((command) => command.name === "thinking" && !command.hidden);
  const composerKeys = useComposerKeys({
    levels: thinking?.options?.map(({ value }) => value) ?? [],
    current: thinking?.current,
    onLevel: (level) => agent.setReasoningEffort(level === "default" ? null : level),
    openEffort: () => modelMenuRef.current?.open("effort"),
    toggleModels: () => modelMenuRef.current?.toggle(),
  });
  const modelMenuNode = (
    <>
      {openingChat ? (
        <BarBone />
      ) : (
        <span ref={composerKeys.effortRef} className="contents">
          <ComposerModelMenu
            openRef={modelMenuRef}
            value={agent.model}
            onChange={pickModel}
            effort={agent.reasoningEffort}
            onEffortChange={agent.setReasoningEffort}
            fast={agent.fastMode}
            onFastChange={agent.setFastMode}
            ultrafast={agent.ultrafastMode}
            onUltrafastChange={agent.setUltrafastMode}
            {...modelMenuLists}
            accounts={
              cliProvider && (cliAccount || cliAccountsFailed)
                ? {
                    rows: chatAccountRows(cliProvider, chatAccounts.data, cliAccount),
                    current: cliAccount?.current?.id ?? null,
                    note: chatAccountNote(cliProvider, chatAccounts.data, cliAccount),
                    onRetry: cliAccount ? undefined : chatAccounts.reload,
                    onPick: (id) => setCliAccount(cliProvider, id),
                    onManage: () => openSettingsTo("clis", cliProvider),
                  }
                : undefined
            }
          />
        </span>
      )}
      <ConfirmDialog
        open={deletingChat !== null}
        onOpenChange={(open) => !open && setDeletingChat(null)}
        variant="danger"
        title={msg("auto.features.agent.panel.components.conversationdrawer.delete_title")}
        description={msg("auto.features.agent.panel.components.conversationdrawer.delete_body")}
        confirmLabel={msg("auto.features.agent.panel.components.conversationdrawer.delete")}
        cancelLabel={msg("auto.features.agent.panel.components.conversationdrawer.cancel")}
        onConfirm={() => void confirmDelete()}
      />
      <AddSecretDialog
        open={addingSecret}
        onOpenChange={setAddingSecret}
        takenNames={(drafts.pastedSecrets.get(draftId) ?? []).map(({ name }) => name)}
        onAdd={(secret) =>
          drafts.pastedSecrets.set(draftId, [...(drafts.pastedSecrets.get(draftId) ?? []), secret])
        }
        onAddReference={
          storeSecret && mayReference
            ? async (name, place) => {
                try {
                  const { file } = await engineCall<{ file: string }>(
                    "requests",
                    "storeReference",
                    agentConversationId,
                    place,
                  );
                  const text = secretReference(name, file);
                  setDraftOf(draftId, (prev) => (prev ? `${prev}\n${text}` : text));
                  return true;
                } catch {
                  return false;
                }
              }
            : undefined
        }
      />
      {!webChat && engineOn && (
        <FloatingDevice
          chatId={agentConversationId}
          opened={openedDevice}
          onOpenTab={(ref) => openPaneTab({ kind: "devices", ref, preview: false })}
        />
      )}
      {!webChat && engineOn && (
        <FloatingBrowser
          chatId={agentConversationId}
          onOpenTab={() => openPaneTab({ kind: "browser", ref: null, preview: false })}
        />
      )}
      {worktreeQuestion}
      {forkPlaceQuestion}
      {startedThere && (
        <MovedChatDialog
          key={startedThere.id}
          chatId={startedThere.id}
          machine={startedThere.name}
          open
          onOpenChange={(open) => !open && setStartedThere(null)}
        />
      )}
    </>
  );
  const runSlash = React.useCallback(
    (command: SlashCommand, arg: string, fromMenu: boolean, typed: TypedText) => {
      // A CLI's own name for a command ("/clear") runs the one of this app ("/new").
      const name = command.as ?? command.name;
      const unavailable = () =>
        toast.error(formatMsg("agent.slash.unavailable", { command: `\u2066/${command.name}\u2069` }));
      switch (name) {
        case "plan":
          setInteractionMode("plan");
          return;
        case "secret":
          setAddingSecret(true);
          return;
        case "changes":
        case "terminal":
          if (!openPaneTab({ kind: name, ref: null, preview: false })) unavailable();
          return;
        case "background":
          if (!openPaneTab({ kind: "subagents", ref: null, preview: false })) unavailable();
          return;
        case "theme":
          openSettingsTo("account");
          return;
        case "sound":
          openSettingsTo("notifications");
          return;
        case "providers":
          openSettingsTo("providers");
          return;
        case "folder":
          if (localFolder) toast.info(`\u2066${localFolder}\u2069`);
          else unavailable();
          return;
        case "hooks":
          if (localFolder) showHooksCard();
          else unavailable();
          return;
        case "stop_terminals": {
          // Only the terminals of this chat, and not its subagents.
          const running = shellItems.filter((s) => s.state === "running" && s.canStop);
          if (!running.length) toast.info(msg("agent.slash.no_terminals"));
          for (const shell of running) void agentStopSubagent(shell.id);
          return;
        }
        case "delete":
          if (agent.conversationId) setDeletingChat(agent.conversationId);
          else unavailable();
          return;
        case "fast":
          requestAnimationFrame(() => modelMenuRef.current?.open("models"));
          return;
        case "usage":
          openSettingsTo("usage");
          return;
        case "mcp":
          openSettingsTo("connectors");
          return;
        case "model":
        case "thinking": {
          if (!arg) {
            // After the slash menu's keypress, so the menu keeps the focus it takes.
            requestAnimationFrame(() => modelMenuRef.current?.open(name === "model" ? "models" : "effort"));
            return;
          }
          const value = resolveSlashOption(arg, command.options ?? []);
          if (!value) {
            toast.error(
              formatMsg("agent.slash.pick_value", { command: `\u2066/${command.name}\u2069` }),
            );
            return;
          }
          if (name === "thinking") {
            agent.setReasoningEffort(value === "default" ? null : value);
            return;
          }
          chooseModel(value);
          listPickedCli(value);
          return;
        }
        case "new":
          // The CLIs drop this text; here it waits in the new chat.
          if (typed.text) addToChat(null, typed);
          handleNewConversation();
          return;
        case "name":
          if (!arg || !agent.conversationId) {
            toast.error(msg("agent.slash.name_needed"));
            return;
          }
          void store.rename(agent.conversationId, arg);
          return;
        case "side":
          if (!sideChats || !agent.conversationId) unavailable();
          else if (!arg) toast.error(msg("side_chats.question_needed"));
          else if (!openPaneTab({ kind: "side-chats", ref: null, preview: false })) unavailable();
          else askSideChat(agent.conversationId, arg);
          return;
        case "loop": {
          if (!arg || setupChat) {
            toast.error(msg("chat_schedule.slash_needed"));
            return;
          }
          if (refusesCli()) return;
          // Plain words from the user, so the agent sets the loop up as for any other request.
          const text = formatMsg("chat_schedule.slash_message", { request: arg });
          // A send stops the reply that runs, so during one the request waits its turn.
          if (activeBusy) agent.midTurn.queue(text);
          else agent.send(text);
          return;
        }
        case "copy": {
          const last = agent.messages.findLast((m) => m.role === "assistant" && m.content.trim());
          if (!last) return;
          navigator.clipboard.writeText(last.content).then(
            () => toast.success(msg("agent.slash.copied")),
            () => toast.error(msg("clipboard.copy_failed")),
          );
          return;
        }
        case "export":
          downloadChatMarkdown(
            agent.messages,
            store.conversations.find((c) => c.id === agent.conversationId)?.title,
          );
          return;
        case "compact":
          agent.compact(arg);
          return;
        case "share":
          setSharing(agent.conversationId);
          return;
        case "chat":
          agent.syncCost();
          showSessionCard();
          return;
        case "hotkeys":
          showHotkeysCard();
          return;
        case "fork":
        case "clone":
          void handleFork(agent.messages.length - 1);
          return;
        case "login":
        case "logout":
          openSettingsTo("clis");
          return;
        case "resume": {
          const value = labelsOnlyValue(command, arg, fromMenu);
          if (value === null) {
            toast.error(
              formatMsg("agent.slash.pick_value", { command: `\u2066/${command.name}\u2069` }),
            );
            return;
          }
          pickConversation(value);
          return;
        }
        case "reload":
          window.location.reload();
          return;
        case "quit":
          window.close();
          return;
        case "settings":
          setSettingsOpen(true);
          return;
      }
    },
    [
      agent,
      slashModels,
      handleNewConversation,
      handleFork,
      store,
      setSettingsOpen,
      openSettingsTo,
      showSessionCard,
      showHotkeysCard,
      showHooksCard,
      pickConversation,
      setupChat,
      setInteractionMode,
      localFolder,
      shellItems,
      agentStopSubagent,
      addToChat,
      refusesCli,
    ],
  );
  const confirmDelete = async () => {
    const id = deletingChat;
    setDeletingChat(null);
    if (!id) return;
    // As the sidebar's delete: the stream stops first, as a running turn would save to the chat.
    const gone = await removeChat(id, (chat) => {
      window.dispatchEvent(new CustomEvent(CONVERSATION_DELETED_EVENT, { detail: chat }));
      return store.remove(chat);
    });
    if (gone) toast.success(msg("auto.features.agent.panel.components.conversationdrawer.deleted"));
    else toast.error(msg("sidebar.chats.delete_failed"));
  };
  const slash = React.useMemo(() => {
    const ready = (commands: SlashCommand[]) =>
      openingChat
        ? commandsWhileOpening(commands, msg("shared.agent.ui_loading"))
        : rewinding
          ? commandsWhileOpening(commands, msg("agent.rewind.pending"))
          : commands;
    if (!cliProvider) return { commands: ready(slashCommands), run: runSlash };
    const cli = cliCommandList?.label ?? runCliLabel(cliProvider);
    const rows = cliCommandList?.commands ?? [];
    const commands = cliCommands(slashCommands, cliProvider, cli, rows, cliCommandTexts(cli));
    return {
      // A CLI too old for plan mode refuses the turn, and as text "/plan" would only be a message.
      commands: ready(
        cliCaps?.has("plan_mode")
          ? commands
          : commands.map((c) =>
              c.as === "plan"
                ? {
                    ...c,
                    as: undefined,
                    prefix: undefined,
                    hidden: true,
                    notice: formatMsg("agent.slash.unavailable", { command: `\u2066/${c.name}\u2069` }),
                  }
                : c,
            ),
      ),
      run: runSlash,
    };
  }, [slashCommands, runSlash, cliProvider, cliCommandList, cliCaps, rewinding, openingChat]);
  // A CLI compacts its own session, so its chat has the button only when the CLI has the command.
  const cliCompacts = slash.commands.some((c) => c.send && c.name === "compact");
  const shownCompact = React.useMemo<ContextCompactControls | null>(() => {
    if (!maySend) return null;
    if (!cliProvider) return contextCompact;
    if (!cliCompacts) return null;
    return {
      ...contextCompact,
      onCompact: () => void (refusesCli() || agentSend("/compact")),
      // A rewind in progress would take the sent command out of the chat.
      blocked: rewinding ? "turn" : contextCompact.blocked,
    };
  }, [maySend, cliProvider, cliCompacts, contextCompact, agentSend, refusesCli, rewinding]);
  // The engine refuses a whole change when one part of it is locked, so a locked part stays out.
  const modeLocked = useManagedPolicy("defaultRuntimeMode") !== null;
  const idleLocked = useManagedPolicy("idleCompaction", "compactIdleThreads") !== null;
  const backgroundLocked = useManagedPolicy("backgroundCompactionEnabled") !== null;
  const { compactIdle, compactInBackground, suggestions, openPanels, keepChatPlace, rawAudio } = useDevicePrefs();
  // A chat with no project keeps the chip, which is the way to pick one.
  const showsPlace =
    keepChatPlace || agent.messages.length === 0 || shownWorkspace?.provider !== "local";
  const engineSuggestion = useEngineSuggestion(agentConversationId, suggestions);
  usePictureTheme(agentConversationId);
  useEngineChatSettings(
    agentConversationId,
    modeLocked || modePending || projectMode ? undefined : PERMISSION_MODES[savedMode],
    idleLocked ? undefined : compactIdle,
    backgroundLocked ? undefined : compactInBackground,
  );
  useLinkedChats(agentConversationId);
  useOpenPanels(
    !webChat && !openingChat ? agentConversationId : null,
    openPanels,
    activeBusy,
    wizardCtx?.changesToggle ?? null,
  );
  const usedTokens = agent.contextUsage?.usedTokens ?? null;
  // Only Claude Code: the 70 minutes are the life of Claude's prompt cache. With messages in the tray
  // a new one goes before them, and one behind a compaction could not.
  const offersCompact =
    compactIdle &&
    cliProvider === "claude-code" &&
    cliCompacts &&
    !openingChat &&
    !rewinding &&
    !activeBusy &&
    !agent.error &&
    agent.pendingApprovals.length === 0 &&
    agent.pendingInputs.length === 0 &&
    !agent.midTurn.queued.length;
  const idleCompact = useIdleCompact(
    agent.sessionKey,
    offersCompact
      ? idleCompactAt(usedTokens, [
          agent.savedAt ? Date.parse(agent.savedAt) : null,
          ...agent.messages.map((m) => m.createdAt),
        ])
      : null,
  );

  const emptyState = openingChat ? (
    <ChatThreadSkeleton wait={loadWait} />
  ) : (
    <ChatGreeting
      name={
        isLocalMode() ? (linkedAccount?.linked ? linkedAccount.name : null) : session?.user?.name
      }
    />
  );

  const chatBody = (
    <div
      dir={dir}
      data-agent-chat
      {...WORKSPACE_AREAS.chat}
      className={cn(
        "relative flex min-w-0 flex-1 flex-col",
        // The schedule strip is a grid, so its list button is on the center line of the first schedule.
        // On a narrower phone the controls of a schedule wrap below its text, so the button stays at the top.
        "min-[340px]:[&_[data-testid=schedule-strip]]:grid min-[340px]:[&_[data-testid=schedule-strip]]:items-center min-[340px]:[&_[data-testid=schedule-strip]>ul]:contents [&_[data-testid=schedule-strip]]:grid-cols-[minmax(0,1fr)_auto] [&_[data-testid=schedule-strip]]:gap-y-0 [&_[data-testid=schedule-strip]>button]:col-start-2 [&_[data-testid=schedule-strip]>button]:row-start-1 [&_[data-testid=schedule-strip]_li]:col-start-1",
      )}
    >
      {isLocalMode() && <ChatAnnouncer moment={moment} />}
      {/* Floating, the chat's bar takes the header's place. */}
      {chatFloat && (
        <div className="flex h-9 shrink-0 items-center gap-2 px-3 text-[12.5px]">
          <span className="min-w-0 truncate font-medium">{msg("submit.agentic_ide.chat_tab")}</span>
          {streaming && !openingChat && agent.statusLabel && (
            <span className="min-w-0 truncate text-muted-foreground">{agent.statusLabel}</span>
          )}
          <span className="ms-auto flex shrink-0 items-center gap-0.5">
            <FloatButton
              label={msg(
                chatFloat.expanded
                  ? "submit.agentic_ide.minimize_chat"
                  : "submit.agentic_ide.expand_chat",
              )}
              onClick={() => chatFloat.onExpand(!chatFloat.expanded)}
            >
              {chatFloat.expanded ? (
                <CaretDown className="size-4" />
              ) : (
                <CaretUp className="size-4" />
              )}
            </FloatButton>
            <FloatButton label={msg("submit.agentic_ide.dock_chat")} onClick={chatFloat.onDock}>
              <ArrowsIn className="size-4" />
            </FloatButton>
          </span>
        </div>
      )}
      {wizardCtx?.changesToggle && !chatFloat && (
        <ChatHeader
          title={store.conversations.find((c) => c.id === agent.conversationId)?.title}
          forkedFrom={
            openingChat || !forkedFrom ? null : { title: forkedFrom.title, onOpen: openForkSource }
          }
          messages={openingChat ? [] : agent.messages}
          onRename={
            agent.conversationId && !openingChat
              ? (next) => void store.rename(agent.conversationId as string, next)
              : null
          }
          conversationId={openingChat ? null : (agent.conversationId ?? null)}
          workspace={wizardCtx.changesToggle}
          actions={
            <>
              <ChatIssues
                chat={webChat || openingChat ? null : shownChatId}
                onOpen={(issue) => openPaneTab({ kind: "issue", ref: issue, preview: false })}
              />
              <ProjectActionsMenu
                chat={webChat || openingChat ? null : shownChatId}
                project={shownWorkspace?.path}
                folder={localFolder}
              />
              {agentConversationId && !webChat && !openingChat && isKnownEngineChat(agentConversationId) && (
                <>
                  <HeaderGitActions
                    key={agentConversationId}
                    chatId={agentConversationId}
                    onOpenPull={(url) => openPaneTab({ kind: "pull-request", ref: url, preview: false })}
                  />
                  <MoveProjectMenu
                    chatId={agentConversationId}
                    current={shownWorkspace}
                    chats={store.conversations}
                    busy={activeBusy}
                    onMoved={(id, workspace) => void store.setWorkspace(id, workspace)}
                  />
                </>
              )}
            </>
          }
        />
      )}
      {agent.conversationId ? (
        <ChatShareDialog
          conversationId={agent.conversationId}
          open={sharing !== null}
          onOpenChange={(open) => !open && setSharing(null)}
        />
      ) : null}

      <RewindDialog
        open={rewindDialog.open}
        files={rewindDialog.files}
        changes={rewindDialog.plan}
        again={rewindDialog.again}
        onConfirm={rewindDialog.onConfirm}
        onClose={rewindDialog.onClose}
      />

      <ComputerUseBar
        // Stop ends every chat's access, so the bar stays while a chat loads, without the old chat's app.
        app={openingChat ? null : computer.using?.name}
        access={computer.access}
        className={cn(CHAT_COLUMN, "mt-1.5 shrink-0")}
      />

      {/* Minimized, the floating chat keeps its thread mounted, so its scroll place survives and its height can ease. */}
      <div
        className={cn(
          !chatFloat
            ? "contents"
            : cn(
                "flex min-h-0 flex-col overflow-hidden border-y transition-[height,opacity,visibility,border-color] duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none",
                chatFloat.expanded
                  ? "visible h-[min(50vh,440px)] border-border/70 opacity-100"
                  : "invisible h-0 border-transparent opacity-0",
              ),
        )}
      >
        <AgentThread
          column
          className="overscroll-contain"
          streaming={shownStreaming && !openingChat}
          isEmpty={openingChat || agent.messages.length === 0}
          emptyState={emptyState}
          openKey={openingChat ? null : agent.conversationId}
          followKey={agent.messages.filter((m) => m.role === "user" && !m.hidden).length}
          scrollDeps={[
            agent.messages.length,
            agent.messages[agent.messages.length - 1]?.content,
            agent.messages[agent.messages.length - 1]?.toolCalls?.length,
            agent.messages[agent.messages.length - 1]?.thinkingSegments?.at(-1)?.reasoning,
            agent.statusLabel,
            agent.pendingApprovals.map((pa) => pa.id).join(","),
            agent.pendingInputs.map((p) => p.requestId).join(","),
            agent.lateInputs.map((p) => p.requestId).join(","),
            agent.promptSuggestions.length,
          ]}
          overlay={
            openingChat
              ? undefined
              : (scrollBox) => <UserMessageRail items={railItems} scrollBox={scrollBox} />
          }
        >
          {!openingChat && (
            <ChatSourceContext.Provider value={webChat ? "hosted" : "local"}>
              <MediaUrlContext.Provider value={resolveChatMediaUrl}>
                <LineCommentLinkContext.Provider value={wizardCtx?.viewChanges ?? null}>
                  <SkillsContext.Provider value={shownSkills}>
                    <UiActionsContext.Provider value={uiActions}>
                      <ChatFileLinks
                        chatId={agentConversationId}
                        folder={webChat ? null : localFolder}
                        messages={agent.messages}
                      >
                        <ChatTranscript
                          toolNames={toolNames}
                          cliAccountText={cliAccountText}
                          key={chatView.key}
                          find
                          findEntries={findEntries}
                          onCite={citeText}
                          onAskSide={sideChats ? askSideAbout : undefined}
                          messages={agent.messages}
                          streaming={shownStreaming}
                          editAndResend={(index, content, tags) => {
                            if (refusesCli(tags)) return false;
                            const sent = withPicks(content);
                            return agent.editAndResend(index, sent, tagsAfter(content, tags, sent));
                          }}
                          renderBeforeUser={renderBeforeUser}
                          answeredQuestion={answeredAt}
                          renderToolCall={renderToolCall}
                          isStepCall={isStepCall}
                          stepKind={stepKind}
                          stepLabel={stepLabel}
                          renderAfterContent={renderAfterContent}
                          renderBeforeAnswer={renderBeforeAnswer}
                          animatePairs
                          onFork={canFork ? (index) => void handleFork(index) : undefined}
                          renderReplyAction={isLocalMode() ? renderReadAloud : undefined}
                          onRewind={rollbackBlocked ? undefined : (index) => void rewind(index)}
                          rewindDisabled={rewindBusy || rewindWorks}
                          rewindFrom={ownFrom}
                          editable={!rollbackBlocked && !rewinding}
                          renderCompaction={renderCompaction}
                          compacting={
                            agent.compacting?.reason === "threshold" ? (
                              <CompactionHold
                                history={agent.messages}
                                summarizedTurns={agent.compacting.summarizedTurns}
                                startedAt={agent.compacting.startedAt}
                              />
                            ) : undefined
                          }
                          trailing={
                            <>
                              {ownFrom === agent.messages.length && forkedNotice}
                              <CompactionStatus
                                active={Boolean(agent.compacting)}
                                latest={
                                  agent.messages[latestCompactionIndex(agent.messages)]?.compaction
                                    ?.createdAt ?? null
                                }
                              />
                              <AnimatePresence>
                                {agent.compacting?.reason === "manual" && (
                                  <CompactionHold
                                    key="compacting"
                                    history={agent.messages}
                                    summarizedTurns={agent.compacting.summarizedTurns}
                                    startedAt={agent.compacting.startedAt}
                                    header
                                  />
                                )}
                              </AnimatePresence>
                              {sessionCardOpen && (
                                <SessionStatsCard
                                  stats={sessionStats(agent.messages, agent.contextUsage)}
                                  onClose={closeSessionCard}
                                />
                              )}
                              {hotkeysCardOpen && (
                                <HotkeysCard
                                  onClose={closeHotkeysCard}
                                  onChangeKeys={() => openSettingsTo("code")}
                                />
                              )}
                              {hooksCardOpen && cliProvider && localFolder && (
                                <HooksCard
                                  provider={cliProvider}
                                  folder={localFolder}
                                  account={cliAccount ? (cliAccount.current?.id ?? null) : "first"}
                                  onClose={closeHooksCard}
                                />
                              )}
                              {asked &&
                                !rewinding &&
                                !streaming &&
                                agent.pendingApprovals.length === 0 &&
                                !agent.error && (
                                  <fieldset disabled={!maySend} className="contents">
                                    <AskQuestions
                                      key={askedKey}
                                      title={asked.title}
                                      questions={asked.questions}
                                      answers={askAnswers}
                                      onAnswersChange={(answers) => setAskState({ key: askedKey, answers })}
                                      onSubmit={(answers) =>
                                        sendWithPicks(answersMessage(asked.questions, answers))
                                      }
                                      onDecline={() => sendWithPicks(DECLINED_ANSWER)}
                                      hint={msg("agent.choices.hint")}
                                    />
                                  </fieldset>
                                )}
                              {agent.goal && agent.goal.objective.trim() && <GoalLine goal={agent.goal} working={activeBusy} />}
                              <fieldset disabled={!maySend} className="contents">
                                {pendingInput && (
                                  <UserInputCard
                                    key={pendingInput.requestId}
                                    request={pendingInput}
                                    late={inputLate}
                                    answers={inputAnswerList}
                                    step={inputStep}
                                    files={inputFiles}
                                    onChange={(answers, step) =>
                                      setInputState(pendingInput.requestId, answers, step)
                                    }
                                    onSubmit={(answers) => sendInput(answers)}
                                  />
                                )}
                                {/* A CLI can ask several approvals at once; each card answers its own call. */}
                                {agent.pendingApprovals.map((pa) => (
                                  <ApprovalCard
                                    key={pa.id}
                                    payload={pa}
                                    onResolve={(approved, choice) => agent.confirmApproval(pa.id, approved, choice)}
                                    onCancel={() => agent.cancelApproval(pa.id)}
                                  />
                                ))}
                              </fieldset>
                              <ComputerAccessCards requests={computer.pending} />
                              {agent.reconnect && (
                                <ReconnectingNotice
                                  attempt={agent.reconnect.attempt}
                                  maxAttempts={agent.reconnect.maxAttempts}
                                />
                              )}
                              {(agent.error || worktreeError) && !rewinding && (
                                <ChatErrorBanner
                                  // A new key for each capacity failure starts its countdown again.
                                  key={agent.capacityFailures}
                                  message={(agent.error || worktreeError)!}
                                  // The chat's own retries fail in silence.
                                  shake={errorIsNew && agent.capacityFailures <= 1}
                                  retryInSeconds={
                                    agent.errorCode === CAPACITY_ERROR_CODE &&
                                    agent.capacityFailures > 0
                                      ? capacityRetryDelay(agent.capacityFailures - 1)
                                      : undefined
                                  }
                                  retryLabel={msg(
                                    "auto.features.agent.panel.components.generalistpanel.error_retry",
                                  )}
                                  onRetry={
                                    !maySend ||
                                    !agent.error ||
                                    agent.errorCode === I18N_KEY.BILLING_INSUFFICIENT_FUNDS
                                      ? undefined
                                      : retryWithPicks
                                  }
                                  action={
                                    agent.errorCode === I18N_KEY.BILLING_INSUFFICIENT_FUNDS ? (
                                      <RetryIconButton
                                        label={msg("billing.action.add_funds")}
                                        icon={Wallet}
                                        onClick={() => openSettingsTo("billing")}
                                        className={CHAT_ERROR_ICON_BUTTON_CLASS}
                                      />
                                    ) : undefined
                                  }
                                />
                              )}
                            </>
                          }
                        />
                      </ChatFileLinks>
                    </UiActionsContext.Provider>
                  </SkillsContext.Provider>
                </LineCommentLinkContext.Provider>
              </MediaUrlContext.Provider>
            </ChatSourceContext.Provider>
          )}
        </AgentThread>
      </div>

      <div className={openingChat ? "hidden" : "contents"}>
        <TodoProgressPanel
          key={agent.conversationId ?? "new"}
          messages={agent.messages}
          streaming={streaming}
          waiting={
            agent.pendingApprovals.length > 0 ||
            agent.pendingInputs.length > 0 ||
            agent.compacting !== null
          }
          tasks={runningTasks(
            { items: subagentItems, shells: shellItems },
            listTurn(agent.messages),
          )}
          onOpenTasks={() => openSubagents(null)}
          className={CHAT_COLUMN}
        />
        {agent.conversationId && !setupChat && (
          <GuestStrip
            key={`guest-${agent.conversationId}`}
            chatId={agent.conversationId}
            className={CHAT_COLUMN}
          />
        )}
        {agent.conversationId && !setupChat && (
          <ScheduleStrip
            key={`schedules-${agent.conversationId}`}
            conversationId={agent.conversationId}
            streaming={streaming}
            onOpenChat={pickConversation}
            className={CHAT_COLUMN}
          />
        )}
        {webChat && !setupChat && (
          <div className={CHAT_COLUMN}>
            <CloudCostNotice key={agentConversationId} chatId={agentConversationId} workspace={shownWorkspace} />
          </div>
        )}
        {webChat &&
          !setupChat &&
          agentConversationId !== null &&
          shownWorkspace?.provider === "github" &&
          shownWorkspace.repository && (
            <div className={CHAT_COLUMN}>
              <WorkspaceChanges
                key={agentConversationId}
                chatId={agentConversationId}
                repositories={[
                  { repository: shownWorkspace.repository, branch: shownWorkspace.branch ?? null },
                  ...(shownWorkspace.extras ?? []),
                ]}
                busy={activeBusy}
              />
              {/* The switch approves pushes, and the web account link of the Mac app is closed for that. */}
              {!isLocalMode() && (
                <PullRequestFollowUps
                  key={`follow-up-${agentConversationId}`}
                  chatId={agentConversationId}
                  busy={activeBusy}
                  options={{
                    model: savedModel ?? undefined,
                    reasoning_effort: liveEffort(agent.reasoningEffort) ?? undefined,
                    locale,
                  }}
                />
              )}
            </div>
          )}
        {!webChat &&
          !setupChat &&
          agentConversationId !== null &&
          shownWorkspace?.provider === "local" &&
          shownWorkspace.path && (
            <div className={CHAT_COLUMN}>
              <WorkspaceChanges
                local
                key={agentConversationId}
                chatId={agentConversationId}
                repositories={[{ repository: shownWorkspace.path, branch: null }]}
                busy={activeBusy}
              />
              <PullRequestFollowUps
                key={`follow-up-${agentConversationId}`}
                chatId={agentConversationId}
                busy={activeBusy}
                options={{
                  model: savedModel ?? undefined,
                  reasoning_effort: liveEffort(agent.reasoningEffort) ?? undefined,
                  locale,
                  trust_mode: trustMode,
                }}
              />
            </div>
          )}
      </div>
      <div ref={composerRef} className="shrink-0">
        <LinkedDraftNote className={CHAT_COLUMN} chat={agentConversationId} draft={draft} />
        <ReadAloudDock className={CHAT_COLUMN} />
        {engineAccount && (
          <CliVersionNote account={engineRows.find((row) => row.account === engineAccount)} className={CHAT_COLUMN} />
        )}
        <AgentSignInAddress account={askingAccount} className={CHAT_COLUMN} />
        {newChatFallback && (
          <FallbackModelNote fallback={newChatFallback} models={localAvailable} onUse={chooseModel} className={CHAT_COLUMN} />
        )}
        {agentConversationId !== null && !webChat && (
          <ForceStopNote key={agentConversationId} chatId={agentConversationId} stopped={!activeBusy} className={CHAT_COLUMN} />
        )}
        {agentConversationId !== null && !webChat && (
          <EngineResumeNote
            key={`resume:${agentConversationId}`}
            chatId={agentConversationId}
            stopped={!activeBusy}
            className={CHAT_COLUMN}
          />
        )}
        {agentConversationId !== null && !webChat && (
          <EngineQueue
            key={`queue:${agentConversationId}`}
            chatId={agentConversationId}
            onKeepEdit={(text) => drafts.addToChat(agentConversationId, { text, modelTags: [], modelParts: [] })}
            className={CHAT_COLUMN}
          />
        )}
        <ChatHandoff chatId={agentConversationId} className={CHAT_COLUMN}>
        <Composer
          // Claude's composer dock: the chat column's box, with no rule above it.
          className={cn(CHAT_COLUMN, "border-t-0")}
          chatKey={draftId}
          disabled={startingDraft === draftId || !maySend}
          editorDocs={drafts.editorDocs}
          pastedSecrets={drafts.pastedSecrets}
          storeSecret={storeSecret}
          focusKey={focusKey + citeFocus}
          value={draft}
          streamingHue={hue}
          onChange={changeDraft}
          onUpdate={setDraft}
          onHold={holdShownDraft}
          onTakeBack={({ media, comments }) => {
            chatMedia.adopt(media, draftId);
            for (const comment of comments) wizardCtx?.addLineComment?.(comment);
          }}
          modelTags={modelTags}
          modelParts={modelParts}
          onSubmit={() => handleSubmit(idleCompact?.on)}
          onSubmitInBackground={
            !setupChat && !openingChat && agent.conversationId === null && agent.messages.length === 0
              ? () => handleSubmit(false, "background")
              : undefined
          }
          onSubmitAndGo={
            setupChat || openingChat
              ? undefined
              : (to, sent) => (sent ? leaveChat(to) : handleSubmit(idleCompact?.on, to))
          }
          onStop={maySend ? agent.stop : undefined}
          placeholder={
            !maySend
              ? msg("phone_access.read_only.chat")
              : lineComments.length > 0
              ? formatMsg("agent.line_comments.send_with", { count: lineComments.length })
              : msg(
                  // Hidden wizard kickoff turns run before the user types, so they do not count.
                  !openingChat && !agent.messages.some((m) => m.role === "user" && !m.hidden)
                    ? "agent.generalist.first_placeholder"
                    : "auto.features.agent.panel.components.generalistpanel.literal.5",
                )
          }
          sendsEmpty={lineComments.length > 0 || chatMedia.tiles.length > 0}
          addMenuItems={
            // Local features add one keyed row each. With no row, the button opens the file picker directly.
            isLocalMode() && engineOn
              ? [
                  <CopyPromptLink
                    key="prompt-link"
                    prompt={draft}
                    repo={linkRepo}
                    model={linkModel}
                  />,
                  snapShot.item,
                ]
              : undefined
          }
          media={{
            items: chatMedia.tiles,
            onRemove: chatMedia.remove,
            onReplace: isLocalMode() && engineOn ? chatMedia.replace : undefined,
            progress: (
              <React.Fragment key={`uploads-${draftId}`}>
                <SnapSources names={chatMedia.tiles.map(({ name }) => name)} />
                {/* The composer keys the row of files beside it by the draft alone. */}
                <UploadProgress uploads={chatMedia.uploads(draftFiles)} />
              </React.Fragment>
            ),
          }}
          chips={
            (rewinding || lineComments.length > 0) && (
              <>
                {rewinding && (
                  <p role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <Spinner now className="size-3.5 shrink-0" />
                    {msg("agent.rewind.pending")}
                  </p>
                )}
                {lineComments.length > 0 && (
                  <QueuedComments
                    comments={lineComments}
                    onOpen={(c) => wizardCtx?.viewChanges?.(c.path, undefined, lineCommentId(c))}
                    onRemove={wizardCtx?.removeLineComment}
                    onEdit={wizardCtx?.updateLineComment}
                  />
                )}
              </>
            )
          }
          mentions={wizardCtx?.repoPaths ?? undefined}
          folderFiles={folderFiles}
          stash={stash}
          skills={localSkills}
          models={mentionModels}
          chats={mentionChats}
          // The old chat's running turn must not take the message as a mid-turn one.
          streaming={activeBusy && !openingChat}
          midTurn={openingChat ? undefined : composerMidTurn}
          noPlanMode={webChat || (cliCaps ? !cliCaps.has("plan_mode") : Boolean(cliModel) && !isHostCliModelId(cliModel))}
          acceptsMidTurn={acceptsMidTurn}
          slash={slash}
          suggest={
            openingChat
              ? undefined
              : {
                  messages: agent.messages,
                  model: agent.model,
                  chatId: agent.conversationId,
                  // T3 Code shows a local CLI's prompt suggestion as the composer's ghost hint.
                  provided: agent.promptSuggestions[0] ?? engineSuggestion.text,
                  agentSuggests: engineSuggestion.inEngine,
                }
          }
          barStart={
            // As in Claude, the project, place and branch stay in the bar for the whole chat, also with no project.
            // While a picked chat loads, the chip and the model menu would still change the chat before it.
            !setupChat &&
            (openingChat ? (
              <BarBone />
            ) : (
              <>
                {showsPlace && (
                  <WorkspaceChip
                    chatId={agentConversationId ?? draftId}
                    value={shownWorkspace}
                    onChange={changeWorkspace}
                    allowFolder={!webChat}
                    chats={store.conversations}
                    worktrees={{
                      setup: savedChat ? emptyChatWorktrees.setup : worktreeSetup,
                      previous: savedChat ? null : previousWorktree(store.conversations, shownWorkspace),
                      started:
                        agent.messages.length > 0 || (savedChat && !!shownWorkspace?.worktreePath),
                      onRefresh: savedChat ? emptyChatWorktrees.refresh : refreshWorktrees,
                    }}
                    // The Mac app's web account link is closed for environments, which hold the user's variables.
                    environment={
                      webChat && !isLocalMode()
                        ? {
                            value: environment.of(agentConversationId),
                            onChange: (id) => environment.change(agentConversationId, id),
                          }
                        : undefined
                    }
                  />
                )}
                {chatComputer && (
                  <ComputerChip computer={chatComputer} disabled={startingDraft === draftId} />
                )}
                {mcpScope.shown && (
                  <McpScopeButton {...mcpScope} onOpenSettings={() => openSettingsTo("connectors")} />
                )}
                {showsPlace &&
                  !webChat &&
                  agentConversationId !== null &&
                  shownWorkspace?.provider === "local" && (
                    <span ref={composerKeys.branchRef} className="contents">
                      <ChatBranchPicker
                        key={agentConversationId}
                        chatId={agentConversationId}
                        busy={activeBusy}
                      />
                    </span>
                  )}
              </>
            ))
          }
          barEnd={
            <>
              {!openingChat && <ChatContextUsage usage={agent.contextUsage} compact={shownCompact} />}
              {idleCompact && usedTokens !== null && <IdleCompactChip offer={idleCompact} tokens={usedTokens} />}
              {inPlanMode && !openingChat && (
                <TooltipButton tooltip={msg("agent.plan.leave")}>
                  <button
                    type="button"
                    aria-label={msg("agent.plan.leave")}
                    onClick={() => setInteractionMode("default")}
                    className="inline-flex h-7 shrink-0 items-center gap-1 rounded-soft bg-accent/60 px-2 text-xs text-foreground transition-colors duration-150 hover:bg-accent [@media(hover:none)_and_(pointer:coarse)]:h-11"
                  >
                    <ListChecks aria-hidden className="size-3.5" />
                    {msg("agent.plan.mode")}
                    <X aria-hidden className="size-3" />
                  </button>
                </TooltipButton>
              )}
              {/* Every agent screen, setup too: in Supervised mode the setup agent's file writes wait for approval. */}
              <ChatModeControl
                mode={trustMode}
                modes={chatModes.filter((each) => each === trustMode || allowedModes.includes(each))}
                policy={modePolicy}
                limits={modeLimits}
                onOpen={checkModeLimits}
                onChange={setTrustMode}
              />
              {modelMenuNode}
            </>
          }
          // Dataset files are read into rows first; every file then becomes
          // a file card in the composer. A hosted chat cannot take the rows,
          // so there a dataset is a plain file card.
          claimsFile={webChat ? undefined : isDatasetFile}
          // As the typed text does, files answer the question on screen.
          takesFiles={inputFiles.attach}
          // The media routes are on this Mac's backend, so a hosted chat's file card gives only its type and size.
          onMediaFiles={webChat ? undefined : chatMedia.addFiles}
          // An answer to a question is text, and two models can differ in what they take.
          onRecording={rawAudio && cliTakesAudio && !webChat && !pendingInput && modelTags.length === 0 ? chatMedia.addRecording : undefined}
          onOriginalFiles={webChat ? undefined : chatMedia.addOriginals}
          originals={webChat ? undefined : draftOriginals}
          // A file card gets its path only on Send, so it waits for the reply too.
          // A steered message is text only, so tagged models wait as well. An answer to a question takes no tag,
          // so it goes, and the tag in it is plain text.
          composeMidTurn={takesFiles ? composeMidTurn : undefined}
          mediaWaiting={chatMedia.tiles.length > 0 || draftFiles.length > 0 || (modelTags.length > 0 && (!pendingInput || inputLate))}
          // A message sent now would start a new chat, not go to the one that loads.
          sendBlocked={
            openingChat
              ? msg("shared.agent.ui_loading")
              : rewinding
                ? msg("agent.rewind.pending")
                : chatMedia.blocked(draftFiles)
          }
          // The file card in the draft shows the dataset, so nothing else opens (SKY-783).
          onAttachFile={attachComposerDataset}
          sendAriaLabel={msg("auto.features.agent.panel.components.generalistpanel.literal.6")}
          stopAriaLabel={msg("auto.features.agent.panel.components.generalistpanel.literal.7")}
        />
        </ChatHandoff>
      </div>

      <PresenceStrip active={shownStreaming && !openingChat} hue={hue} />
    </div>
  );

  return (
    <>
      {panelDock &&
        createPortal(
          <SubagentDefaultsContext.Provider value={subagentDefaults}>
            <SubagentItemsContext.Provider value={subagentItems}>{chatBody}</SubagentItemsContext.Provider>
          </SubagentDefaultsContext.Provider>,
          panelDock,
        )}

      <SubmitSplashOverlay show={submitSplash} />
      {snapShot.dialog}
      {sideChats && !openingChat && agent.conversationId && (
        <SideChatsHost
          chatId={agent.conversationId}
          folder={localFolder}
          wizardState={effectiveWizard}
          trustMode={trustMode}
          interactionMode={agent.interactionMode}
          pick={{ model: cliModel ?? agent.model, effort: agent.reasoningEffort }}
          cliAccounts={
            cliProvider && cliAccount?.current ? { ...cliPicks, [cliProvider]: cliAccount.current.id } : cliPicks
          }
          fast={agent.fastMode}
          ultrafast={agent.ultrafastMode}
          modelMenu={modelMenuLists}
          transcript={sideTranscript}
          formatElapsed={formatElapsed}
          onManageAccounts={(cli) => openSettingsTo("clis", cli)}
        />
      )}
    </>
  );
}

/** The place of a chip in the composer's bar, until the chat that it belongs to is there. */
function BarBone() {
  return <Bone className="h-7 w-28 rounded-soft any-pointer-coarse:h-[44px]" />;
}

/**
 * An icon button in the floating chat's bar.
 *
 * Args:
 *   label: The button's accessible name and tooltip.
 *   onClick: The button's action.
 *   children: The icon.
 */
function FloatButton({
  label,
  onClick,
  children,
}: {
  label: string;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <TooltipButton tooltip={label}>
      <button
        type="button"
        aria-label={label}
        onClick={onClick}
        className="flex size-7 items-center justify-center rounded-soft text-muted-foreground transition-colors duration-150 hover:bg-accent hover:text-foreground"
      >
        {children}
      </button>
    </TooltipButton>
  );
}
