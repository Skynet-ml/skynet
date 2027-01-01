/**
 * Serves one LocalChat to Skynet's local backend: an authenticated HTTP API on 127.0.0.1.
 *
 * - `POST /v1/<group>/<method>`: JSON array of arguments in, `{"result"}` or `{"error"}` out.
 * - `GET /v1/stream/<chatId>`: one ChatUpdate per line.
 *   `POST /v1/stream/loadEarlier` with `[chatId]` adds older turns to the open streams of that chat, as a new snapshot line.
 * - `GET /v1/watch/threads|clones|providers|schedules|devices|phoneAccess|outsideApps|connect|sshComputers|projectCopies|homeWidgets|agentTheme|browserServers|keybindings|connection`, `GET /v1/watch/worktrees|suggestions|handoff|movedChat|linkedSchedules|guestLinks|browserPages/<chatId>`, `install/<account>`: `{"type":"value","value"}` lines.
 * - `POST /v1/providers/signIn`, `POST /v1/terminal/open`, `POST /v1/toolRelay/open`, `POST /v1/devices/openScreen`, `POST /v1/browser/openView`: a `{"type":"session","id"}` line, then `value` lines.
 *   `POST /v1/session/<id>/<method>` calls the session. A closed request cancels the sign-in or detaches the terminal.
 *
 * Every line stream also has `{"type":"heartbeat"}` lines. An `error` line is the last line.
 */
import { createHash, randomUUID, timingSafeEqual } from "node:crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { NO_SIGN_OUT_HEADER, withoutSignOut } from "./sign-out-gate.ts";
import { LocalChatError, type BrowserPageEvent, type BrowserPageSession, type DeviceEvent, type DeviceEventsSession, type DeviceScreenEvent, type DeviceScreenSession, type GitRunEvent, type GitRunSession, type LocalChat, type LocalChatErrorCode, type OpenChat, type SignInSession, type SignInStep, type TerminalSession, type ToolRelayEvent, type ToolRelaySession, type Unsubscribe, type VisualTheme } from "./types.ts";

export interface HeadlessOptions {
  readonly chat: LocalChat;
  /** The caller makes it. Every request must carry `Authorization: Bearer <token>`. */
  readonly token: string;
  /** Default: a free port. The address is always 127.0.0.1. */
  readonly port?: number;
}

export interface Headless {
  readonly url: string;
  close(): Promise<void>;
}

const MIB = 1024 * 1024;
const BODY_LIMIT = MIB;
/** T3 accepts 80 MB of images in one message, and base64 adds a third. */
const SEND_BODY_LIMIT = 128 * MIB;
/** Bytes that may wait for a slow reader, on top of the largest single line. */
const QUEUE_LIMIT = 4 * MIB;
const HEARTBEAT_MS = 15_000;
const STALLED_MS = 60_000;

const STATUS: Record<LocalChatErrorCode, number> = {
  invalid: 400,
  not_found: 404,
  refused: 409,
  unsupported: 422,
  not_implemented: 501,
  disconnected: 503,
};

type Group = Exclude<keyof LocalChat, "connectionState" | "onConnectionState" | "close">;

/** These calls get a code, a key or a password. T3 can repeat the input in the text of an error, so the log gets its name only. */
const SECRET = new Set([
  "computerLinks/connect", "connect/allowJoin", "connect/confirmEmailCode", "connect/setAccess", "connect/signIn", "deviceHosts/check", "deviceHosts/save", "deviceHosts/testComputer", "guestLinks/create", "issueTrackers/connect", "linkedSchedules/save", "mcp/finishServerSignIn", "mcp/register", "mcp/saveServer", "providers/save", "providers/setApiKey", "providers/setModelServer", "requests/saveReference", "requests/saveSecret", "requests/storeReference", "requests/storeSecret", "schedules/save", "secretSources/check", "secretSources/read", "sourceControl/saveLogin", "speech/finishSignIn", "speech/saveKey", "sshComputers/answer", "traceServer/check", "traceServer/save",
]);

/** Takes a callback, so it has its own route. */
const STREAMED = "streamed";

/**
 * The only methods that a request can reach, with the kinds of their arguments: string, number, boolean,
 * object, array; `?` marks an optional one. A method that is in types.ts but not here is a type error.
 */
export const METHODS = {
  threads: {
    list: "", isGone: "s", watch: STREAMED, create: "o", get: "s", loadEarlier: "s", find: "ss", rename: "ss", regenerateTitle: "s", setArchived: "sb", setPinned: "sb", markRead: "ss?", markUnread: "s",
    delete: "s", fork: "o", mergeBack: "s", dropUnused: "s", search: "s", linkTitles: "a", family: "s", nativeWork: "s", moveToProject: "ss", moveToFolder: "ss", leaveProject: "s",
  },
  stream: { open: STREAMED },
  turns: {
    send: "so", stop: "s", stopSubagent: "ss", resumeQueue: "ss?", cancelQueued: "ss", editQueued: "sss", promoteQueued: "ss", reorderQueued: "sss?", setModel: "so",
    setPermissionMode: "ssb?s?", setInteractionMode: "ss", stopState: "s", forceStop: "ss?",
    recovery: "s", resume: "s", retrySetup: "ss", disconnect: "s", restartSession: "s",
  },
  approvals: { answerApproval: "so", answerQuestion: "so", dismissQuestion: "ss" },
  checkpoints: { list: "s", diff: "snn", rewindOptions: "ss", rewind: "so" },
  worktrees: { listRefs: "s", create: "o", remove: "o", info: "s", move: "ss", fastCheckout: "b?", settings: "", changeSettings: "o", newChatMode: "s", layoutCommands: "s", approveLayoutCommand: "o", cancelSetup: "s", watchSetup: STREAMED },
  chatSettings: { get: "", change: "o" },
  textGeneration: { get: "", set: "o", rules: "", changeRules: "o", generators: "", saveGenerator: "o", setGeneratorEnabled: "sb", removeGenerator: "s", testGenerator: "s" },
  projectRules: { get: "s", change: "so" },
  projects: {
    lookupRepository: "o", cloneSettings: "", changeCloneSettings: "o", cloneFolder: "o", clone: "o", cancelClone: "s", retryClone: "s", removeClone: "s", watchClones: STREAMED,
    repositories: "s", suggestedRepositories: "s", addRepository: "ss", removeRepository: "ss", addableToWorktree: "s", addToWorktree: "ss",
    settleActions: "s", setSettleAction: "o", setupActions: "s", setSetupAction: "o", defaultModel: "s", setDefaultModel: "o",
  },
  keepAwake: { set: "b", activity: "", setActivity: "o", seen: "o", lastFreeze: "", load: "" },
  voiceWords: { list: "s?", save: "as?" },
  speech: {
    engine: "", downloadModel: "s", cancelDownload: "s", removeModel: "s", useModel: "s", linkModels: "s", setAcceleration: "s", setKeepLoaded: "s", prepare: "", unload: "",
    keys: "", saveKey: "ss", removeKey: "s", startSignIn: "b?", signInStatus: "s", finishSignIn: "o", openRouterModels: "", transcribe: "o", startLive: "o", sendLive: "o", finishLive: "s", stopLive: "s",
    cleanUpModel: "", setCleanUpModel: "o?", cleanUp: "o",
  },
  readAloud: { voices: "s", downloadModel: "s", cancelDownload: "s", removeModel: "s", linkModels: "s", prepare: "s", math: "o", start: "o", audio: "s", timings: "o", stop: "s" },
  agentTheme: { background: "s", watch: STREAMED },
  keybindings: { list: "", set: "oo?", remove: "o", watch: STREAMED },
  organise: { setOrder: "aa?", adoptOrder: "a", setDone: "sb", setAutoDone: "sb", snooze: "ss?", setGroup: "ss?", setTag: "ssb", settings: "", changeSettings: "o" },
  skills: { list: "ss?", disabled: "", setEnabled: "sb", ofFolder: "s", setOfFolder: "o" },
  slashCommands: { list: "ss?" },
  models: { list: "s", listClis: "", publicName: "ss", preferences: "", setFavorite: "ssb", lists: "", setLists: "so", copyLists: "a", setDefault: "o?", setFallback: "o?", forNewChat: "s?" },
  providers: { list: "", watch: STREAMED, refresh: "s?", save: "o", remove: "s", searchRegistry: "s", startUpdate: "s", updateState: "s", signIn: STREAMED, signOut: "s", setUsageAccess: "ss", setApiKey: "ss", setColor: "ss?", modeLimits: "ss", modelServers: "s", setModelServer: "o", disableModelServer: "ss", acceptSignInAddress: "ss", startInstall: "s", cancelInstall: "ss", watchInstall: STREAMED, unfinishedSignIns: "s", removeSignIn: "ss", canRemoveInstall: "s", removeInstall: "s", setOrder: "a" },
  usage: { summary: "o", refreshRates: "", limits: "", context: "s", accounts: "", redeemReset: "ss?", prices: "", setPrice: "o", setName: "o" },
  usageSources: { list: "", refresh: "", save: "o", setEnabled: "sb", remove: "s", redeemReset: "sss" },
  terminal: { open: STREAMED },
  toolRelay: { open: STREAMED },
  suggestions: { watch: STREAMED, enabled: "b?" },
  mcp: {
    register: "so", unregister: "s", serverName: "s", failures: "", signIn: "o", signInFinished: "o", approvals: "", revokeApprovals: "a",
    servers: "", serverIcons: "", setServer: "o", startServerSignIn: "o", finishServerSignIn: "o", signOutServer: "o", removeServer: "o", setServerInFolder: "o", serverSetup: "o", saveServer: "o", foundServers: "", agentServersOff: "", setAgentServer: "sb", signInChoice: "s", dismissSignIn: "s",
  },
  mcpScope: { get: "o", setChat: "so", setFolder: "so" },
  import: { scan: "o?", import: "a", delete: "s", used: "s" },
  handoff: { linked: "", options: "s", start: "sss?s?", retry: "s", proceed: "ss", cancel: "s", watch: STREAMED, limit: "s", adopt: "s" },
  movedChat: { watch: STREAMED, loadEarlier: "s", send: "so", addFile: "so", stop: "s", forceStop: "s", choices: "s", setModel: "so", setPermissionMode: "ss", setInteractionMode: "ss", servers: "s", openPort: "sn", closePort: "sn", answerApproval: "so", answerQuestion: "so", dismissQuestion: "ss" },
  requests: { read: "ss", saveSecret: "sso", declineSecret: "ss", storeSecret: "ss", saveReference: "sso", storeReference: "so", useLinked: "sss", declineLink: "ss", declineHandoff: "ss", closeReport: "sss", sendToMaker: "ss?" },
  homeWidgets: { watch: STREAMED, track: "o", refresh: "sss", ask: "ss", edit: "so", dismiss: "s", remove: "s" },
  browser: {
    watchServers: STREAMED, stopServer: "nn", agentAccess: "s?", setAgentAccess: "o", report: "o", clearProfile: "s",
    watchPages: STREAMED, openPage: "o", closePage: "ss", resizePage: "sso?", adjustPage: "sso", openView: STREAMED, readDownload: "sss", sendFiles: "o",
  },
  storage: { database: "", shrinkDatabase: "", cleanup: "", changeCleanup: "o", runCleanup: "", lastCleanup: "" },
  managedPolicy: { get: "" },
  changes: { turns: "so", repositories: "s", preview: "so", commits: "ss?s?", fileContents: "so" },
  git: { watchStatus: STREAMED, watchRepositories: STREAMED, run: STREAMED, createBranch: "ss", switchBranch: "ss", pull: "ss?", init: "s", watchBranch: STREAMED, refreshBranch: "s" },
  pullRequests: { watchLinks: STREAMED, link: "ss", unlink: "ss", setWatching: "ssb", resolve: "ss", prepare: "o" },
  pullReviews: {
    list: "", locate: "ss?", glance: "ss?", summary: "ss?", checks: "o", get: "ob?", watch: STREAMED, merge: "oo", run: "oo", comment: "os", reply: "oss", setResolved: "osb", setViewed: "osb", submitReview: "oo",
    react: "oo", edit: "oo", editComment: "oos", labels: "o", setLabel: "osb", reviewers: "os?", requestReviewer: "oob", stack: "o", runStack: "oo", artifacts: "oo", filterOptions: "o", breakdown: "o", chats: "o", omittedPatch: "os", commitPatch: "os", fileContents: "oo",
  },
  reviewGuides: { get: "o", write: "o", settings: "", changeSettings: "o" },
  secretSources: { list: "", save: "o", remove: "s", check: "o", read: "ao?" },
  sourceControl: { discover: "", publishHost: "sss?", publish: "so", mergeMethod: "s?", setMergeMethod: "o", setOffered: "o", setAccount: "o", setHostOn: "o", saveLogin: "o", startAppSignIn: "o", appSignInState: "o", cancelAppSignIn: "o", appSignOut: "o", appAccess: "o", starred: "", star: "" },
  issues: {
    list: "o", get: "sb?", olderComments: "ss", choices: "s", create: "o", edit: "so", comment: "ss", setState: "ss", setLabels: "sa", setAssignees: "sa",
    states: "a", watchLinks: STREAMED, link: "ss", unlink: "ss", templates: "s", react: "so",
  },
  issueTrackers: { list: "", connect: "o", disconnect: "o", bind: "o" },
  files: { browse: "s", list: "ss?", find: "ss", locate: "ss", listIgnored: "ss", searchText: "so", read: "ss", save: "so" },
  media: { readFile: "ss", attachments: "s", readAttachment: "o" },
  visuals: { open: "ssb?", watchTheme: STREAMED, toolInfo: "sss", callTool: "ssso", readResource: "sss", updateModelContext: "sso" },
  devices: { watch: STREAMED, setUp: "", refresh: "", setAgentsAllowed: "b", start: "o", stop: "o", picture: "o", openScreen: STREAMED, agentAccess: "s?", setAgentAccess: "o" },
  deviceTools: { detail: "o", act: "oo", elements: "o", fold: "o", setFold: "ob", openEvents: STREAMED },
  deviceHosts: { list: "", save: "o", remove: "s", check: "o", testComputer: "o", retry: "s", inspectTools: "", updateTool: "s", finishSetUp: "", turnOff: "", stopAll: "" },
  phoneAccess: { watch: STREAMED, setNetworkAccess: "b", setTailscale: "o", createLink: "o", cancelLink: "s", revokeDevice: "s", revokeAllDevices: "" },
  computerLinks: { list: "", here: "", changeHere: "o", looks: "", loads: "", invite: "o", inviteTo: "ss", connect: "s", disconnect: "s", chats: "s", ports: "", openPort: "sn", closePort: "sn", startOptions: "", start: "o" },
  editors: { list: "", open: "o", link: "o" },
  triage: { prepare: "o" },
  projectCopies: { browse: "o", prepare: "o", files: "o", start: "o", cancel: "ss", retry: "ss", dismiss: "ss", watch: STREAMED },
  sshComputers: { hosts: "", watch: STREAMED, add: "o", distros: "", addWsl: "o", wslHome: "s", openWslFolder: "o", cancelAdd: "", answer: "ss", dismissPrompt: "s", reconnect: "s", remove: "s" },
  outsideApps: { watch: STREAMED, setEnabled: "b", allow: "ss", deny: "s" },
  connect: { watch: STREAMED, signIn: "", cancelSignIn: "", signOut: "", setAccess: "o", setLiveActivities: "b", check: "", setDeviceApproval: "b", approveDevice: "s", revokeDevice: "s", allowJoin: "ss", rejectJoin: "s", sendEmailCode: "s", confirmEmailCode: "s", connectComputer: "ss" },
  guestLinks: { overview: "", setEnabled: "b", watch: STREAMED, create: "s", close: "ss", send: "ss", dismiss: "ss" },
  diagnostics: { read: "b?", history: "n", retryMonitor: "", stopProcess: "ns", openLogs: "" },
  traceServer: { read: "", save: "o", check: "ss" },
  wrapped: { read: "s" },
  workflows: {
    enabled: "b?", watch: STREAMED, watchCount: STREAMED, run: "s", runOfChat: "s", about: "ss?", answer: "ssss?", resume: "s", cancel: "s", files: "", saveFile: "ss", deleteFile: "s",
    start: "ss?", skippedKept: "n?", ofChat: "s", chatScript: "ss",
  },
  schedules: { watch: STREAMED, save: "o", setEnabled: "sb", runNow: "s", remove: "s", rotateWebhook: "s", deliveries: "s", delivery: "ss" },
  linkedSchedules: { watch: STREAMED, save: "so", setEnabled: "ssb", runNow: "ss", remove: "ss", rotateWebhook: "ss", deliveries: "ss", delivery: "sss", choices: "s", branches: "ss" },
  linkedImport: { scan: "s", import: "sa" },
} as const satisfies { readonly [G in Group]: { readonly [M in keyof Required<LocalChat[G]>]: string } };

const SESSION_METHODS: Readonly<Record<string, string>> = { reply: "o", answer: "o", allow: "a", cancel: "", write: "s", resize: "nn", clear: "", close: "" };

const KINDS: Readonly<Record<string, (value: unknown) => boolean>> = {
  s: (value) => typeof value === "string",
  n: (value) => typeof value === "number",
  b: (value) => typeof value === "boolean",
  o: (value) => typeof value === "object" && value !== null && !Array.isArray(value),
  a: Array.isArray,
};

/** An answer that comes from this API and not from the adapter. */
class HttpError extends Error {
  readonly status: number;
  readonly code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

interface Session {
  readonly target: SignInSession | BrowserPageSession | TerminalSession | GitRunSession | DeviceScreenSession | DeviceEventsSession | ToolRelaySession;
  /** Ends the line stream. The session itself is already over. */
  finish(): void;
}

export async function startHeadless({ chat, token, port = 0 }: HeadlessOptions): Promise<Headless> {
  if (!token) throw new LocalChatError("invalid", "startHeadless needs a token.");
  const expected = digest(`Bearer ${token}`);
  const sessions = new Map<string, Session>();
  const leaving = new Set<Promise<unknown>>();
  const streams = new Map<OpenChat, string>();
  let hosts: ReadonlyArray<string> = [];

  const handle = async (request: IncomingMessage, response: ServerResponse): Promise<void> => {
    // A web page can reach 127.0.0.1, also through its own DNS name. It always shows itself here.
    if (!hosts.includes(request.headers.host ?? "")) throw new HttpError(403, "forbidden", "Unknown Host header.");
    if (request.headers.origin !== undefined) throw new HttpError(403, "forbidden", "Browsers cannot use this API.");
    if (!timingSafeEqual(digest(request.headers.authorization ?? ""), expected)) {
      throw new HttpError(401, "unauthorized", "Wrong or missing token.");
    }
    const [version, first = "", second = "", third, ...rest] = pathOf(request);
    const unknown = () => new HttpError(404, "not_found", "Unknown method or path.");
    const repository = first === "watch" && second === "git" ? rest.shift() : undefined;
    if (version !== "v1" || rest.length > 0) throw unknown();

    if (request.method === "GET") {
      const subscribe = subscription(chat, streams, first, second, third, repository);
      if (!subscribe) throw unknown();
      return follow(response, subscribe);
    }
    if (request.method !== "POST") throw new HttpError(405, "method_not_allowed", "Use GET or POST.");

    if (first === "session") {
      const session = sessions.get(second);
      const kinds = third !== undefined && Object.hasOwn(SESSION_METHODS, third) ? SESSION_METHODS[third] : undefined;
      if (!session || kinds === undefined || !(third! in session.target)) throw unknown();
      const args = checkArguments(await readArguments(request, BODY_LIMIT), kinds);
      await invoke(session.target, third!, args);
      if (third === "cancel" || third === "close") session.finish();
      return answer(response, 200, { result: null });
    }

    if (first === "stream" && second === "loadEarlier" && third === undefined) {
      const [chatId] = checkArguments(await readArguments(request, BODY_LIMIT), "s") as [string];
      const open = [...streams].filter(([, name]) => name === chatId);
      if (open.length === 0) throw new LocalChatError("not_found", "This chat has no open stream.");
      await Promise.all(open.map(([stream]) => stream.loadEarlier()));
      return answer(response, 200, { result: null });
    }

    const methods: Readonly<Record<string, string>> | undefined = Object.hasOwn(METHODS, first) ? METHODS[first as Group] : undefined;
    const kinds = methods && Object.hasOwn(methods, second) ? methods[second] : undefined;
    if (kinds === undefined || third !== undefined) throw unknown();
    const route = `${first}/${second}`;
    if (route === "providers/signIn") {
      const [account] = checkArguments(await readArguments(request, BODY_LIMIT), "s") as [string];
      return openSession(response, (emit) => chat.providers.signIn(account, emit), (session) => session.cancel(), (step: SignInStep) => step.type === "done" || step.type === "failed");
    }
    if (route === "devices/openScreen") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["devices"]["openScreen"]>[0]];
      return openSession(response, (emit) => chat.devices.openScreen(input, emit), (session) => session.detach(), (event: DeviceScreenEvent) => event.type === "ended");
    }
    if (route === "browser/openView") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["browser"]["openView"]>[0]];
      return openSession(response, (emit) => chat.browser.openView(input, emit), (session) => session.detach(), (event: BrowserPageEvent) => event.type === "ended");
    }
    if (route === "deviceTools/openEvents") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["deviceTools"]["openEvents"]>[0]];
      return openSession(response, (emit) => chat.deviceTools.openEvents(input, emit), (session) => session.detach(), (_: DeviceEvent) => false);
    }
    if (route === "toolRelay/open") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["toolRelay"]["open"]>[0]];
      return openSession(response, (emit) => chat.toolRelay.open(input, emit), (session) => session.detach(), (_: ToolRelayEvent) => false);
    }
    if (route === "terminal/open") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["terminal"]["open"]>[0]];
      return openSession(response, (emit) => chat.terminal.open(input, emit), (session) => session.detach(), (output: { readonly type: string }) => output.type === "exit");
    }
    if (route === "git/run") {
      const [input] = checkArguments(await readArguments(request, BODY_LIMIT), "o") as [Parameters<LocalChat["git"]["run"]>[0]];
      return openSession(response, (emit) => chat.git.run(input, emit), (session) => session.detach(), (event: GitRunEvent) => event.type === "done" || event.type === "failed");
    }
    if (route === "visuals/watchTheme") {
      const [chatId, theme] = checkArguments(await readArguments(request, BODY_LIMIT), "so") as [string, VisualTheme];
      return follow(response, (emit) => chat.visuals.watchTheme(chatId, theme, (value) => emit({ type: "value", value }), (error) => emit({ type: "error", error })));
    }
    if (kinds === STREAMED) throw unknown();
    const args = checkArguments(await readArguments(request, route in WITH_FILES ? SEND_BODY_LIMIT : BODY_LIMIT), kinds);
    // The input with the files is always the last argument.
    if (route in WITH_FILES) args.push(WITH_FILES[route as keyof typeof WITH_FILES](args.pop() as Record<string, unknown>));
    answer(response, 200, { result: (await invoke(chat[first as Group], second, args)) ?? null });
  };

  /** A session cannot start again by itself, so a reader that is too slow loses it. */
  const openSession = async <S extends SignInSession | BrowserPageSession | TerminalSession | GitRunSession | DeviceScreenSession | DeviceEventsSession | ToolRelaySession, V>(
    response: ServerResponse,
    open: (emit: (value: V) => void) => Promise<S>,
    leave: (session: S) => unknown,
    isLast: (value: V) => boolean,
  ): Promise<void> => {
    const early: V[] = [];
    const id = randomUUID();
    let lines: Lines | undefined;
    let over = false;
    const finish = () => {
      over = true;
      sessions.delete(id);
      lines?.end();
    };
    const send = (value: V) => {
      if (over) return;
      if (lines!.write({ type: "value", value })) return void response.destroy();
      if (isLast(value)) finish();
    };
    const session = await open((value) => (lines ? send(value) : early.push(value)));
    const left = () => {
      if (over) return;
      over = true;
      sessions.delete(id);
      const done = (async () => leave(session))().catch(() => {});
      leaving.add(done);
      void done.then(() => leaving.delete(done));
    };
    if (response.destroyed) return left();
    response.once("close", left);
    sessions.set(id, { target: session, finish });
    lines = new Lines(response);
    lines.write({ type: "session", id });
    early.forEach(send);
  };

  const server = createServer((request, response) => {
    response.on("error", () => {}); // The reader went away; "close" does the work.
    const answered = () => handle(request, response);
    (request.headers[NO_SIGN_OUT_HEADER] === undefined ? answered() : withoutSignOut(answered)).catch((error: unknown) => {
      if (response.headersSent) return response.destroy();
      const known = describe(error);
      if (known.status === 500) {
        const path = request.url?.split("/", 4).join("/") ?? "";
        const secret = SECRET.has(path.split("?", 1)[0]!.replace("/v1/", ""));
        console.error(`headless: ${request.method} ${path} failed:`, secret ? (error as Error)?.name : error);
      }
      answer(response, known.status, { error: known.body });
      // Reads the rest of the body. A close with unread data resets the connection, and the caller can lose the answer.
      request.resume();
    });
  });
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", resolve);
  });
  const { port: bound } = server.address() as AddressInfo;
  hosts = [`127.0.0.1:${bound}`, `localhost:${bound}`];
  return {
    url: `http://127.0.0.1:${bound}`,
    async close() {
      const closed = new Promise<void>((resolve) => server.close(() => resolve()));
      server.closeAllConnections();
      await closed;
      await new Promise((resolve) => setImmediate(resolve)); // Lets the "close" events of the responses run.
      await Promise.all(leaving);
    },
  };
}

type Subscribe = (emit: (line: unknown) => void) => Unsubscribe;

function subscription(chat: LocalChat, streams: Map<OpenChat, string>, kind: string, name: string, chatId: string | undefined, repository?: string): Subscribe | undefined {
  const value = (emit: (line: unknown) => void) => (item: unknown) => emit({ type: "value", value: item });
  const failure = (emit: (line: unknown) => void) => (error: LocalChatError) => emit({ type: "error", error });
  if (kind === "stream" && name && chatId === undefined) {
    return (emit) => {
      emit({ type: "connection", state: chat.connectionState });
      const open = chat.stream.open(name, emit);
      streams.set(open, name);
      return () => {
        streams.delete(open);
        open();
      };
    };
  }
  if (kind !== "watch") return undefined;
  if (name === "worktrees" && chatId) return (emit) => chat.worktrees.watchSetup(chatId, value(emit), failure(emit));
  if (name === "git" && chatId) return (emit) => chat.git.watchStatus(chatId, value(emit), failure(emit), repository);
  if (name === "branch" && chatId) return (emit) => chat.git.watchBranch(chatId, value(emit), failure(emit));
  if (name === "repositories" && chatId) return (emit) => chat.git.watchRepositories(chatId, value(emit), failure(emit));
  if (name === "pullRequests" && chatId) return (emit) => chat.pullRequests.watchLinks(chatId, value(emit), failure(emit));
  if (name === "handoff" && chatId) return (emit) => chat.handoff.watch(chatId, value(emit), failure(emit));
  if (name === "movedChat" && chatId) return (emit) => chat.movedChat.watch(chatId, value(emit), failure(emit));
  if (name === "linkedSchedules" && chatId) return (emit) => chat.linkedSchedules.watch(chatId, value(emit), failure(emit));
  if (name === "issues" && chatId) return (emit) => chat.issues.watchLinks(chatId, value(emit), failure(emit));
  if (name === "install" && chatId) return (emit) => chat.providers.watchInstall(chatId, value(emit), failure(emit));
  if (name === "guestLinks" && chatId) return (emit) => chat.guestLinks.watch(chatId, value(emit), failure(emit));
  if (name === "browserPages" && chatId) return (emit) => chat.browser.watchPages(chatId, value(emit), failure(emit));
  if (name === "suggestions" && chatId) {
    return (emit) => chat.suggestions.watch(chatId, value(emit), failure(emit));
  }
  if (chatId !== undefined) return undefined;
  if (name === "threads") return (emit) => chat.threads.watch(value(emit), failure(emit));
  if (name === "pullReviews") return (emit) => chat.pullReviews.watch(value(emit), failure(emit));
  if (name === "workflows") return (emit) => chat.workflows.watch(value(emit), failure(emit));
  if (name === "schedules") return (emit) => chat.schedules.watch(value(emit), failure(emit));
  if (name === "workflowCount") return (emit) => chat.workflows.watchCount(value(emit), failure(emit));
  if (name === "clones") return (emit) => chat.projects.watchClones(value(emit), failure(emit));
  if (name === "providers") return (emit) => chat.providers.watch(value(emit), failure(emit));
  if (name === "homeWidgets") return (emit) => chat.homeWidgets.watch(value(emit), failure(emit));
  if (name === "agentTheme") return (emit) => chat.agentTheme.watch(value(emit), failure(emit));
  if (name === "browserServers") return (emit) => chat.browser.watchServers(value(emit), failure(emit));
  if (name === "devices") return (emit) => chat.devices.watch(value(emit), failure(emit));
  if (name === "phoneAccess") return (emit) => chat.phoneAccess.watch(value(emit), failure(emit));
  if (name === "outsideApps") return (emit) => chat.outsideApps.watch(value(emit), failure(emit));
  if (name === "connect") return (emit) => chat.connect.watch(value(emit), failure(emit));
  if (name === "keybindings") return (emit) => chat.keybindings.watch(value(emit), failure(emit));
  if (name === "projectCopies") return (emit) => chat.projectCopies.watch(value(emit), failure(emit));
  if (name === "sshComputers") return (emit) => chat.sshComputers.watch(value(emit), failure(emit));
  if (name === "connection") {
    return (emit) => {
      value(emit)(chat.connectionState);
      return chat.onConnectionState(value(emit));
    };
  }
  return undefined;
}

/**
 * Sends a subscription to one reader. A reader that is too slow loses the subscription, not the request:
 * it starts again when the queue is empty, and its first line (a snapshot or a full list) replaces what the reader missed.
 */
function follow(response: ServerResponse, subscribe: Subscribe): void {
  let current = 0;
  let lines: Lines | undefined;
  let unsubscribe: Unsubscribe | undefined;
  const halt = () => {
    current++;
    unsubscribe?.();
    unsubscribe = undefined;
  };
  const start = () => {
    const mine = ++current;
    if (lines) lines.largest = 0;
    const stop = subscribe((line) => {
      if (mine !== current) return;
      lines ??= new Lines(response);
      const full = lines.write(line);
      if ((line as { type?: string }).type === "error") {
        halt();
        lines.end();
      } else if (full) {
        halt();
        response.once("drain", () => !response.destroyed && start());
      }
    });
    if (mine === current) unsubscribe = stop;
    else stop();
    lines ??= new Lines(response);
  };
  response.once("close", halt);
  if (!response.destroyed) start();
}

/** NDJSON with a heartbeat. It drops a reader that takes nothing for a minute. */
class Lines {
  largest = 0;
  readonly #response: ServerResponse;
  readonly #timer: NodeJS.Timeout;
  #blockedSince: number | undefined;

  constructor(response: ServerResponse) {
    this.#response = response;
    response.writeHead(200, { "content-type": "application/x-ndjson", "cache-control": "no-store" });
    response.flushHeaders();
    response.on("drain", () => (this.#blockedSince = undefined));
    this.#timer = setInterval(() => {
      if (!response.writableNeedDrain) return void this.write({ type: "heartbeat" });
      this.#blockedSince ??= Date.now();
      if (Date.now() - this.#blockedSince >= STALLED_MS) response.destroy();
    }, HEARTBEAT_MS);
    response.once("close", () => clearInterval(this.#timer));
  }

  /** True when too much waits for the reader. */
  write(line: unknown): boolean {
    if (this.#response.writableEnded || this.#response.destroyed) return false;
    const text = Buffer.from(`${JSON.stringify(line, (_key, value) => (value instanceof Error ? describe(value).body : value))}\n`);
    this.largest = Math.max(this.largest, text.length);
    this.#response.write(text);
    return this.#response.writableLength > this.largest + QUEUE_LIMIT;
  }

  end(): void {
    clearInterval(this.#timer);
    this.#response.end();
  }
}

function describe(error: unknown): { status: number; body: { code: string; message: string; t3Tag?: string; reason?: string } } {
  if (error instanceof HttpError) return { status: error.status, body: { code: error.code, message: error.message } };
  if (error instanceof LocalChatError) {
    return { status: STATUS[error.code], body: { code: error.code, message: error.message, ...(error.t3Tag ? { t3Tag: error.t3Tag } : {}), ...(error.reason ? { reason: error.reason } : {}) } };
  }
  // The text of an unexpected error can hold paths or secrets. Only the local log gets it.
  return { status: 500, body: { code: "internal", message: "The chat engine failed." } };
}

function digest(text: string): Buffer {
  return createHash("sha256").update(text).digest();
}

function pathOf(request: IncomingMessage): string[] {
  try {
    return request.url!.split("?", 1)[0]!.split("/").slice(1).map(decodeURIComponent);
  } catch {
    throw new HttpError(400, "invalid", "The path is not valid.");
  }
}

async function readArguments(request: IncomingMessage, limit: number): Promise<unknown[]> {
  const tooLarge = () => new HttpError(413, "too_large", `The request is larger than ${limit} bytes.`);
  if (Number(request.headers["content-length"] ?? 0) > limit) throw tooLarge();
  const chunks: Buffer[] = [];
  let size = 0;
  // Not `for await`: leaving that loop destroys the socket, and the caller would never see the 413.
  await new Promise<void>((resolve, reject) => {
    request.on("data", (chunk: Buffer) => {
      size += chunk.length;
      if (size <= limit) return void chunks.push(chunk);
      chunks.length = 0;
      reject(tooLarge());
    });
    request.once("end", resolve);
    request.once("close", () => reject(new HttpError(400, "invalid", "The request ended early.")));
  });
  let body: unknown;
  try {
    body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    throw new HttpError(400, "invalid", "The body is not JSON.");
  }
  if (!Array.isArray(body)) throw new HttpError(400, "invalid", "The body must be a JSON array of arguments.");
  return body;
}

function checkArguments(sent: unknown[], kinds: string): unknown[] {
  const expected = kinds.match(/[a-z]\??/g) ?? [];
  // JSON has no `undefined`: `null` in the place of an optional argument means that it is left out.
  const args = sent.map((arg, index) => (arg === null && expected[index]?.endsWith("?") ? undefined : arg));
  const fits = args.length <= expected.length && expected.every((kind, index) => (kind.endsWith("?") && args[index] === undefined) || KINDS[kind[0]!]!(args[index]));
  if (!fits) throw new HttpError(400, "invalid", "Wrong number or kind of arguments.");
  return args;
}

/** JSON has no bytes: `data` of an attachment is base64. */
function toFiles(files: unknown): ReadonlyArray<unknown> {
  try {
    return (files as ReadonlyArray<{ data: string }>).map((file) => ({ ...file, data: Uint8Array.fromBase64(file.data) }));
  } catch {
    throw new HttpError(400, "invalid", "Each attachment needs base64 `data`.");
  }
}

/** The methods that take files. A message has one list, and an answer has one for each question. */
const sentFiles = (input: Record<string, unknown>) => (input["attachments"] === undefined ? input : { ...input, attachments: toFiles(input["attachments"]) });
const answeredFiles = (input: Record<string, unknown>) =>
  input["attachments"] === undefined
    ? input
    : { ...input, attachments: Object.fromEntries(Object.entries(input["attachments"] as object).map(([question, files]) => [question, toFiles(files)])) };
const oneFile = (piece: Record<string, unknown>) => (toFiles([piece]) as [Record<string, unknown>])[0];
const WITH_FILES = {
  "turns/send": sentFiles,
  "movedChat/send": sentFiles,
  "computerLinks/start": sentFiles,
  "browser/sendFiles": sentFiles,
  "movedChat/addFile": oneFile,
  "speech/transcribe": oneFile,
  "speech/sendLive": oneFile,
  "movedChat/answerQuestion": answeredFiles,
  "approvals/answerQuestion": answeredFiles,
};

async function invoke(target: object, method: string, args: unknown[]): Promise<unknown> {
  return (target as Record<string, (...args: unknown[]) => unknown>)[method]!(...args);
}

function answer(response: ServerResponse, status: number, body: unknown): void {
  if (response.destroyed) return;
  response.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  response.end(JSON.stringify(body));
}
