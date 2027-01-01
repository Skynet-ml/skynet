/**
 * The features that a user sees. `decisions.json` puts T3's entries into `T3_FEATURES`, most useful first.
 * `OWN_FEATURES` are Skynet's: an update must never drop them.
 */
export type Screen =
  /**
   * `connected`: a mounted screen works in an engine chat, and its data and actions come from the engine, or it needs
   * nothing from the engine. `exists`: the screen is there, but Skynet's own code serves it and not the engine.
   */
  | { readonly state: "exists" | "connected"; readonly files: ReadonlyArray<string>; readonly lacks?: string }
  /** `place` is where it fits in Skynet, `reuse` names the shared components to build it from. */
  | { readonly state: "missing"; readonly place: string; readonly reuse: string };

export interface Feature {
  readonly name: string;
  readonly size: "small" | "medium" | "large";
  readonly ui: Screen;
  /** What the adapter refuses although the calls work. It keeps the feature a gap. */
  readonly refuses?: string;
  /** The conflict with a Skynet feature that the user must decide. */
  readonly question?: string;
}

/** Paths in this file are below this folder of the Skynet app. */
export const UI_ROOT = "frontend/src";

const exists = (files: string, lacks?: string): Screen => ({ state: "exists", files: files.split(" "), ...(lacks ? { lacks } : {}) });
const connected = (files: string, lacks?: string): Screen => ({ ...exists(files, lacks), state: "connected" }) as Screen;
const missing = (place: string, reuse: string): Screen => ({ state: "missing", place, reuse });

const panel = "features/agent-panel/components";
const agent = "shared/ui/agent";
const settings = "features/settings/components";
const sidebar = "features/sidebar/components";
const tabs = "features/artifacts/tabs";
const clis = "features/local-runtime/components";

export const T3_FEATURES = {
  "chat-turns": { name: "Send a message, watch the reply and its steps, stop it", size: "medium", ui: connected(`${panel}/GeneralistPanel.tsx ${agent}/agent-thread.tsx ${agent}/turn-activity.tsx ${panel}/EngineResumeNote.tsx features/thread-details/components/DetailsTab.tsx shared/layout/global-search.tsx`) },
  approvals: { name: "Approve or refuse a command, a file change or a tool", size: "small", ui: connected(`${panel}/ApprovalCard.tsx`) },
  questions: { name: "Answer the questions of an agent, also with files", size: "small", ui: connected(`${panel}/UserInputCard.tsx`) },
  "permission-modes": { name: "Permission mode of a chat", size: "small", ui: connected(`${panel}/ChatModeControl.tsx features/text-generation/components/ProjectRulesSection.tsx`) },
  "chat-list": { name: "Chat list: create, open, rename, archive, pin, delete, unread", size: "medium", ui: connected(`${sidebar}/SidebarMode.tsx ${sidebar}/ArchivedChatsDialog.tsx ${agent}/chat-link.tsx features/agent-panel/hooks/use-conversation-store.ts`) },
  accounts: { name: "CLI accounts: add, edit, remove, state, several for one CLI", size: "medium", ui: connected(`${clis}/CliAccounts.tsx ${clis}/CliAccountPicker.tsx ${clis}/CursorAccount.tsx ${clis}/UnfinishedSignIns.tsx`, "not proven: on a real Cursor account (the tests use a fake SDK and a fake Cursor server)") },
  models: { name: "Model picker, model options and favourites", size: "small", ui: connected(`${agent}/composer-model-menu.tsx ${clis}/CliModelSettings.tsx shared/lib/cli-model-prefs.ts`) },
  "queue-steer": { name: "Queue messages, change them, or steer the running turn", size: "small", ui: connected(`${agent}/pending-messages.tsx ${agent}/use-steer-queue.ts ${panel}/EngineQueue.tsx`) },
  "plan-mode": { name: "Plan mode, proposed plans and to-do lists", size: "small", ui: connected(`${panel}/ProposedPlanCard.tsx ${panel}/TodoProgressPanel.tsx`) },
  rewind: { name: "Go back to an earlier message, with or without the files", size: "small", ui: connected(`${agent}/rewind-dialog.tsx features/agent-panel/hooks/use-rewind.ts features/agent-panel/lib/edit-turn.ts`) },
  diffs: { name: "See the changes of a turn, a chat or a branch", size: "medium", ui: connected(`${panel}/WorkspaceChangesCard.tsx ${tabs}/changes-tab.tsx ${settings}/DiffDefaultRows.tsx`) },
  subagents: { name: "See and stop subagents", size: "medium", ui: connected(`${tabs}/subagents-tab.tsx ${agent}/subagent-model.tsx`) },
  "limit-usage": { name: "Limits of each account, with resets", size: "small", ui: connected("features/local-usage/components/LocalCliUsagePanel.tsx features/local-usage/components/UsageSources.tsx") },
  fork: { name: "Fork a chat from a message", size: "small", ui: connected(`${agent}/fork-button.tsx features/agent-panel/hooks/use-fork.ts ${tabs}/chat-family-rows.tsx`) },
  worktrees: { name: "Work in a git worktree, with setup and clean-up", size: "medium", ui: connected(`${panel}/ChatBranchPicker.tsx ${panel}/WorktreeControls.tsx ${panel}/PullRequestCheckoutDialog.tsx features/local-engine/components/EngineGitCard.tsx ${settings}/EngineWorktreeRows.tsx ${settings}/WorktreeSettings.tsx features/text-generation/components/ProjectRulesSection.tsx ${panel}/HeaderFolderActions.tsx features/thread-details/components/WorktreeSetup.tsx`) },
  attachments: { name: "Images and files in a message, and media in a reply", size: "small", ui: connected(`${agent}/file-attachments.ts ${agent}/chat-images.tsx ${agent}/markdown-media.tsx`) },
  "cli-switch": { name: "Continue a chat with another CLI or account", size: "medium", ui: connected(`${clis}/CliAccountPicker.tsx ${clis}/CliPicker.tsx ${panel}/CliTurnParts.tsx`) },
  "mcp-servers": { name: "MCP servers and their sign-in", size: "medium", ui: connected(`features/connectors/components/McpConnectionsList.tsx features/connectors/components/LocalMcpServers.tsx features/connectors/components/EngineMcpServers.tsx ${panel}/McpSignInNotice.tsx features/connectors/components/CodexApprovals.tsx features/mcp-scope/components/McpScopeButton.tsx ${panel}/McpSignInNotice.tsx`) },
  "pull-request-review": { name: "Pull requests: list, review, comment, checks, merge", size: "large", ui: connected("features/pull-requests/components/PullRequestsPage.tsx features/pull-requests/components/OpenPull.tsx features/artifacts/tabs/pull-request-tab.tsx") },
  "git-actions": { name: "Commit, push, pull and create a pull request in one step", size: "medium", ui: connected("features/local-engine/components/EngineGitCard.tsx features/local-engine/components/EngineCommitDialog.tsx features/local-engine/components/EnginePublishDialog.tsx") },
  "pull-request-links": { name: "Link pull requests to a chat, watch them, act on a change", size: "medium", ui: connected(`features/local-engine/components/EngineLinkedPulls.tsx ${panel}/PullRequestDetails.tsx ${panel}/PullRequestFollowUps.tsx`) },
  terminal: { name: "Terminal in the chat's folder", size: "small", ui: connected(`${tabs}/terminal-tab.tsx ${tabs}/terminal-keys.ts shared/ui/xterm-view.tsx`) },
  "chat-search": { name: "Search all chats and inside one chat", size: "small", ui: connected(`shared/layout/global-search.tsx ${agent}/chat-find-bar.tsx`) },
  files: { name: "Browse, search, read and edit project files", size: "medium", ui: connected("features/submit/agentic-ide/review/local-files.tsx features/local-engine/project-files.ts features/agent-panel/components/chat-file-links.tsx") },
  "background-work": { name: "Background commands and tasks, with live output", size: "medium", ui: connected(`${tabs}/tasks-tab.tsx ${agent}/background-state.tsx`) },
  goals: { name: "Goals of a CLI", size: "small", ui: connected(`${panel}/CliTurnParts.tsx`) },
  compaction: { name: "Compact a chat, now or when it is idle", size: "small", ui: connected(`${panel}/IdleCompactChip.tsx ${agent}/context-meter.tsx`) },
  "slash-commands": { name: "Slash commands and skills in the composer", size: "small", ui: connected(`${agent}/slash-commands.ts ${agent}/skill-mentions.ts features/agent-panel/lib/cli-command-tables.ts features/agent-panel/components/AddSecretDialog.tsx`) },
  skills: { name: "Skills of the CLIs: list and switch off", size: "small", ui: connected("features/settings/components/InstalledSkills.tsx features/settings/hooks/use-skill-switch.ts features/local-runtime/hooks/use-local-skills.ts") },
  "cli-install": { name: "Install, update and add CLIs, also from the ACP registry", size: "medium", ui: connected(`${clis}/ProviderSetup.tsx ${clis}/EngineInstall.tsx shared/ui/provider-logo.tsx features/local-usage/components/CliUpdateControls.tsx ${clis}/OwnAgentForm.tsx ${clis}/AgentModelServers.tsx ${clis}/AgentSignInAddress.tsx ${clis}/RemoveEngineInstall.tsx`) },
  import: { name: "Import chats that the CLIs made outside the app", size: "small", ui: connected("features/agent-panel/components/SessionImportDialog.tsx") },
  "reply-suggestions": { name: "Suggested next message", size: "small", ui: connected(`${agent}/suggestion-ghost.tsx ${agent}/use-next-prompt.ts`) },
  notifications: { name: "Notify when a chat is done or needs an answer", size: "small", ui: connected(`${settings}/NotificationsTab.tsx shared/hooks/use-completion-notification.ts`) },
  "organise-chats": { name: "Settle, snooze, tag, group and sort chats", size: "medium", ui: connected("features/organise-chats/components/OrganisedChats.tsx features/organise-chats/components/OrganiseMenuItems.tsx features/organise-chats/components/ChatListSection.tsx features/settings/components/SidebarLinkRows.tsx") },
  "project-actions": { name: "Project actions and t3.json: run, preview, setup, stop", size: "small", ui: connected("features/artifacts/components/ProjectActionsMenu.tsx features/artifacts/tabs/terminal-tab.tsx") },
  "delegate-work": { name: "Agents start, read and steer other chats", size: "medium", ui: connected(`${tabs}/subagents-tab.tsx ${tabs}/chat-family-rows.tsx ${agent}/automatic-turn.ts`) },
  "scheduled-tasks": { name: "Scheduled tasks and webhooks", size: "medium", ui: connected("features/agent-panel/components/SchedulesDialog.tsx features/agent-panel/components/ScheduleStrip.tsx features/agent-panel/components/engine-schedules/EngineTaskList.tsx", "not proven: a webhook address from outside and its hold while the computer is offline, with the live services of T3 Connect (the test uses T3's real relay code with fake Clerk and Cloudflare; see local-engine/docs/OWN_RELAY.md)") },
  "side-chats": { name: "Side chat (/btw, /side) that does not disturb the main chat", size: "medium", ui: connected(`${tabs}/side-chats-tab.tsx features/agent-panel/components/SideChatsHost.tsx ${agent}/selection-cite.tsx ${settings}/ChatTab.tsx`) },
  browser: { name: "Built-in browser with tabs, profiles, sizes and import", size: "medium", ui: connected(`${tabs}/browser-tab.tsx ${tabs}/server-browser.tsx ${tabs}/browser-new-tab.tsx ${tabs}/browser-import.tsx features/artifacts/components/FloatingBrowser.tsx ${settings}/BrowserSettings.tsx`, "not proven: the preview tunnel between two real computers, a download in the real desktop app, and the browser of the engine with a real browser (the tests use fakes)") },
  "browser-agent": { name: "Agents use the browser and record it", size: "medium", ui: connected(`${tabs}/browser-tab.tsx ${settings}/BrowserSettings.tsx`, "not proven: an answer of an agent to a dialog of a page in the running desktop app (the tests use fakes)") },
  issues: { name: "Issues: list, read, create, comment, link to a chat", size: "large", ui: connected("features/issues/components/IssuesPage.tsx features/issues/components/OpenIssue.tsx features/issues/components/ChatIssues.tsx features/issues/components/IssueTrackers.tsx") },
  "source-control-accounts": { name: "Sign in to GitHub, GitLab and others, publish a repository", size: "medium", ui: connected("features/connectors/components/SourceControlSection.tsx features/local-engine/components/EnginePublishDialog.tsx features/connectors/components/HostLoginDialog.tsx features/settings/components/StarRow.tsx features/pull-requests/components/AppAccessNote.tsx", "the GitHub App sign-in shows only with the client id of a registered GitHub App, and no app exists yet. Not proven on a real host") },
  "text-generation": { name: "Titles, branch names and commit texts by a chosen model", size: "small", ui: connected(`features/text-generation/components/TextGenerationSetting.tsx features/text-generation/components/TextRulesSetting.tsx features/text-generation/components/GeneratorsSetting.tsx ${panel}/ConversationDrawer.tsx`) },
  "usage-cost": { name: "Tokens and cost by model, project and period", size: "medium", ui: connected("features/local-usage/components/TokenUsage.tsx features/local-usage/components/OwnPrices.tsx features/local-usage/components/PublicPrices.tsx features/local-usage/components/UsageAccess.tsx") },
  keybindings: { name: "Change keyboard shortcuts", size: "medium", ui: connected(`features/keybindings/components/KeybindingsSection.tsx features/keybindings/components/KeybindingsHost.tsx ${panel}/HotkeysCard.tsx`, "not proven: the keys in a page of the real desktop app") },
  "command-search": { name: "Command palette and navigation by keyboard", size: "small", ui: connected("shared/layout/global-search.tsx shared/layout/shell-nav-controls.tsx shared/layout/history-swipe.tsx") },
  composer: { name: "Composer: drafts, stash, history, quotes, formatted text", size: "small", ui: connected(`${agent}/composer.tsx ${agent}/draft-stash.tsx ${agent}/selection-cite.tsx`) },
  "chat-display": { name: "How a chat looks: steps, width, details, math, time", size: "small", ui: connected(`${settings}/ChatTab.tsx features/thread-details/components/DetailsTab.tsx ${settings}/ChatDisplayRows.tsx`) },
  "html-renders": { name: "Agents show HTML visuals and MCP apps in the chat", size: "medium", ui: connected("features/artifacts/components/EngineVisual.tsx features/artifacts/components/VisualApp.tsx features/artifacts/components/VisualPage.tsx features/artifacts/hooks/use-picture-theme.ts", "on purpose, a page that an agent draws (not an MCP app) cannot load from a plain http address, which T3 lets it do (apps/server/src/http.ts:98): the engine and the API of Skynet answer on such an address of this computer. An MCP app loads from each http origin that it declares, as in T3. Not proven: an app that uses the camera, the microphone or the location") },
  "voice-input": { name: "Voice input, with local or cloud models", size: "medium", ui: connected(`${agent}/use-dictation.ts ${agent}/dictation-cleanup.ts features/voice-words/components/VoiceWordsSetting.tsx ${agent}/engine-dictation.ts features/voice-input/components/DictationSourceSettings.tsx features/voice-input/components/CleanUpSettings.tsx features/voice-input/components/CompanyKeyRow.tsx features/voice-input/components/DictationTest.tsx ${settings}/VoiceRows.tsx ${settings}/ChatTab.tsx`, "not proven on a real speech service or a real model of the engine") },
  secrets: { name: "Give an agent a secret in a private card, also from 1Password", size: "medium", ui: connected(`${panel}/AgentRequestCards.tsx ${panel}/SecretRequestCard.tsx ${panel}/AddSecretDialog.tsx features/connectors/components/SecretSourcesSection.tsx features/local-engine/secret-place.tsx features/local-runtime/components/CliSettingsFields.tsx`, "not proven on a real 1Password") },
  workflows: { name: "Workflows: agents, steps and approvals in one run", size: "large", ui: connected("features/workflows/components/WorkflowsPage.tsx features/workflows/components/ChatRun.tsx features/workflows/components/CliWorkflows.tsx features/artifacts/tabs/workflow-tab.tsx") },
  "open-in-editor": { name: "Open a file or folder in an editor or in Finder", size: "small", ui: connected("shared/ui/agent/open-in-editor-items.tsx shared/ui/agent/file-actions.tsx features/open-in-editor/components/EditorSettingRow.tsx") },
  "pop-out": { name: "Open a chat in its own window", size: "medium", ui: connected("features/pop-out/components/ChatPopOutItem.tsx features/pop-out/components/AwayChat.tsx shared/layout/pop-out-shell.tsx") },
  "read-aloud": { name: "Read replies aloud", size: "medium", ui: connected("features/read-aloud/components/ReadAloudParts.tsx features/read-aloud/store.ts features/read-aloud/reader.ts features/read-aloud/engine-player.ts features/read-aloud/components/EngineVoiceRows.tsx", "not proven on a real voice service or a real voice model") },
  "review-guides": { name: "A guide that explains a pull request in reading order", size: "medium", ui: connected("features/review-guides/components/PullGuide.tsx features/review-guides/components/ReviewGuidesSetting.tsx") },
  "keep-awake": { name: "Keep the Mac awake while agents work, and less load", size: "small", ui: connected(`${settings}/UpkeepSettings.tsx ${settings}/BackgroundActivityRows.tsx features/keep-awake/components/LoadNotice.tsx features/local-usage/components/HostLoadNotice.tsx`, "the low power mode of a Windows computer, a phone or a browser page: T3's own clients do not know it either, and they report nothing (T3 apps/desktop DesktopLowPowerMode.ts, apps/web/src/lib/backgroundActivityReporter.ts:125). The desktop app reads it on a Mac and on Linux. Not proven on a real Mac or a real Linux computer in Low Power Mode") },
  storage: { name: "Clean up old worktrees, files and data", size: "small", ui: connected(`${settings}/UpkeepSettings.tsx ${settings}/EngineCleanupRows.tsx`) },
  devices: { name: "Agents use iOS and Android simulators and devices", size: "large", ui: connected("features/artifacts/tabs/devices-tab.tsx features/devices/components/DevicesPane.tsx features/devices/components/DevicesSection.tsx", "the exact look of Apple's products in the 3D view: T3's models have no licence to copy them (apps/web/src/components/device/models/sources.json), so Skynet draws its own plain shapes; not proven: on a real simulator or device (the tests use a fake hub)") },
  "snap-shot": { name: "Capture a window and attach it to the draft", size: "medium", ui: connected(`features/snap-shot/use-snap-shot.tsx features/snap-shot/components/CaptureRows.tsx features/snap-shot/components/ShortcutConfig.tsx`, "not proven: a capture in the running desktop app, and the whole capture, also its shortcut, on a real Windows and a real Linux computer") },
  "remote-machines": { name: "Use chats of another computer: links, SSH, T3 Connect", size: "large", ui: connected(`${settings}/LocalEngineRow.tsx features/phone-access/components/PhoneAccessSection.tsx features/computer-links/components/ComputerLinksSection.tsx features/computer-links/components/InviteDialog.tsx features/computer-links/components/ThisComputerRows.tsx features/computer-links/components/SshComputers.tsx features/computer-links/components/SshAddDialog.tsx features/computer-links/components/SshPromptDialog.tsx features/computer-links/components/WslAdd.tsx features/computer-links/components/WslOnly.tsx features/computer-links/components/LinkedChatsDialog.tsx features/computer-links/components/LinkedWorkDialogs.tsx features/computer-links/components/LinkedPortsDialog.tsx features/agent-panel/components/ComputerChip.tsx features/computer-links/components/LinkedStartDialog.tsx ${settings}/LinkedMacsSection.tsx features/t3-connect/components/ConnectSection.tsx features/t3-connect/components/JoinNotice.tsx features/t3-connect/components/JoinDialog.tsx features/computer-links/components/AccountComputers.tsx features/computer-links/components/AccountConnectDialog.tsx features/agent-panel/components/ProjectCopyDialog.tsx features/agent-panel/components/WorkspaceChip.tsx ${panel}/FolderBrowser.tsx`, "in the browser of another device: not while the engine runs only in WSL, and not over the public address of T3 Connect, because its tunnel forwards only T3's port (local-engine/src/connect.ts:313); not proven: on a real phone, with two real computers, with the live services of T3 Connect (the test uses T3's real relay code with fake Clerk and Cloudflare; see local-engine/docs/OWN_RELAY.md), with a real SSH server, and on real Windows with WSL") },
  "machine-handoff": { name: "Move a chat with its files to another machine", size: "large", ui: connected("features/machine-handoff/components/ChatHandoffItem.tsx features/machine-handoff/components/MoveChatHost.tsx features/machine-handoff/components/ChatHandoff.tsx features/machine-handoff/components/MovedChatDialog.tsx features/machine-handoff/components/HandoffRequestCard.tsx features/machine-handoff/components/ThereComposer.tsx features/machine-handoff/components/ThereServers.tsx", "not proven: with two real computers, and over a real SSH connection") },
  "guest-links": { name: "Share a live chat with a guest", size: "medium", ui: connected("features/agent-panel/components/ChatShareDialog.tsx features/agent-panel/components/GuestLinkPanel.tsx features/agent-panel/components/GuestStrip.tsx features/t3-connect/components/GuestLinksSetting.tsx", "not proven: with the live services of T3 Connect (the test uses T3's real relay code with fake Clerk and Cloudflare; see local-engine/docs/OWN_RELAY.md)") },
  "outside-agents": { name: "Other apps use the chats over MCP", size: "medium", ui: connected(`features/outside-apps/components/OutsideAppsSection.tsx ${settings}/ConnectedMcpApps.tsx`, "not proven: an app in the cloud, which needs the live services of T3 Connect (local-engine/docs/OWN_RELAY.md)") },
  appearance: { name: "Themes, fonts, contrast and window look", size: "medium", ui: connected(`${settings}/ColorThemeControl.tsx ${settings}/InterfaceFonts.tsx ${settings}/CodeTab.tsx ${settings}/ModsTab.tsx features/agent-theme/use-agent-theme.ts features/agent-theme/lib/row-layout.ts features/agent-panel/components/chat-row-marks.tsx`, "not proven: an agent's style sheet in the running app") },
  "prompt-links": { name: "A link that opens a draft", size: "small", ui: connected("features/prompt-links/components/CopyPromptLink.tsx features/prompt-links/components/LinkedDraftNote.tsx features/prompt-links/components/OpenPromptLink.tsx features/prompt-links/components/RememberApp.tsx app/new/page.tsx app/new/open-link.ts", "not proven: the page on the hosted site, which needs a deploy, and a link in the real desktop app") },
  diagnostics: { name: "Process, memory and error information", size: "medium", ui: connected("features/diagnostics/components/DiagnosticsSection.tsx", "not proven: T3's monitor in the Windows and Linux builds, which nobody compiled") },
  "ask-for-help": { name: "Let an agent investigate a problem in the app, send feedback", size: "small", ui: connected("features/ask-for-help/components/HelpHost.tsx features/ask-for-help/components/HelpDialog.tsx features/agent-panel/components/ReportRequestCard.tsx features/settings/components/AgentReportsRow.tsx", "not proven: the feedback route on Skynet's hosted server") },
  onboarding: { name: "First start: check a CLI, import projects and chats", size: "medium", ui: connected("features/experience/components/IntakeHost.tsx features/experience/components/ProjectImportStop.tsx features/local-runtime/components/ProviderSetup.tsx") },
  accessibility: { name: "Screen reader and keyboard focus", size: "medium", ui: connected(`features/accessibility/components/ChatAnnouncer.tsx ${settings}/ChatTab.tsx shared/layout/app-shell.tsx`) },
  language: { name: "Language of the app", size: "small", ui: connected("shared/ui/language-switcher.tsx") },
  "desktop-behaviour": { name: "Questions before quit, delete or close, menu bar, badge", size: "small", ui: connected("features/desktop-behaviour/components/DesktopBehaviourRows.tsx features/desktop-behaviour/components/QuitNoticeHost.tsx") },
  "app-update": { name: "Update the app and the engine without lost work", size: "medium", ui: connected(`features/app-update/components/AppUpdate.tsx ${settings}/ContinueChatsRow.tsx features/text-generation/components/ProjectRulesSection.tsx`, "an update that installs itself on Windows and Linux: it waits for the public key in desktop/update-key.json, and until then Help opens the download page; not proven: an installation of an update on a real Windows or Linux computer, and a real preview version, because no one published one") },
  licences: { name: "Licences of the parts that other people made", size: "small", ui: connected(`${settings}/LicencesDialog.tsx`, "not proven: with the licence files of a full engine bundle") },
  "broadcast-mode": { name: "Broadcast mode: cover private text on the screen", size: "medium", ui: connected(`features/broadcast-mode/components/BroadcastCover.tsx ${settings}/PrivacyTab.tsx`) },
  "home-widgets": { name: "Widgets for the phone's home screen, made by an agent", size: "large", ui: connected("features/home-widgets/components/HomeWidgetsSection.tsx", "a phone that shows the widgets: only T3's phone app can, on a paired phone or through a real T3 Connect service") },
  wrapped: { name: "Wrapped: a summary of a period", size: "small", ui: connected("features/wrapped/components/WrappedSection.tsx features/wrapped/components/CursorUsageSwitch.tsx", "not proven: the use of a real Cursor account") },
  "background-service": { name: "Keep the engine running after the app closes", size: "medium", ui: connected("features/background-service/components/BackgroundService.tsx", "not proven: in a packaged, signed app, on a real Linux computer, and on a real Windows computer, also the uninstaller that removes the task (desktop/build/installer.nsh)") },
  "custom-frontends": { name: "Use another front end on the engine", size: "medium", ui: connected("features/custom-frontends/components/CustomFrontendSetting.tsx", "not proven: a page that signs in to T3 Connect by itself with the public settings of the app. Clerk accepts a live key only on its own domain (local-engine/docs/OWN_RELAY.md)") },
  "managed-policy": { name: "Rules of an administrator for all users of a machine", size: "medium", ui: connected(`features/managed-policy/components/ManagedRow.tsx features/app-update/components/AppUpdate.tsx features/computer-links/components/ComputerLinksSection.tsx ${panel}/GeneralistPanel.tsx ${panel}/SideChatsHost.tsx`) },
  telemetry: { name: "Choice for telemetry and for an own trace server", size: "small", ui: connected(`${settings}/PrivacyTab.tsx features/telemetry/components/TelemetryRow.tsx features/telemetry/components/TraceServerSettings.tsx`, "a receiver: Skynet sends usage data only to the address in APP_DATA_RECEIVER_URL, and no release sets one") },
} as const satisfies Record<string, Feature>;

export type FeatureId = keyof typeof T3_FEATURES;

export interface OwnFeature {
  readonly name: string;
  readonly where: string;
  /** Entry ids of T3, or `cli:*` style prefixes. A change in one of them flags this feature. Empty: T3 is not involved. */
  readonly dependsOn: ReadonlyArray<string>;
}

const turns = ["command:message.dispatch", "item:dynamic_tool"];
const table = "part:packages/provider-acp/src/server/sessionConfig.ts#";

export const OWN_FEATURES: ReadonlyArray<OwnFeature> = [
  { name: "Automatic account switch at a limit", where: "local-engine/src/account-policy.ts", dependsOn: ["command:provider.switch", "account-field:usageLimits", "account-field:instanceId", "account-field:driver", "setting:autoResumeLimitedThreads", "setting:snoozeLimitedThreads", "setting:fallbackModelSelection"] },
  { name: "Sign-in in Skynet's own terminal", where: "local-engine/src/providers.ts, features/local-runtime/components/HostLoginTerminal.tsx", dependsOn: ["rpc:provider.auth.start", "rpc:provider.auth.respond", "rpc:provider.auth.subscribe", "account-field:auth", "rpc:terminal.open", "part:apps/server/src/provider/ClaudeAuth.ts#*", "part:users of ProviderAuthFlow"] },
  { name: "Usage readers for CLIs that T3 cannot read", where: "local-engine/src/usage.ts", dependsOn: ["cli:*", "account-field:usageLimits", "setting:usageLimitSources"] },
  { name: "Reply suggestions for the CLIs for which T3 has none", where: "local-engine/src/suggestions.ts, shared/ui/agent/use-next-prompt.ts", dependsOn: ["rpc:orchestration.subscribePromptSuggestion", "setting:promptSuggestionsEnabled", "part:users of offerablePromptSuggestion"] },
  { name: "Hide model options with `role: \"mode\"`, which can switch approvals off", where: "local-engine/src/models.ts, local-engine/src/plan-mode.ts", dependsOn: ["model-option:select", "model-option:boolean", `${table}*`, 'part:users of role: "mode"'] },
  { name: "Claude organisation policy", where: "`backend/core/local/claude_policy.py`", dependsOn: ["cli:claudeAgent", "account-field:supportedRuntimeModes"] },
  { name: "Automatic refusal in a turn without a user", where: "local-engine/src/headless.ts", dependsOn: ["command:runtime-request.respond", "command:thread.user-input.dismiss", "request:*", "part:*#respondToRuntimeRequest"] },
  { name: "Offline dictation", where: "shared/ui/agent/local-dictation.ts", dependsOn: [] },
  { name: "Optimization runs and their tools in a chat", where: "Skynet's MCP server for each turn", dependsOn: [...turns, "setting:mcpServers", "command:thread.tool-overrides.set"] },
  { name: "Skynet's tools in chats of Muse and Pi (gap: these CLIs get no Skynet tools today)", where: "local-engine/src/mcp.ts", dependsOn: ["cli:muse", "cli:pi", "cli-capabilities:*", "setting:mcpServers"] },
  { name: "Approval gate for Skynet's own tools", where: "features/agent-panel/components/ApprovalCard.tsx", dependsOn: ["setting:mcpServers", "request:mcp-elicitation", "item:approval_request"] },
  { name: "Remote mode and linked Macs", where: "features/settings/components/LinkedMacsSection.tsx, features/desktop-link/", dependsOn: ["rpc:orchestration.subscribeShell", "rpc:orchestration.subscribeThread", "command:thread.guest-share.close"] },
  { name: "Names that a CLI gives to its own chat", where: "chat list", dependsOn: ["command:thread.metadata.update", "setting:threadTitleInstructions"] },
  { name: "Rewind refusal with a clear reason", where: "local-engine/src/checkpoints.ts", dependsOn: ["command:checkpoint.rollback", "account-field:supportsConversationRollback", "capability:threads.canRollbackThread"] },
  { name: "Chat sharing through Skynet's server", where: "features/agent-panel/components/ChatShareDialog.tsx", dependsOn: ["rpc:orchestration.getThreadProjection"] },
  { name: "Account connectors (GitHub, Hugging Face, Slack and others)", where: "features/connectors/", dependsOn: ["setting:mcpServers"] },
  { name: "MCP server for outside agents", where: "backend, cli-mcp", dependsOn: ["mcp-tool:t3_thread_send", "mcp-tool:t3_thread_read"] },
  { name: "Skills, plugins, mods and instructions of the user", where: "features/settings/components/SkillsTab.tsx, InstalledPlugins.tsx, ModsTab.tsx", dependsOn: ["setting:disabledSkills", "account-field:skills", "account-field:slashCommands"] },
  { name: "Chat schedules", where: "features/agent-panel/components/SchedulesDialog.tsx", dependsOn: ["command:message.dispatch"] },
  { name: "Chat secrets", where: "features/agent-panel/components/ChatSecretCard.tsx", dependsOn: ["item:secret_request"] },
  { name: "Notifications of Skynet", where: "features/settings/components/NotificationsTab.tsx", dependsOn: ["shell-stream:thread.updated"] },
  { name: "Cloud environments for chats", where: "features/agent-panel/components/ChatEnvironmentDialog.tsx", dependsOn: [] },
  { name: "Follow-ups of a pull request in remote chats. Chats on this computer use T3's own watch", where: "features/agent-panel/components/PullRequestFollowUps.tsx", dependsOn: ["command:thread.pull-request.watch", "command:message.dispatch"] },
  { name: "Call holds and optimization with the user's CLI accounts", where: "backend, run-clis", dependsOn: ["command:thread.create", "command:message.dispatch", "account-field:instanceId"] },
  { name: "Summary of the thinking, and facts about a turn", where: "shared/ui/agent/thinking-section.tsx, turn-stats.ts", dependsOn: ["item:reasoning", "event:run.updated", "event:provider-turn.updated"] },
  { name: "Import of old Skynet chats", where: "docs/IMPORT_OLD_CHATS.md, local-engine/src/import.ts", dependsOn: ["rpc:agentSessions.import", "rpc:agentSessions.scan", "rpc:server.importAcpRegistrySession"] },
];
