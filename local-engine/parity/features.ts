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
  "chat-turns": { name: "Send a message, watch the reply and its steps, stop it", size: "medium", ui: connected(`${panel}/GeneralistPanel.tsx ${agent}/agent-thread.tsx ${agent}/turn-activity.tsx`) },
  approvals: { name: "Approve or refuse a command, a file change or a tool", size: "small", ui: connected(`${panel}/ApprovalCard.tsx`) },
  questions: { name: "Answer the questions of an agent, also with files", size: "small", ui: connected(`${panel}/UserInputCard.tsx`) },
  "permission-modes": { name: "Permission mode of a chat", size: "small", ui: connected(`${panel}/ChatModeControl.tsx`) },
  "chat-list": { name: "Chat list: create, open, rename, archive, pin, delete, unread", size: "medium", ui: connected(`${sidebar}/SidebarMode.tsx ${sidebar}/ArchivedChatsDialog.tsx`) },
  accounts: { name: "CLI accounts: add, edit, remove, state, several for one CLI", size: "medium", ui: connected(`${clis}/CliAccounts.tsx ${clis}/CliAccountPicker.tsx`), refuses: "Cursor's sign-in (T3 has only a browser flow, Skynet's rule is the terminal); sign-out of OpenCode and Pi (T3 does not say which model vendors are signed in); sign-in of ACP registry agents without a terminal method", question: "Cursor has no terminal sign-in in T3. Is its browser sign-in allowed as an exception? Cursor chats also need `@cursor/sdk`: a person must read Cursor's licence first." },
  models: { name: "Model picker, model options and favourites", size: "small", ui: connected(`${agent}/composer-model-menu.tsx ${clis}/CliModelSettings.tsx`, "a default model; Skynet keeps the favourites itself, one list for each CLI") },
  "queue-steer": { name: "Queue messages, change them, or steer the running turn", size: "small", ui: connected(`${agent}/pending-messages.tsx ${agent}/use-steer-queue.ts`, "T3's own queue: the queue is in Skynet's window, because T3 starts a queued message itself and cannot first move the chat off an account at its limit, so other windows do not show it") },
  "plan-mode": { name: "Plan mode, proposed plans and to-do lists", size: "small", ui: connected(`${panel}/ProposedPlanCard.tsx ${panel}/TodoProgressPanel.tsx`) },
  rewind: { name: "Go back to an earlier message, with or without the files", size: "small", ui: connected(`${agent}/rewind-dialog.tsx features/agent-panel/hooks/use-rewind.ts`) },
  diffs: { name: "See the changes of a turn, a chat or a branch", size: "medium", ui: connected(`${panel}/WorkspaceChangesCard.tsx ${tabs}/changes-tab.tsx`) },
  subagents: { name: "See and stop subagents", size: "medium", ui: connected(`${tabs}/subagents-tab.tsx ${agent}/subagent-model.tsx`) },
  "limit-usage": { name: "Limits of each account, with resets", size: "small", ui: connected("features/local-usage/components/LocalCliUsagePanel.tsx") },
  fork: { name: "Fork a chat from a message", size: "small", ui: connected(`${agent}/fork-button.tsx features/agent-panel/hooks/use-fork.ts`, "merge a fork back into its parent") },
  worktrees: { name: "Work in a git worktree, with setup and clean-up", size: "medium", ui: connected(`${panel}/ChatBranchPicker.tsx ${panel}/WorktreeControls.tsx features/local-engine/components/EngineGitCard.tsx`, "the settings of worktrees: their folder, submodules and start point") },
  attachments: { name: "Images and files in a message, and media in a reply", size: "small", ui: connected(`${agent}/file-attachments.ts ${agent}/chat-images.tsx ${agent}/markdown-media.tsx`) },
  "cli-switch": { name: "Continue a chat with another CLI or account", size: "medium", ui: connected(`${clis}/CliAccountPicker.tsx ${clis}/CliPicker.tsx ${panel}/CliTurnParts.tsx`) },
  "mcp-servers": { name: "MCP servers and their sign-in", size: "medium", ui: connected("features/connectors/components/McpConnectionsList.tsx features/connectors/components/LocalMcpServers.tsx features/mcp-scope/components/McpScopeButton.tsx") },
  "pull-request-review": { name: "Pull requests: list, review, comment, checks, merge", size: "large", ui: connected("features/pull-requests/components/PullRequestsPage.tsx features/pull-requests/components/OpenPull.tsx features/artifacts/tabs/pull-request-tab.tsx", "reactions, labels, choose reviewers, change the title or a comment, stacks, files of a check; lines of a file that the host cuts from the diff") },
  "git-actions": { name: "Commit, push, pull and create a pull request in one step", size: "medium", ui: connected("features/local-engine/components/EngineGitCard.tsx features/local-engine/components/EngineCommitDialog.tsx", "an action in the chat header") },
  "pull-request-links": { name: "Link pull requests to a chat, watch them, act on a change", size: "medium", ui: connected(`features/local-engine/components/EngineLinkedPulls.tsx ${panel}/PullRequestDetails.tsx ${panel}/PullRequestFollowUps.tsx`) },
  terminal: { name: "Terminal in the chat's folder", size: "small", ui: connected(`${tabs}/terminal-tab.tsx shared/ui/xterm-view.tsx`, "split terminals") },
  "chat-search": { name: "Search all chats and inside one chat", size: "small", ui: connected(`shared/layout/global-search.tsx ${agent}/chat-find-bar.tsx`) },
  files: { name: "Browse, search, read and edit project files", size: "medium", ui: connected("features/submit/agentic-ide/review/local-files.tsx features/local-engine/project-files.ts", "a quick file picker") },
  "background-work": { name: "Background commands and tasks, with live output", size: "medium", ui: connected(`${tabs}/tasks-tab.tsx ${agent}/background-state.tsx`) },
  goals: { name: "Goals of a CLI", size: "small", ui: connected(`${panel}/CliTurnParts.tsx`) },
  compaction: { name: "Compact a chat, now or when it is idle", size: "small", ui: connected(`${panel}/IdleCompactChip.tsx ${agent}/context-meter.tsx`) },
  "slash-commands": { name: "Slash commands and skills in the composer", size: "small", ui: connected(`${agent}/slash-commands.ts ${agent}/skill-mentions.ts features/agent-panel/lib/cli-command-tables.ts`, "T3's /secret and /btw") },
  skills: { name: "Skills of the CLIs: list and switch off", size: "small", ui: exists("features/settings/components/InstalledSkills.tsx", "the engine: Skynet's switch renames the skill file, so the skill is off in every CLI; T3's switch is not used, and a skill that Skynet cannot edit has no switch") },
  "cli-install": { name: "Install, update and add CLIs, also from the ACP registry", size: "medium", ui: connected(`${clis}/ProviderSetup.tsx features/local-usage/components/CliUpdateControls.tsx ${clis}/OwnAgentForm.tsx`, "install by the engine: Skynet installs in the user's terminal; update of an ACP agent by the engine") },
  import: { name: "Import chats that the CLIs made outside the app", size: "small", ui: connected("features/agent-panel/components/SessionImportDialog.tsx", "one single Claude, Codex or Pi session: T3 imports only the whole folder, so Skynet copies it") },
  "reply-suggestions": { name: "Suggested next message", size: "small", ui: connected(`${agent}/suggestion-ghost.tsx ${agent}/use-next-prompt.ts`) },
  notifications: { name: "Notify when a chat is done or needs an answer", size: "small", ui: connected(`${settings}/NotificationsTab.tsx shared/hooks/use-completion-notification.ts`) },
  "organise-chats": { name: "Settle, snooze, tag, group and sort chats", size: "medium", ui: connected("features/organise-chats/components/OrganisedChats.tsx features/organise-chats/components/OrganiseMenuItems.tsx features/organise-chats/components/ChatListSection.tsx", "the order and the view are saved on this Mac and not in the engine; hidden tags, rules for one project, keep chats with a pull request, the working shelf; the tools with which an agent organises chats") },
  "project-actions": { name: "Project actions and t3.json: run, preview, setup, stop", size: "small", ui: connected("features/artifacts/components/ProjectActionsMenu.tsx", "opening the preview address, stopping an action when the chat is settled, a separate terminal for each action") },
  "delegate-work": { name: "Agents start, read and steer other chats", size: "medium", ui: exists(`${tabs}/subagents-tab.tsx ${agent}/automatic-turn.ts`, "the engine: Skynet's own tools start the chats; the family of chats of one parent, wake policy") },
  "scheduled-tasks": { name: "Scheduled tasks and webhooks", size: "medium", ui: exists("features/agent-panel/components/SchedulesDialog.tsx features/agent-panel/components/ScheduleCard.tsx", "the engine: Skynet's own scheduler starts the turns; webhooks, their deliveries, a run of a task by hand") },
  "side-chats": { name: "Side chat (/btw, /side) that does not disturb the main chat", size: "medium", ui: connected(`${tabs}/side-chats-tab.tsx features/agent-panel/components/SideChatsHost.tsx`, "the choice where a side chat opens; a side chat about a selected text") },
  browser: { name: "Built-in browser with tabs, profiles, sizes and import", size: "medium", ui: exists(`${tabs}/browser-tab.tsx ${tabs}/browser-import.tsx`, "the engine: the tab is Skynet's own browser; profiles, annotations, a floating preview, list of local servers") },
  "browser-agent": { name: "Agents use the browser and record it", size: "medium", ui: exists(`${tabs}/browser-tab.tsx`, "the engine: agents get Skynet's own browser tools; recordings and the choice for each project") },
  issues: { name: "Issues: list, read, create, comment, link to a chat", size: "large", ui: connected("features/issues/components/IssuesPage.tsx features/issues/components/OpenIssue.tsx features/issues/components/ChatIssues.tsx features/issues/components/IssueTrackers.tsx") },
  "source-control-accounts": { name: "Sign in to GitHub, GitLab and others, publish a repository", size: "medium", ui: exists(`features/connectors/components/ConnectorsTab.tsx`, "the engine: the sign-in is Skynet's GitHub connector; hosts other than GitHub, publish a new repository, default merge method") },
  "text-generation": { name: "Titles, branch names and commit texts by a chosen model", size: "small", ui: connected(`features/text-generation/components/TextGenerationSetting.tsx ${panel}/ConversationDrawer.tsx`, "instructions for titles, branch names and commit texts; a separate model for commits; own text generators") },
  "usage-cost": { name: "Tokens and cost by model, project and period", size: "medium", ui: exists("features/local-usage/components/TokenUsage.tsx", "the engine: Skynet reads the CLI records itself; own prices and model names") },
  keybindings: { name: "Change keyboard shortcuts", size: "medium", ui: exists(`${panel}/HotkeysCard.tsx`, "change a shortcut: the card only lists them") },
  "command-search": { name: "Command palette and navigation by keyboard", size: "small", ui: connected("shared/layout/global-search.tsx shared/layout/shell-nav-controls.tsx") },
  composer: { name: "Composer: drafts, stash, history, quotes, formatted text", size: "small", ui: connected(`${agent}/composer.tsx ${agent}/draft-stash.tsx ${agent}/selection-cite.tsx`, "send in the background works only for the first message, and formatted text") },
  "chat-display": { name: "How a chat looks: steps, width, details, math, time", size: "small", ui: connected(`${settings}/ChatTab.tsx`, "a panel with thread details") },
  "html-renders": { name: "Agents show HTML visuals and MCP apps in the chat", size: "medium", ui: exists(`${agent}/markdown-visualization.tsx features/artifacts/components/ArtifactFrame.tsx`, "the engine: Skynet draws its own visuals; MCP apps, and a link to T3's saved visuals") },
  "voice-input": { name: "Voice input, with local or cloud models", size: "medium", ui: exists(`${agent}/use-dictation.ts ${settings}/ChatTab.tsx`, "the engine: Skynet's own dictation is used; word list, clean-up of the text, cloud models") },
  secrets: { name: "Give an agent a secret in a private card, also from 1Password", size: "medium", ui: exists(`${panel}/SecretRequestCard.tsx ${panel}/ChatSecretCard.tsx`, "the engine: the cards serve only Skynet's own secret tools; 1Password and other secret stores"), refuses: "T3's own secret request: the chat shows a notice, not a card" },
  workflows: { name: "Workflows: agents, steps and approvals in one run", size: "large", ui: connected("features/workflows/components/WorkflowsPage.tsx features/workflows/components/ChatRun.tsx features/artifacts/tabs/workflow-tab.tsx", "start a run by hand (only triggers, T3's command line and agents start one); how many skipped runs are kept; the switch only turns workflows on; a chat shows the run that works in it or is about it, not a run that it started") },
  "open-in-editor": { name: "Open a file or folder in an editor or in Finder", size: "small", ui: connected("shared/ui/agent/open-in-editor-items.tsx shared/ui/agent/file-actions.tsx features/open-in-editor/components/EditorSettingRow.tsx", "a key to open the chat's folder in the default editor; an editor as the place that a file link opens; the desktop app opens the editor, not the engine") },
  "pop-out": { name: "Open a chat in its own window", size: "medium", ui: connected("features/pop-out/components/ChatPopOutItem.tsx features/pop-out/components/AwayChat.tsx shared/layout/pop-out-shell.tsx", "a key to open the window; the desktop app opens the window, not the engine; the browser tab and the window capture stay in the main window") },
  "read-aloud": { name: "Read replies aloud", size: "medium", ui: connected("features/read-aloud/components/ReadAloudParts.tsx features/read-aloud/store.ts", "the voices are those of the Mac; T3's downloaded voice models, paid voice services, spoken mathematics and word timings") },
  "review-guides": { name: "A guide that explains a pull request in reading order", size: "medium", ui: connected("features/review-guides/components/PullGuide.tsx features/review-guides/components/ReviewGuidesSetting.tsx", "the current step of the writer; guide settings for one project") },
  "keep-awake": { name: "Keep the Mac awake while agents work, and less load", size: "small", ui: connected(`${settings}/UpkeepSettings.tsx`, "the background activity levels and the notice about a computer under load") },
  storage: { name: "Clean up old worktrees, files and data", size: "small", ui: exists(`${settings}/UpkeepSettings.tsx`, "the engine: the clean-up covers only Skynet's own data, and nothing shrinks T3's database; the sizes are connected") },
  devices: { name: "Agents use iOS and Android simulators and devices", size: "large", ui: connected("features/artifacts/tabs/devices-tab.tsx features/devices/components/DevicesPane.tsx features/devices/components/DevicesSection.tsx", "the notice while an agent uses a device (T3 does not tell when); devices of other computers; the tools panel; two devices at a time") },
  "snap-shot": { name: "Capture a window and attach it to the draft", size: "medium", ui: connected(`features/snap-shot/use-snap-shot.tsx features/snap-shot/components/CaptureRows.tsx`, "the flash, the fly-in animation and the text of the window (accessibility); macOS only; the picture goes through the desktop app, not through the engine") },
  "remote-machines": { name: "Use chats of another computer: links, SSH, T3 Connect", size: "large", ui: connected(`features/phone-access/components/PhoneAccessSection.tsx ${settings}/LinkedMacsSection.tsx`, "T3 Connect, so no notices on the phone; a name for a pairing link; linked Macs use Skynet's own link; SSH and WSL machines, load balancing, sharing between machines") },
  "machine-handoff": { name: "Move a chat with its files to another machine", size: "large", ui: exists("features/machine-handoff/components/ChatHandoffItem.tsx features/machine-handoff/components/MoveChatHost.tsx features/machine-handoff/components/ChatHandoff.tsx", "a way to link the engines of two computers: Skynet's linked Macs do not do it, so the menu item stays hidden; the button that opens the chat on the other computer; a move that an agent suggests") },
  "guest-links": { name: "Share a live chat with a guest", size: "medium", ui: exists("features/agent-panel/components/ChatShareDialog.tsx", "the engine: the link shows the copy on Skynet's server, and a chat on this computer cannot be shared; messages of a guest, end of a link") },
  "outside-agents": { name: "Other apps use the chats over MCP", size: "medium", ui: exists(`${settings}/ConnectedMcpApps.tsx`, "the engine: outside apps use Skynet's MCP server; approval of each app, list of connected apps") },
  appearance: { name: "Themes, fonts, contrast and window look", size: "medium", ui: exists(`${settings}/ColorThemeControl.tsx ${settings}/CodeTab.tsx ${settings}/ModsTab.tsx`, "the engine: the themes are Skynet's own; separate fonts for each area, themes that an agent sets") },
  "prompt-links": { name: "A link that opens a draft", size: "small", ui: connected("features/prompt-links/components/CopyPromptLink.tsx features/prompt-links/components/LinkedDraftNote.tsx app/new/page.tsx", "the rows in the command search; a link opens only on the Mac that made it, and does not choose the model; links and references of a chat") },
  diagnostics: { name: "Process, memory and error information", size: "medium", ui: connected("features/diagnostics/components/DiagnosticsSection.tsx", "usage from before the tab opened, slow steps, power and activity of the computer, and a process list on Windows") },
  "ask-for-help": { name: "Let an agent investigate a problem in the app, send feedback", size: "small", ui: connected("features/ask-for-help/components/HelpHost.tsx features/ask-for-help/components/HelpDialog.tsx", "feedback: its route is not on Skynet's hosted server yet, so the dialog shows an error; the check of a problem follows the access mode of the new chat") },
  onboarding: { name: "First start: check a CLI, import projects and chats", size: "medium", ui: connected("features/experience/components/IntakeHost.tsx features/local-runtime/components/ProviderSetup.tsx", "import of projects on the first start") },
  accessibility: { name: "Screen reader and keyboard focus", size: "medium", ui: connected(`features/accessibility/components/ChatAnnouncer.tsx ${settings}/ChatTab.tsx`, "keys that move the focus between the areas of the app") },
  language: { name: "Language of the app", size: "small", ui: connected("shared/ui/language-switcher.tsx") },
  "desktop-behaviour": { name: "Questions before quit, delete or close, menu bar, badge", size: "small", ui: connected("features/desktop-behaviour/components/DesktopBehaviourRows.tsx features/desktop-behaviour/components/QuitNoticeHost.tsx", "the questions before archive and unpin; the quit shortcut while the keyboard focus is in a web page of the browser pane") },
  "app-update": { name: "Update the app and the engine without lost work", size: "medium", ui: connected("features/app-update/components/AppUpdate.tsx", "the choice of an update channel: Skynet has no preview feed; the update is Skynet's own, and the engine comes with it") },
  "broadcast-mode": { name: "Broadcast mode: cover private text on the screen", size: "medium", ui: connected(`features/broadcast-mode/components/BroadcastCover.tsx ${settings}/PrivacyTab.tsx`, "the list of paired devices stays visible") },
  "home-widgets": { name: "Widgets for the phone's home screen, made by an agent", size: "large", ui: exists("features/home-widgets/components/HomeWidgetsSection.tsx", "a phone app that shows the widgets: until then HOME_WIDGETS_ON hides the section and keeps the agent tools off; buttons, checklists and counters") },
  wrapped: { name: "Wrapped: a summary of a period", size: "small", ui: connected("features/wrapped/components/WrappedSection.tsx") },
  "background-service": { name: "Keep the engine running after the app closes", size: "medium", ui: exists("features/background-service/components/BackgroundServiceRow.tsx", "the engine: the row is not shown. T3\'s service runs only T3, so Skynet needs its own service for the engine, the backend and the database") },
  "custom-frontends": { name: "Use another front end on the engine", size: "medium", ui: connected("features/custom-frontends/components/CustomFrontendSetting.tsx", "the custom page has no access to the chats or the engine; the rows in the command search"), question: "The custom page cannot reach the chats. What access must it get, if any?" },
  "managed-policy": { name: "Rules of an administrator for all users of a machine", size: "medium", ui: connected("features/managed-policy/components/ManagedRow.tsx", "locks on accounts, MCP servers, the model and permission mode of new chats; the limits of a policy") },
  telemetry: { name: "Choice for telemetry and for an own trace server", size: "small", ui: connected(`${settings}/PrivacyTab.tsx`, "the sending: the switch is only saved, and T3's own telemetry stays off; the levels; an own trace server"), question: "Who receives the data when a user switches it on? Until that is decided, nothing is sent." },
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
  { name: "Claude organisation policy", where: "CONTRACT.md section 10; no code in the adapter yet", dependsOn: ["cli:claudeAgent", "account-field:supportedRuntimeModes"] },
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
