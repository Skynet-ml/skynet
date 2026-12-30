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
  models: { name: "Model picker, model options and favourites", size: "small", ui: connected(`${agent}/composer-model-menu.tsx ${clis}/CliModelSettings.tsx`) },
  "queue-steer": { name: "Queue messages, change them, or steer the running turn", size: "small", ui: connected(`${agent}/pending-messages.tsx ${agent}/use-steer-queue.ts`, "files in a steer (a message with files waits for the end of the turn), and T3's own queue (the queue is in Skynet's window, not in the engine)") },
  "plan-mode": { name: "Plan mode, proposed plans and to-do lists", size: "small", ui: connected(`${panel}/ProposedPlanCard.tsx ${panel}/TodoProgressPanel.tsx`) },
  rewind: { name: "Go back to an earlier message, with or without the files", size: "small", ui: connected(`${agent}/rewind-dialog.tsx features/agent-panel/hooks/use-rewind.ts`) },
  diffs: { name: "See the changes of a turn, a chat or a branch", size: "medium", ui: connected(`${panel}/WorkspaceChangesCard.tsx ${tabs}/changes-tab.tsx`, "T3's saved setting for side-by-side or stacked") },
  subagents: { name: "See and stop subagents", size: "medium", ui: connected(`${tabs}/subagents-tab.tsx ${agent}/subagent-model.tsx`) },
  "limit-usage": { name: "Limits of each account, with resets", size: "small", ui: connected("features/local-usage/components/LocalCliUsagePanel.tsx", "use of a reset credit") },
  fork: { name: "Fork a chat from a message", size: "small", ui: connected(`${agent}/fork-button.tsx features/agent-panel/hooks/use-fork.ts`, "merge a fork back into its parent") },
  worktrees: { name: "Work in a git worktree, with setup and clean-up", size: "medium", ui: connected(`${panel}/ChatBranchPicker.tsx ${panel}/WorktreeControls.tsx features/local-engine/components/EngineGitCard.tsx`, "the choice of a nested repository for a commit") },
  attachments: { name: "Images and files in a message, and media in a reply", size: "small", ui: connected(`${agent}/file-attachments.ts ${agent}/chat-images.tsx ${agent}/markdown-media.tsx`) },
  "cli-switch": { name: "Continue a chat with another CLI or account", size: "medium", ui: connected(`${clis}/CliAccountPicker.tsx ${clis}/CliPicker.tsx ${panel}/CliTurnParts.tsx`) },
  "mcp-servers": { name: "MCP servers and their sign-in", size: "medium", ui: connected("features/connectors/components/McpConnectionsList.tsx features/connectors/components/LocalMcpServers.tsx", "switches of a server for one chat or one project") },
  "pull-request-review": { name: "Pull requests: list, review, comment, checks, merge", size: "large", ui: missing("a page in the sidebar, and a side pane beside the chat", "sortable-table, excel-filter, status-badge, code-editor, features/agent-panel/components/WorkspaceChangesCard.tsx") },
  "git-actions": { name: "Commit, push, pull and create a pull request in one step", size: "medium", ui: connected("features/local-engine/components/EngineGitCard.tsx features/local-engine/components/EngineCommitDialog.tsx", "an action in the chat header") },
  "pull-request-links": { name: "Link pull requests to a chat, watch them, act on a change", size: "medium", ui: connected(`features/local-engine/components/EngineLinkedPulls.tsx ${panel}/PullRequestDetails.tsx ${panel}/PullRequestFollowUps.tsx`) },
  terminal: { name: "Terminal in the chat's folder", size: "small", ui: exists(`${tabs}/terminal-tab.tsx shared/ui/xterm-view.tsx`, "the engine: the tab uses Skynet's own shell, not the engine's terminal; split terminals") },
  "chat-search": { name: "Search all chats and inside one chat", size: "small", ui: connected(`shared/layout/global-search.tsx ${agent}/chat-find-bar.tsx`) },
  files: { name: "Browse, search, read and edit project files", size: "medium", ui: connected("features/submit/agentic-ide/review/local-files.tsx features/local-engine/project-files.ts", "a quick file picker") },
  "background-work": { name: "Background commands and tasks, with live output", size: "medium", ui: connected(`${tabs}/tasks-tab.tsx ${agent}/background-state.tsx`) },
  goals: { name: "Goals of a CLI", size: "small", ui: connected(`${panel}/CliTurnParts.tsx`) },
  compaction: { name: "Compact a chat, now or when it is idle", size: "small", ui: connected(`${panel}/IdleCompactChip.tsx ${agent}/context-meter.tsx`, "a switch to compact in the background") },
  "slash-commands": { name: "Slash commands and skills in the composer", size: "small", ui: connected(`${agent}/slash-commands.ts ${agent}/skill-mentions.ts features/agent-panel/lib/cli-command-tables.ts`, "T3's /secret and /btw") },
  skills: { name: "Skills of the CLIs: list and switch off", size: "small", ui: exists(`${settings}/SkillsTab.tsx`, "the engine: Skynet reads the skill folders itself, so T3's switch for a skill is not used") },
  "cli-install": { name: "Install, update and add CLIs, also from the ACP registry", size: "medium", ui: exists(`${clis}/ProviderSetup.tsx features/local-usage/components/CliUpdateControls.tsx ${clis}/OwnAgentForm.tsx`, "the engine: Skynet's own updater does the work; the ACP registry with search") },
  import: { name: "Import chats that the CLIs made outside the app", size: "small", ui: exists("features/agent-panel/components/SessionImportDialog.tsx", "the engine: Skynet reads the sessions itself, and the engine only continues the chat") },
  "reply-suggestions": { name: "Suggested next message", size: "small", ui: connected(`${agent}/suggestion-ghost.tsx ${agent}/use-next-prompt.ts`) },
  notifications: { name: "Notify when a chat is done or needs an answer", size: "small", ui: connected(`${settings}/NotificationsTab.tsx shared/hooks/use-completion-notification.ts`, "a notice when a running chat waits for an approval or an answer (only the end of the work sends one)") },
  "organise-chats": { name: "Settle, snooze, tag, group and sort chats", size: "medium", ui: missing("the sidebar: chat menu, sections and filter", "shared-item-menu, compact-popover-menu, sidebar-row-status-mark, count-badge, range-picker; rules in the Chat settings tab with settings-row") },
  projects: { name: "Projects: add, clone, create, order, defaults for each project", size: "large", ui: missing("a project page from the sidebar's project menu (the sidebar groups chats by folder today)", "settings-row, segmented, dialog-title-row, wait-progress, features/sidebar/components/WorkspaceGroupHeader.tsx") },
  "project-actions": { name: "Project actions and t3.json: run, preview, setup, stop", size: "small", ui: exists("features/artifacts/components/ProjectActionsMenu.tsx", "the engine: Skynet runs t3.json itself") },
  "delegate-work": { name: "Agents start, read and steer other chats", size: "medium", ui: exists(`${tabs}/subagents-tab.tsx ${agent}/automatic-turn.ts`, "the engine: Skynet's own tools start the chats; the family of chats of one parent, wake policy") },
  "scheduled-tasks": { name: "Scheduled tasks and webhooks", size: "medium", ui: exists("features/agent-panel/components/SchedulesDialog.tsx features/agent-panel/components/ScheduleCard.tsx", "the engine: Skynet's own scheduler starts the turns; webhooks, their deliveries, a run of a task by hand"), question: "Two schedulers cannot both start chats. Does T3 run local schedules, or does Skynet?" },
  "side-chats": { name: "Side chat (/btw, /side) that does not disturb the main chat", size: "medium", ui: missing("a tab of the side pane, opened from the composer", "agent-thread, composer, sidebar row menu") },
  browser: { name: "Built-in browser with tabs, profiles, sizes and import", size: "medium", ui: exists(`${tabs}/browser-tab.tsx ${tabs}/browser-import.tsx`, "the engine: the tab is Skynet's own browser; profiles, screen sizes, zoom, annotations, a floating preview, list of local servers") },
  "browser-agent": { name: "Agents use the browser and record it", size: "medium", ui: exists(`${tabs}/browser-tab.tsx`, "the engine: agents get Skynet's own browser tools; recordings and the choice for each project") },
  issues: { name: "Issues: list, read, create, comment, link to a chat", size: "large", ui: missing("a page in the sidebar, and links in the chat header", "sortable-table, search-field, status-badge, empty-state, message-markdown") },
  "source-control-accounts": { name: "Sign in to GitHub, GitLab and others, publish a repository", size: "medium", ui: exists(`features/connectors/components/ConnectorsTab.tsx`, "the engine: the sign-in is Skynet's GitHub connector; hosts other than GitHub, publish a new repository, default merge method"), question: "T3 keeps its own source control sign-in on the Mac. Does it replace Skynet's GitHub connector for local chats, or do both stay?" },
  "text-generation": { name: "Titles, branch names and commit texts by a chosen model", size: "small", ui: missing("the Chat settings tab", "settings-row, composer-model-menu, model-chip") },
  "usage-cost": { name: "Tokens and cost by model, project and period", size: "medium", ui: exists("features/local-usage/components/TokenUsage.tsx", "the engine: Skynet reads the CLI records itself; own prices and model names") },
  keybindings: { name: "Change keyboard shortcuts", size: "medium", ui: exists(`${panel}/HotkeysCard.tsx`, "change a shortcut: the card only lists them") },
  "command-search": { name: "Command palette and navigation by keyboard", size: "small", ui: connected("shared/layout/global-search.tsx shared/layout/shell-nav-controls.tsx", "movement between areas with F6, and opening a closed tab again") },
  composer: { name: "Composer: drafts, stash, history, quotes, formatted text", size: "small", ui: connected(`${agent}/composer.tsx ${agent}/draft-stash.tsx ${agent}/selection-cite.tsx`, "send and open a new chat or the next chat (send in the background works only for the first message), and formatted text") },
  "chat-display": { name: "How a chat looks: steps, width, details, math, time", size: "small", ui: connected(`${settings}/ChatTab.tsx`, "chat width, a panel with thread details, time format, a switch for math, opening at the last user message") },
  "html-renders": { name: "Agents show HTML visuals and MCP apps in the chat", size: "medium", ui: exists(`${agent}/markdown-visualization.tsx features/artifacts/components/ArtifactFrame.tsx`, "the engine: Skynet draws its own visuals; MCP apps, and a link to T3's saved visuals") },
  "voice-input": { name: "Voice input, with local or cloud models", size: "medium", ui: exists(`${agent}/use-dictation.ts ${settings}/ChatTab.tsx`, "the engine: Skynet's own dictation is used; word list, clean-up of the text, cloud models"), question: "Skynet has its own offline dictation. Does T3's voice input replace it, or do only its extra options come in?" },
  secrets: { name: "Give an agent a secret in a private card, also from 1Password", size: "medium", ui: exists(`${panel}/SecretRequestCard.tsx ${panel}/ChatSecretCard.tsx`, "the engine: the cards serve only Skynet's own secret tools; 1Password and other secret stores"), refuses: "T3's own secret request: the chat shows a notice, not a card", question: "Skynet has its own chat secrets. Which store keeps the secrets of a local chat?" },
  workflows: { name: "Workflows: agents, steps and approvals in one run", size: "large", ui: missing("a page in the sidebar, with the run in the side pane", "sortable-table, code-editor, progress-bar, status-badge, schedule/"), question: "Do workflows live beside optimization runs, or become one kind of run in Skynet?" },
  "open-in-editor": { name: "Open a file or folder in an editor or in Finder", size: "small", ui: missing("the menu of a file, of a diff and of the chat header", "file-actions, compact-popover-menu; the default in the Code settings tab") },
  "pop-out": { name: "Open a chat in its own window", size: "medium", ui: missing("the chat menu in the sidebar", "shared-item-menu; needs a window in the desktop shell") },
  "read-aloud": { name: "Read replies aloud", size: "medium", ui: missing("an action under a reply, and the Chat settings tab", "message-actions, settings-row") },
  "review-guides": { name: "A guide that explains a pull request in reading order", size: "medium", ui: missing("the pull request pane", "disclosure, message-markdown, WorkspaceChangesCard") },
  "keep-awake": { name: "Keep the Mac awake while agents work, and less load", size: "small", ui: missing("the Clean-up part of the CLIs settings tab", "settings-row") },
  storage: { name: "Clean up old worktrees, files and data", size: "small", ui: exists(`${settings}/UpkeepSettings.tsx`, "the engine: the clean-up covers only Skynet's own data; the size of each part, and T3's database") },
  devices: { name: "Agents use iOS and Android simulators and devices", size: "large", ui: missing("a tab of the side pane, and a settings tab", "BrowserTab layout, settings-row, empty-state, status-badge") },
  "snap-shot": { name: "Capture a window and attach it to the draft", size: "medium", ui: missing("the add menu of the composer, and the Chat settings tab", "file-tiles, settings-row, kbd; needs the desktop shell") },
  "remote-machines": { name: "Use chats of another computer: links, SSH, T3 Connect", size: "large", ui: exists(`${settings}/LinkedMacsSection.tsx features/desktop-link/components/PairedPhonesSection.tsx`, "the engine: linked Macs use Skynet's own link; SSH and WSL machines, load balancing, sharing between machines"), question: "Skynet has linked Macs and remote mode. Do they stay the only way, or does T3's link between machines run below them?" },
  "machine-handoff": { name: "Move a chat with its files to another machine", size: "large", ui: missing("the chat menu in the sidebar", "confirm-dialog, wait-progress, LinkedMacsSection") },
  "guest-links": { name: "Share a live chat with a guest", size: "medium", ui: exists("features/agent-panel/components/ChatShareDialog.tsx", "the engine: the link shows the copy on Skynet's server, and a chat on this computer cannot be shared; messages of a guest, end of a link"), question: "Skynet shares chats through its own server. T3 shares from the Mac. Do both stay?" },
  "outside-agents": { name: "Other apps use the chats over MCP", size: "medium", ui: exists(`${settings}/ConnectedMcpApps.tsx`, "the engine: outside apps use Skynet's MCP server; approval of each app, list of connected apps"), question: "Skynet has its own MCP server for outside agents. Does T3's server stay off?" },
  appearance: { name: "Themes, fonts, contrast and window look", size: "medium", ui: exists(`${settings}/ColorThemeControl.tsx ${settings}/CodeTab.tsx ${settings}/ModsTab.tsx`, "the engine: the themes are Skynet's own; separate fonts for each area, themes that an agent sets"), question: "Skynet has its own themes. Do agents get T3's theme tools for Skynet's themes, or do the tools stay off?" },
  "prompt-links": { name: "A link that opens a draft", size: "small", ui: missing("the composer menu and the command search", "copy-button, compact-popover-menu") },
  diagnostics: { name: "Process, memory and error information", size: "medium", ui: missing("the CLIs settings tab", "info-rows, sortable-table, disclosure, shared/charts") },
  "ask-for-help": { name: "Let an agent investigate a problem in the app, send feedback", size: "small", ui: missing("the command search and the help menu", "dialog-title-row, composer") },
  onboarding: { name: "First start: check a CLI, import projects and chats", size: "medium", ui: connected("features/experience/components/IntakeHost.tsx features/local-runtime/components/ProviderSetup.tsx", "import of projects on the first start") },
  accessibility: { name: "Screen reader and keyboard focus", size: "medium", ui: missing("the whole app, with the choices in the Chat settings tab", "settings-row, focus-ring, kbd") },
  language: { name: "Language of the app", size: "small", ui: connected("shared/ui/language-switcher.tsx") },
  "desktop-behaviour": { name: "Questions before quit, delete or close, menu bar, badge", size: "small", ui: missing("the General part of the Chat settings tab", "settings-row, confirm-dialog; needs the desktop shell") },
  "app-update": { name: "Update the app and the engine without lost work", size: "medium", ui: missing("the bottom of the sidebar, and the account settings tab", "wait-progress, status-badge"), question: "T3 can update its own server. Skynet ships one pinned version. The plan is that T3's own update stays off. Is that right?" },
  "broadcast-chat": { name: "Send one message to several chats", size: "medium", ui: missing("the composer", "composer, sidebar selection, count-badge") },
  "home-widgets": { name: "Widgets for the phone's home screen, made by an agent", size: "large", ui: missing("Skynet's phone app, with a list in the desktop settings", "info-rows, progress-bar") },
  wrapped: { name: "Wrapped: a summary of a period", size: "small", ui: missing("the usage settings tab", "SessionStatsCard, share-dialog, shared/charts") },
  "background-service": { name: "Keep the engine running after the app closes", size: "medium", ui: missing("the CLIs settings tab", "settings-row, status-badge") },
  "custom-frontends": { name: "Use another front end on the engine", size: "medium", ui: missing("Developer part of the Mods settings tab", "settings-row, confirm-dialog"), question: "In Skynet the screen is always Skynet's. Is this feature wanted at all? If not, mark it as replaced." },
  "managed-policy": { name: "Rules of an administrator for all users of a machine", size: "medium", ui: missing("a lock mark with a reason on each locked setting", "settings-row, tooltip-button, status-badge") },
  telemetry: { name: "Choice for telemetry and for an own trace server", size: "small", ui: missing("the Privacy settings tab", "settings-row, segmented"), question: "The adapter switches T3's telemetry off. Must a user be able to switch it on, or does it stay off?" },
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
  { name: "Remote mode, linked Macs and paired phones", where: "features/settings/components/LinkedMacsSection.tsx, features/desktop-link/", dependsOn: ["rpc:orchestration.subscribeShell", "rpc:orchestration.subscribeThread", "command:thread.guest-share.close"] },
  { name: "Names that a CLI gives to its own chat", where: "chat list", dependsOn: ["command:thread.metadata.update", "setting:threadTitleInstructions"] },
  { name: "Rewind refusal with a clear reason", where: "local-engine/src/checkpoints.ts", dependsOn: ["command:checkpoint.rollback", "account-field:supportsConversationRollback", "capability:threads.canRollbackThread"] },
  { name: "Chat sharing through Skynet's server", where: "features/agent-panel/components/ChatShareDialog.tsx", dependsOn: ["rpc:orchestration.getThreadProjection"] },
  { name: "Account connectors (GitHub, Hugging Face, Slack and others)", where: "features/connectors/", dependsOn: ["setting:mcpServers"] },
  { name: "MCP server for outside agents", where: "backend, cli-mcp", dependsOn: ["mcp-tool:t3_thread_send", "mcp-tool:t3_thread_read"] },
  { name: "Skills, plugins, mods and instructions of the user", where: "features/settings/components/SkillsTab.tsx, InstalledPlugins.tsx, ModsTab.tsx", dependsOn: ["setting:disabledSkills", "account-field:skills", "account-field:slashCommands"] },
  { name: "Chat schedules", where: "features/agent-panel/components/SchedulesDialog.tsx", dependsOn: ["command:message.dispatch"] },
  { name: "Chat secrets", where: "features/agent-panel/components/ChatSecretCard.tsx", dependsOn: ["item:secret_request"] },
  { name: "Notifications of Skynet, also on the phone", where: "features/settings/components/NotificationsTab.tsx", dependsOn: ["shell-stream:thread.updated"] },
  { name: "Cloud environments for chats", where: "features/agent-panel/components/ChatEnvironmentDialog.tsx", dependsOn: [] },
  { name: "Follow-ups of a pull request", where: "features/agent-panel/components/PullRequestFollowUps.tsx", dependsOn: ["command:thread.pull-request.watch", "command:message.dispatch"] },
  { name: "Call holds and optimization with the user's CLI accounts", where: "backend, run-clis", dependsOn: ["command:thread.create", "command:message.dispatch", "account-field:instanceId"] },
  { name: "Summary of the thinking, and facts about a turn", where: "shared/ui/agent/thinking-section.tsx, turn-stats.ts", dependsOn: ["item:reasoning", "event:run.updated", "event:provider-turn.updated"] },
  { name: "Import of old Skynet chats", where: "docs/IMPORT_OLD_CHATS.md, local-engine/src/import.ts", dependsOn: ["rpc:agentSessions.import", "rpc:agentSessions.scan", "rpc:server.importAcpRegistrySession"] },
];
