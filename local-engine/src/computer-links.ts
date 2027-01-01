/**
 * Links between this computer and other computers of the user. A link by code goes straight to the address in the code.
 * A link that `connectComputer` in connect.ts makes finds the computer through the relay and uses its public tunnel address.
 * A link works one way: the computer that pastes the code can use the computer that made it.
 */
import type { Context } from "./context.ts";
import { iso, postToEngine } from "./engine-http.ts";
import { newCommandId, origin, requirePermissionMode, toModelSelection, toSummary, unknownKind } from "./ids.ts";
import { answersAs, linkedChatId, linkedEngines, linkedProblem, type LinkedEngine } from "./linked-engine.ts";
import { toLoad } from "./keep-awake.ts";
import { requirePort } from "./port-forward.ts";
import { ORCHESTRATION, WS_METHODS, id, type RpcSuccess, type ServerProvider } from "./t3.ts";
import { moveToNewWorktree } from "./threads.ts";
import { createTurns } from "./turns.ts";
import { COMPUTER_KINDS, LINK_ACCESS, LocalChatError, type ComputerLinksApi, type LinkAccess, type LinkedChat, type LinkedChoice, type LinkedComputer, type LinkedStart, type LinkedStartInput, type LinkedStartOptions, type ThisComputer, type LinkProblem } from "./types.ts";

const PREFIX = "skynet-link:";
const LONGEST_CODE = 4_000;
const LONGEST_NAME = 200;
/** T3's `ENVIRONMENT_NAME_MAX_LENGTH`. */
const LONGEST_OWN_NAME = 64;
const LONGEST_TITLE = 80;
/** This computer in the choice between computers. */
const HERE = "here";
/** T3's weight of a computer that the user did not set. */
const NORMAL_WEIGHT = 50;

interface Invite {
  readonly address: string;
  readonly access: LinkAccess;
  readonly secret: string;
  /** Who made the code. A code of an older app has neither. */
  readonly environmentId?: string;
  readonly name?: string;
}

export const isLinkAccess = (value: unknown): value is LinkAccess => (LINK_ACCESS as readonly unknown[]).includes(value);
const isLoopback = (url: string): boolean => /^(localhost|127\.[\d.]+|\[::1\])$/.test(URL.parse(url)?.hostname ?? "");
const isAddress = (value: unknown): value is string => typeof value === "string" && /^https?:$/.test(URL.parse(value)?.protocol ?? "");

/** T3 checks that the access of the link is the access of the code, so the code carries it. */
const writeInvite = (invite: Invite): string => PREFIX + Buffer.from(JSON.stringify(invite)).toString("base64url");

function readInvite(code: unknown): Invite {
  const text = typeof code === "string" ? code.trim() : "";
  if (text.startsWith(PREFIX) && text.length <= LONGEST_CODE) {
    try {
      const value = JSON.parse(Buffer.from(text.slice(PREFIX.length), "base64url").toString()) as Partial<Invite> | null;
      if (value && isAddress(value.address) && isLinkAccess(value.access) && typeof value.secret === "string" && value.secret) {
        const text = (item: unknown) => (typeof item === "string" && item.trim() && item.length <= LONGEST_NAME ? item.trim() : undefined);
        const [environmentId, name] = [text(value.environmentId), text(value.name)];
        return { address: value.address, access: value.access, secret: value.secret, ...(environmentId ? { environmentId } : {}), ...(name ? { name } : {}) };
      }
    } catch {
      // The same answer as for every other text that is no code.
    }
  }
  throw new LocalChatError("invalid", "This is not a link code.", { reason: "not_a_code" satisfies LinkProblem });
}

type T3Reason = "unreachable" | "not_a_t3_environment" | "incompatible" | "self" | "pairing_rejected" | "expired" | "unknown_link" | "storage" | "disabled";

function problemOf(reason: T3Reason): LinkProblem {
  switch (reason) {
    case "unreachable":
    case "not_a_t3_environment":
      return "unreachable";
    case "pairing_rejected":
    case "expired":
      return "code_refused";
    case "incompatible":
      return "old_app";
    case "self":
      return "self";
    case "disabled":
      return "disabled";
    case "unknown_link":
    case "storage":
      return "unknown";
    default:
      unknownKind("link problem", reason);
      return "unknown";
  }
}

type PairReason = Extract<RpcSuccess<typeof WS_METHODS.peerLinksPairLink>, { type: "unsupported" }>["reason"];

function pairProblem(reason: PairReason): LinkProblem {
  switch (reason) {
    case "version":
      return "old_app";
    case "refused":
    case "link_access":
      return "disabled";
    case "unreachable":
      return "unreachable";
    default:
      unknownKind("link code answer", reason);
      return "unknown";
  }
}

async function explained<T>(work: Promise<T>): Promise<T> {
  try {
    return await work;
  } catch (error) {
    if (!(error instanceof LocalChatError) || error.t3Tag !== "PeerLinkError") throw error;
    const { reason } = error.cause as { readonly reason: T3Reason };
    throw new LocalChatError("refused", error.message, { cause: error.cause, t3Tag: error.t3Tag, reason: problemOf(reason) });
  }
}

/** Uses the one-time code of the other computer, so that this computer can use that one. When `stillWanted` throws, the link is undone, or the reason is `link_stays` or `not_ended_there`. */
export async function linkComputer(connection: Pick<Context["connection"], "call">, { address, access, secret, environmentId }: Omit<Invite, "name">, stillWanted = () => {}): Promise<{ readonly environmentId: string; readonly name: string }> {
  // Another computer can have this address now. T3's own check (`expectedEnvironmentId`) refuses each loopback address.
  if (environmentId && !(await answersAs(address, environmentId))) {
    throw new LocalChatError("refused", "The computer of this code does not answer.", { reason: "unreachable" satisfies LinkProblem });
  }
  stillWanted();
  let made = environmentId;
  try {
    const link = await explained(connection.call(WS_METHODS.peerLinksLink, { url: address, pairingCode: secret, access }));
    made = link.environmentId;
    stillWanted();
    return { environmentId: made, name: link.label };
  } catch (error) {
    // After a refusal there is no link. After a lost answer there can be one.
    if (!made || (error instanceof LocalChatError && error.t3Tag === "PeerLinkError")) throw error;
    try {
      stillWanted();
    } catch (ended) {
      const { removed, endedThere } = await connection.call(WS_METHODS.peerLinksUnlink, { environmentId: id<never>(made) }).catch((cause: unknown) => {
        throw new LocalChatError("refused", "The sign-in ended, but the computer can still be linked.", { cause, reason: "link_stays" });
      });
      if (removed && !endedThere) throw new LocalChatError("refused", "The link is removed here, but the other computer did not hear of it.", { reason: "not_ended_there" });
      throw ended;
    }
    throw error;
  }
}

const STATUS = { reachable: "online", unreachable: "offline", expired: "expired" } as const satisfies Record<string, LinkedComputer["status"]>;

const usable = (provider: ServerProvider): boolean =>
  provider.enabled && provider.installed && provider.status !== "error" && provider.status !== "disabled" && provider.auth.status !== "unauthenticated" && provider.availability !== "unavailable";

const modelKey = (account: string, model: string) => JSON.stringify([account, model]);

interface Load {
  readonly environmentId: string;
  readonly resources: RpcSuccess<typeof WS_METHODS.serverGetHostResources> | null;
  readonly alwaysOn: boolean;
  readonly weight?: number | undefined;
}

/** T3's `resolveEnvironmentMachineKind`. An older T3 knows no kind. */
const lookOf = ({ environment, settings }: RpcSuccess<typeof WS_METHODS.serverGetConfig>): ThisComputer => ({
  name: environment.label,
  ownName: settings.environmentName !== "",
  kind: settings.environmentIcon ?? environment.platform.machine ?? "server",
  foundKind: environment.platform.machine ?? "server",
  previewTunnel: settings.enablePreviewTunnel,
});

/** T3's `chooseLoadBalancedEnvironment`. The samples are fresh. */
export function leastLoaded(loads: readonly Load[]): string | null {
  let best: { environmentId: string; score: number; alwaysOn: boolean } | null = null;
  for (const { environmentId, resources, alwaysOn, weight = NORMAL_WEIGHT } of loads) {
    if (!Number.isFinite(weight) || weight <= 0) continue;
    if (!resources || resources.cpuUtilization === null || resources.cpuUtilization >= 0.95 || resources.cpuCount <= 0 || resources.totalMemoryBytes <= 0) continue;
    const memory = resources.availableMemoryBytes / resources.totalMemoryBytes;
    if (memory <= 0.05) continue;
    const score = weight * resources.cpuCount * (1 - resources.cpuUtilization) * memory;
    // A computer that is often off can leave in the middle of the work.
    if (!best || (alwaysOn === best.alwaysOn ? score > best.score : alwaysOn)) best = { environmentId, score, alwaysOn };
  }
  return best?.environmentId ?? null;
}

async function loadOf({ connection, environmentId }: LinkedEngine): Promise<Pick<Load, "environmentId" | "resources">> {
  const read = () => connection.call(WS_METHODS.serverGetHostResources, {}).catch(() => null);
  let resources = await read();
  // The first sample of a computer has no CPU load, because T3 compares two of them.
  if (resources?.cpuUtilization === null) {
    await new Promise((resolve) => setTimeout(resolve, 1_000));
    resources = await read();
  }
  return { environmentId, resources };
}

/** T3's base of a new worktree on another computer: the picked branch when that computer has it, else its default one. */
async function baseThere({ connection }: LinkedEngine, cwd: string, picked: string | undefined): Promise<string> {
  for (let cursor: number | undefined, first = true; picked && (first || cursor !== undefined); first = false) {
    // Only a refresh knows a branch that another app made since the last list.
    const page = await connection.call(WS_METHODS.vcsListRefs, { cwd, query: id(picked.slice(0, 256)), includeMatchingRemoteRefs: true, refresh: first, ...(cursor === undefined ? {} : { cursor }) });
    if (page.refs.some(({ name }) => name === picked)) return picked;
    cursor = page.nextCursor ?? undefined;
  }
  const { refs } = await connection.call(WS_METHODS.vcsListRefs, { cwd, limit: 2 });
  const base = (refs.find(({ isDefault }) => isDefault) ?? refs.find(({ current }) => current))?.name;
  if (!base) throw new LocalChatError("invalid", "The project has no branch there, so it cannot have a worktree.");
  return base;
}

export function createComputerLinks({ connection, shell }: Context): ComputerLinksApi {
  const engines = linkedEngines(connection);

  /** What each linked computer says of itself. One that does not answer now is not in the list. */
  const configsThere = async () => {
    const { links } = await explained(connection.call(WS_METHODS.peerLinksList, {}));
    const found = await Promise.all(
      links
        .filter(({ access, status }) => access === "full-access" && status === "reachable")
        .map(async ({ environmentId }) => {
          try {
            const engine = await engines.open(environmentId);
            return [{ engine, environmentId, config: await engine.connection.call(WS_METHODS.serverGetConfig, {}) }];
          } catch (error) {
            if (!(error instanceof LocalChatError)) throw error;
            return [];
          }
        }),
    );
    return found.flat();
  };

  const readComputer = async (engine: LinkedEngine) => {
    const [{ projects }, config] = await Promise.all([
      engine.connection.call(ORCHESTRATION.getArchivedShellSnapshot, {}),
      engine.connection.call(WS_METHODS.serverGetConfig, {}),
    ]);
    const own = (projectId: string) => JSON.stringify([engine.environmentId, projectId]);
    return {
      engine,
      name: engine.name || config.environment.label,
      alwaysOn: config.environment.alwaysOn !== false,
      projects: projects.map((project) => ({
        id: project.id,
        name: project.title,
        folder: project.workspaceRoot,
        // The same repository on two computers is one project.
        key: project.repositoryIdentity?.canonicalKey ?? own(project.id),
        // T3 finds the repository a moment later, so a choice from before that still fits.
        own: own(project.id),
      })),
      providers: config.providers.filter(usable),
    };
  };

  /** What each linked computer with full access has now, then this computer. */
  const readComputers = async () => {
    const { links } = await explained(connection.call(WS_METHODS.peerLinksList, {}));
    const full = links.filter(({ access, status }) => access === "full-access" && status !== "expired");
    const missing: string[] = [];
    const linked = await Promise.all(
      full.map(async ({ environmentId, label }) => {
        try {
          return [await readComputer(await engines.open(environmentId))];
        } catch (error) {
          if (!(error instanceof LocalChatError)) throw error;
          missing.push(label);
          return [];
        }
      }),
    );
    return { computers: [...linked.flat(), await readComputer({ environmentId: HERE, name: "", connection, shell })], missing };
  };

  /** The starts that did not end yet, by the id of their chat. */
  const starting = new Map<string, Promise<LinkedStart>>();
  /** The computer of each start whose answer was lost, by the id of its chat. */
  const unsure = new Map<string, string>();

  const startOne = async ({ chatId, project, model, text, permissionMode, weights = {}, computer: picked, options, interactionMode = "default", attachments = [], worktree }: LinkedStartInput): Promise<LinkedStart> => {
    const sendOn = async (engine: LinkedEngine) => {
      const { projectId, worktreePath } = engine.shell.thread(chatId);
      if (worktree && worktreePath === null) {
        const { fromOrigin } = worktree;
        const baseRef = await baseThere(engine, engine.shell.folderPath(projectId), worktree.baseRef);
        await moveToNewWorktree(engine, chatId, { type: "new-worktree", baseRef, ...(fromOrigin === undefined ? {} : { fromOrigin }) });
      }
      await createTurns(engine).send(chatId, { messageId: chatId, text, attachments });
    };
    const { computers } = await readComputers();
    // The answer to an earlier try was lost.
    const before = computers.find(({ engine }) => engine.environmentId !== HERE && [...engine.shell.threads()].some((thread) => thread.id === chatId));
    if (before) {
      await sendOn(before.engine);
      unsure.delete(chatId);
      return { id: linkedChatId(before.engine.environmentId, chatId), name: before.name };
    }
    // The chat can be on that computer, so another one must not do the same work.
    if (unsure.has(chatId) && !computers.some(({ engine }) => engine.environmentId === unsure.get(chatId))) throw linkedProblem("offline");
    const fitting = computers.flatMap(({ projects, providers, ...computer }) => {
      const place = projects.find(({ key, own }) => key === project || own === project);
      const provider = providers.find(({ instanceId, models }) => models.some(({ slug }) => modelKey(instanceId, slug) === model));
      const slug = provider?.models.find((item) => modelKey(provider.instanceId, item.slug) === model)?.slug;
      return place && provider && slug ? [{ ...computer, place, choice: { account: provider.instanceId, model: slug, ...(options ? { options } : {}) } }] : [];
    });
    const weightOf = (environmentId: string) => (Object.hasOwn(weights, environmentId) ? weights[environmentId] : undefined);
    const chosen = picked ?? leastLoaded(await Promise.all(fitting.map(async ({ engine, alwaysOn }) => ({ ...(await loadOf(engine)), alwaysOn, weight: weightOf(engine.environmentId) }))));
    const target = fitting.find(({ engine }) => engine.environmentId === chosen);
    if (!target) throw linkedProblem("no_computer");
    const { engine, name, place, choice } = target;
    if (engine.environmentId === HERE) return { id: null, name, here: { folder: place.folder, model: choice } };
    const [firstLine = ""] = (text.trim() || attachments[0]!.name).split("\n");
    unsure.set(chatId, engine.environmentId);
    await engine.connection.command({
      type: "thread.create",
      ...origin,
      commandId: newCommandId(),
      threadId: id(chatId),
      projectId: place.id,
      title: [...firstLine].slice(0, LONGEST_TITLE).join(""),
      modelSelection: toModelSelection(choice),
      runtimeMode: permissionMode,
      interactionMode,
      branch: null,
      worktreePath: null,
    }).catch((error: unknown) => {
      // T3 said no, so the chat is not there and a repeat is free to go to another computer.
      if (!(error instanceof LocalChatError && error.code === "disconnected")) unsure.delete(chatId);
      throw error;
    });
    try {
      await engine.shell.until(() => [...engine.shell.threads()].find((thread) => thread.id === chatId));
      await sendOn(engine);
    } catch (error) {
      // A repeat goes on in this chat. T3 never gives the id of a deleted chat again.
      if (error instanceof LocalChatError && error.code === "disconnected") throw error;
      await engine.connection.command({ type: "thread.delete", commandId: newCommandId(), threadId: id(chatId), onlyIfUnused: true }).then(() => unsure.delete(chatId), () => {});
      throw error;
    }
    unsure.delete(chatId);
    return { id: linkedChatId(engine.environmentId, chatId), name };
  };

  return {
    async list() {
      const { links } = await explained(connection.call(WS_METHODS.peerLinksList, {}));
      return links.map((link) => ({
        environmentId: link.environmentId,
        name: link.label,
        address: link.urls[0] ?? "",
        access: link.access,
        status: STATUS[link.status],
        expiresAt: iso(link.expiresAt),
        lastSeenAt: link.lastReachedAt === null ? null : iso(link.lastReachedAt),
        unfinishedImport: engines.hasUnfinishedImport(link.environmentId),
      }));
    },
    async here() {
      return lookOf(await connection.call(WS_METHODS.serverGetConfig, {}));
    },
    async changeHere(change) {
      if ("name" in change) {
        if (typeof change.name !== "string") throw new LocalChatError("invalid", "The name is not a text.");
        const environmentName = change.name.trim();
        if (environmentName.length > LONGEST_OWN_NAME) throw new LocalChatError("invalid", "The name is too long.");
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { environmentName } });
      } else if ("previewTunnel" in change) {
        if (typeof change.previewTunnel !== "boolean") throw new LocalChatError("invalid", "The value is true or false.");
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { enablePreviewTunnel: change.previewTunnel } });
      } else {
        if (!COMPUTER_KINDS.includes(change.kind)) throw new LocalChatError("invalid", "This is not a kind of computer.");
        const { foundKind } = lookOf(await connection.call(WS_METHODS.serverGetConfig, {}));
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { environmentIcon: change.kind === foundKind ? null : change.kind } });
      }
      return lookOf(await connection.call(WS_METHODS.serverGetConfig, {}));
    },
    async looks() {
      const found = (await configsThere()).map(({ environmentId, config }) => {
        const { name, kind } = lookOf(config);
        return [environmentId, { name, kind }] as const;
      });
      return Object.fromEntries(found);
    },
    async loads() {
      return (await configsThere()).flatMap(({ engine, environmentId, config }) => {
        const load = config.hostPressure && toLoad(config.hostPressure);
        if (!load) return [];
        const idHere = (chatId: string) => linkedChatId(environmentId, chatId);
        const named = [...engine.shell.threads()].filter(({ id: threadId }) => load.agents.some(({ chatId }) => chatId === threadId));
        return [{
          environmentId,
          name: lookOf(config).name,
          load: {
            ...load,
            agents: load.agents.map((agent) => ({ ...agent, chatId: agent.chatId === null ? null : idHere(agent.chatId) })),
            heavyChats: load.heavyChats.map(idHere),
          },
          titles: Object.fromEntries(named.map(({ id: threadId, title }) => [idHere(threadId), title])),
        }];
      });
    },
    async invite({ address, access }) {
      if (!isAddress(address) || !isLinkAccess(access)) throw new LocalChatError("invalid", "The address or the access does not fit.");
      const { environment } = await connection.call(WS_METHODS.serverGetConfig, {});
      const name = environment.label.trim().slice(0, LONGEST_NAME);
      const made = await postToEngine<{ id: string; credential: string; expiresAt: string }>(connection, "/api/auth/pairing-token", {
        label: "Computer link",
        access,
        purpose: "peer-link",
      });
      return { id: made.id, code: writeInvite({ address, access, secret: made.credential, environmentId: environment.environmentId, name }), expiresAt: iso(made.expiresAt), name };
    },
    async inviteTo(environmentId, access) {
      if (!environmentId || !isLinkAccess(access)) throw new LocalChatError("invalid", "The id or the access does not fit.");
      const answer = await explained(connection.call(WS_METHODS.peerLinksPairLink, { environmentId: id<never>(environmentId), access }));
      if (answer.type === "unsupported") throw new LocalChatError("refused", "The linked computer gave no code.", { reason: pairProblem(answer.reason) });
      // A loopback address is a tunnel of this computer, so another one prefers each other address.
      const address = answer.urls.find((url) => !isLoopback(url)) ?? answer.urls[0];
      if (!isAddress(address)) throw new LocalChatError("refused", "The linked computer has no address.", { reason: "unreachable" satisfies LinkProblem });
      const name = answer.label.trim().slice(0, LONGEST_NAME);
      return { code: writeInvite({ address, access, secret: answer.credential, environmentId, name }), expiresAt: iso(answer.expiresAt), name };
    },
    async connect(code) {
      const linked = await linkComputer(connection, readInvite(code));
      engines.recover();
      return linked;
    },
    async ports() {
      return engines.ports();
    },
    async openPort(environmentId, port) {
      if (!environmentId) throw new LocalChatError("invalid", "The id is empty.");
      requirePort(port);
      return { localPort: await engines.forwards(environmentId).open(port) };
    },
    async closePort(environmentId, port) {
      engines.forwards(environmentId).close(port);
    },
    async disconnect(environmentId) {
      if (!environmentId) throw new LocalChatError("invalid", "The id is empty.");
      await engines.finishImport(environmentId);
      const { removed, endedThere } = await explained(connection.call(WS_METHODS.peerLinksUnlink, { environmentId: id<never>(environmentId) }));
      engines.close(environmentId);
      if (!removed) throw new LocalChatError("not_found", "This computer is not linked.");
      return { endedThere: endedThere === true, unfinishedImport: engines.hasUnfinishedImport(environmentId) };
    },
    async chats(environmentId) {
      if (!environmentId) throw new LocalChatError("invalid", "The id is empty.");
      const { shell } = await engines.open(environmentId);
      return [...shell.threads()]
        .filter(({ archivedAt, lineage }) => archivedAt === null && lineage.relationshipToParent !== "subagent" && lineage.sideChat !== true && lineage.workflowStep !== true)
        .map((thread) => toSummary(thread, shell.folderPath(thread.projectId)))
        .map(({ id: threadId, title, folder, status, needsAnswer, updatedAt }) => ({ id: linkedChatId(environmentId, threadId), title, folder, status, needsAnswer, updatedAt }))
        .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
    },
    async startOptions() {
      const { computers, missing } = await readComputers();
      const projects = new Map<string, { key: string; name: string; computers: string[]; folders: string[] }>();
      const models = new Map<string, { key: string; name: string; accountName: string; computers: string[] }>();
      for (const { engine, ...has } of computers) {
        for (const { key, name, folder } of has.projects) {
          const project = projects.get(key) ?? { key, name, computers: [], folders: [] };
          if (!project.computers.includes(engine.environmentId)) project.computers.push(engine.environmentId);
          if (engine.environmentId === HERE) project.folders.push(folder);
          projects.set(key, project);
        }
        for (const provider of has.providers) {
          for (const { slug, name } of provider.models) {
            const key = modelKey(provider.instanceId, slug);
            const model = models.get(key) ?? { key, name, accountName: provider.displayName ?? provider.instanceId, computers: [] };
            model.computers.push(engine.environmentId);
            models.set(key, model);
          }
        }
      }
      // What only this computer has needs no choice between computers.
      const linked = ({ computers }: LinkedChoice) => computers.some((environmentId) => environmentId !== HERE);
      return { projects: [...projects.values()].filter(linked).sort((a, b) => a.name.localeCompare(b.name)), models: [...models.values()].filter(linked), missing };
    },
    async start(input) {
      const { chatId, text, permissionMode } = input;
      requirePermissionMode(permissionMode);
      if (typeof chatId !== "string" || !chatId) throw new LocalChatError("invalid", "The id is empty.");
      if (typeof text !== "string" || (!text.trim() && !input.attachments?.length)) throw new LocalChatError("invalid", "The message is empty.");
      const started = starting.get(chatId) ?? startOne(input).finally(() => starting.delete(chatId));
      starting.set(chatId, started);
      return started;
    },
  };
}
