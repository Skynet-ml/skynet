/** `openLocalChat` gives Skynet's UI and backend one object for all local CLI chats. */
import { dirname, join } from "node:path";
import { withAccountPolicy } from "./account-policy.ts";
import { createApprovals } from "./approvals.ts";
import { createChanges } from "./changes.ts";
import { createChatSettings } from "./chat-settings.ts";
import { createCheckpoints } from "./checkpoints.ts";
import { T3Connection, type ConnectOptions } from "./connection.ts";
import type { Context } from "./context.ts";
import { createDiagnostics } from "./diagnostics.ts";
import { createEditors } from "./editors.ts";
import { createTraceServer } from "./trace-server.ts";
import { createDeviceHosts } from "./device-hosts.ts";
import { createDeviceTools } from "./device-tools.ts";
import { createDevices } from "./devices.ts";
import type { Exposure } from "./exposure.ts";
import { createFiles } from "./files.ts";
import { createGit } from "./git.ts";
import { createGuestLinks } from "./guest-links.ts";
import { createHandoff } from "./handoff.ts";
import { createMovedChat } from "./moved-chat.ts";
import { createOutsideApps } from "./outside-apps.ts";
import { createConnect, type ConnectConfig } from "./connect.ts";
import { createComputerLinks } from "./computer-links.ts";
import { createProjectCopies } from "./project-copies.ts";
import { createBrowser } from "./browser.ts";
import type { BrowserHost } from "./browser-host.ts";
import { createHomeWidgets } from "./home-widgets.ts";
import { createImport } from "./import.ts";
import { createIssueTrackers } from "./issue-trackers.ts";
import { createIssues } from "./issues.ts";
import { createKeepAwake } from "./keep-awake.ts";
import { createVoiceWords } from "./voice-words.ts";
import { createReadAloud } from "./read-aloud.ts";
import { createSpeech } from "./speech.ts";
import { createAgentTheme } from "./agent-theme.ts";
import { createMcp, detachInheritedTools } from "./mcp.ts";
import { createMcpScope } from "./mcp-scope.ts";
import { createMedia } from "./media.ts";
import { createVisuals } from "./visuals.ts";
import { linkedEngines } from "./linked-engine.ts";
import { createLinkedImport, createLinkedSchedules } from "./linked-work.ts";
import { createModels } from "./models.ts";
import { createOrganise } from "./organise.ts";
import { createSkills } from "./skills.ts";
import { PendingImports } from "./pending-imports.ts";
import { createPhoneAccess } from "./phone-access.ts";
import { createProviders, hasCursorSdk } from "./providers.ts";
import { createPullRequests } from "./pull-requests.ts";
import { createPullReviews } from "./pull-reviews.ts";
import { createProjectRules } from "./project-rules.ts";
import { createProjects } from "./projects.ts";
import { createRequests } from "./requests.ts";
import { createReviewGuides } from "./review-guides.ts";
import { createSourceControl } from "./source-control.ts";
import { withSavedPicks } from "./saved-picks.ts";
import { createSchedules } from "./schedules.ts";
import { Shell } from "./shell.ts";
import { createSecretSources } from "./secret-sources.ts";
import { createSlashCommands } from "./slash-commands.ts";
import { createKeybindings } from "./keybindings.ts";
import { createManagedPolicy } from "./managed-policy.ts";
import { createStorage } from "./storage.ts";
import { createStream } from "./stream.ts";
import { createSuggestions } from "./suggestions.ts";
import { createTerminal } from "./terminal.ts";
import { createToolRelay, type ToolRelay } from "./tool-relay.ts";
import { createTextGeneration } from "./text-generation.ts";
import { createThreads } from "./threads.ts";
import { createTurns } from "./turns.ts";
import { createWorkflowStart, type WorkflowServer } from "./workflow-start.ts";
import { createSshComputers } from "./ssh-computers.ts";
import type { LocalChat } from "./types.ts";
import { createUsage } from "./usage.ts";
import { createUsageSources } from "./usage-sources.ts";
import { createWorkflows } from "./workflows.ts";
import { createTriage } from "./triage.ts";
import { createWorktrees } from "./worktrees.ts";
import { createWrapped } from "./wrapped.ts";

export type * from "./types.ts";
export type * from "./chat-stream.ts";
export { LocalChatError } from "./types.ts";
export { connectConfig } from "./connect.ts";
export { BrowserHost } from "./browser-host.ts";
export { bootstrapTokenOf, FATAL_EXIT_CODES, SidecarStartError, startSidecar, type Sidecar, type SidecarOptions } from "./sidecar.ts";

/**
 * `stateFile` remembers imported chats whose permission mode T3 did not confirm yet. Set it whenever `import` is used.
 * `server` is how T3 was started. Without it, no workflow starts by hand, and the engine does not say whether the Cursor SDK is missing.
 * `browserHost` joins the browser of the desktop app. Without it, an agent's browser has no window.
 * `connect` is the service that makes this computer reachable from outside. Without it, `connect` says so and sends nothing.
 * `toolRelay` is open when the address of Skynet's tools must answer before this connection is there.
 * `exposure` belongs to the process that starts T3. Without it, `phoneAccess` cannot open the server to the network.
 */
export async function openLocalChat(options: ConnectOptions & { readonly stateFile?: string; readonly exposure?: Exposure; readonly server?: WorkflowServer; readonly browserHost?: BrowserHost; readonly connect?: ConnectConfig; readonly toolRelay?: ToolRelay }): Promise<LocalChat> {
  const connection = await T3Connection.connect({ ...options, linksComputer: options.connect !== undefined });
  const shell = new Shell(connection);
  const context: Context = { connection, shell, cursorSdkMissing: options.server !== undefined && !hasCursorSdk(options.server.entry) };
  const mcp = createMcp(context);
  const pending = options.stateFile ? new PendingImports(context, options.stateFile) : undefined;
  linkedEngines(connection).stateFolder = options.stateFile && dirname(options.stateFile);
  linkedEngines(connection).recover();
  const stopDetaching = detachInheritedTools(context);
  const { threads, turns } = withSavedPicks(context, {
    threads: createThreads(context, mcp, pending),
    turns: withAccountPolicy(context, createTurns(context)),
  });
  const guardedTurns = pending?.guard(turns) ?? turns;
  const handoff = createHandoff(context);
  const toolRelay = options.toolRelay ?? createToolRelay();
  const browser = createBrowser(context, options.browserHost, options.server?.baseDir);
  options.browserHost?.open(context, guardedTurns, async (chatId) => {
    const { on, folder } = await browser.agentAccess(shell.folderPath(shell.thread(chatId).projectId));
    return folder ?? on;
  });
  const outsideApps = createOutsideApps(context, options.stateFile && join(dirname(options.stateFile), "skynet-outside-apps.json"));
  const connect = createConnect(context, options.connect, options.stateFile && join(dirname(options.stateFile), "skynet-connect.json"));
  const sshComputers = createSshComputers(context, options.stateFile && dirname(options.stateFile));
  return {
    threads,
    stream: createStream(context),
    // The import guard is the outer one: no send passes it before T3 confirms approval-required.
    turns: guardedTurns,
    approvals: createApprovals(context),
    checkpoints: createCheckpoints(context),
    worktrees: createWorktrees(context),
    chatSettings: createChatSettings(context),
    textGeneration: createTextGeneration(context),
    projectRules: createProjectRules(context),
    keepAwake: createKeepAwake(context),
    voiceWords: createVoiceWords(context),
    speech: createSpeech(context),
    readAloud: createReadAloud(context),
    agentTheme: createAgentTheme(context),
    keybindings: createKeybindings(context),
    organise: createOrganise(context),
    skills: createSkills(context),
    slashCommands: createSlashCommands(context),
    models: createModels(context),
    projects: createProjects(context),
    providers: createProviders(context),
    usage: createUsage(context),
    usageSources: createUsageSources(context),
    suggestions: createSuggestions(context),
    terminal: createTerminal(context),
    toolRelay: toolRelay.api,
    mcp,
    mcpScope: createMcpScope(context),
    import: createImport(context, pending),
    handoff: pending?.guardMoves(handoff.api) ?? handoff.api,
    movedChat: createMovedChat(context),
    requests: createRequests(context, handoff),
    secretSources: createSecretSources(context, options.server),
    homeWidgets: createHomeWidgets(context, guardedTurns, options.stateFile && join(dirname(options.stateFile), "skynet-widget-requests.json")),
    browser,
    storage: createStorage(context),
    managedPolicy: createManagedPolicy(context),
    changes: createChanges(context),
    git: createGit(context),
    pullRequests: createPullRequests(context),
    pullReviews: createPullReviews(context),
    reviewGuides: createReviewGuides(context),
    sourceControl: createSourceControl(context),
    issues: createIssues(context),
    issueTrackers: createIssueTrackers(context),
    files: createFiles(context),
    media: createMedia(context),
    visuals: createVisuals(context),
    devices: createDevices(context),
    deviceTools: createDeviceTools(context),
    deviceHosts: createDeviceHosts(context),
    phoneAccess: createPhoneAccess(context, options.exposure),
    computerLinks: createComputerLinks(context),
    projectCopies: createProjectCopies(context),
    sshComputers: sshComputers.api,
    outsideApps: outsideApps.api,
    connect: connect.api,
    guestLinks: createGuestLinks(context, async (chatId) => pending?.check(chatId)),
    diagnostics: createDiagnostics(context),
    editors: createEditors(context),
    triage: createTriage(context),
    traceServer: createTraceServer(context),
    wrapped: createWrapped(context),
    schedules: createSchedules(context),
    linkedSchedules: createLinkedSchedules(context),
    linkedImport: createLinkedImport(context),
    workflows: createWorkflows(context, options.server && createWorkflowStart(options.server)),
    get connectionState() {
      return connection.state;
    },
    onConnectionState: (listener) => connection.onState(listener),
    async close() {
      pending?.close();
      toolRelay.close();
      stopDetaching();
      handoff.close();
      connect.close();
      await outsideApps.close();
      await sshComputers.close();
      shell.close();
      await connection.close();
    },
  };
}
