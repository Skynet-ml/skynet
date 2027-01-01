/**
 * A chat that moved to another computer, read over the link between the two. T3 reads it there and passes it on,
 * so no second connection is opened. An answer needs a link with full access and goes over a session of its own.
 */
import { createApprovals } from "./approvals.ts";
import { storeAttachments } from "./attachments.ts";
import { readServers } from "./browser.ts";
import type { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import { FrameBuilder } from "./frames.ts";
import { fromModelSelection, origin } from "./ids.ts";
import { linkedEngines, linkedProblem, readLinkedChatId, readProblem, type LinkedEngine } from "./linked-engine.ts";
import { createModels } from "./models.ts";
import { requirePort } from "./port-forward.ts";
import { createProviders } from "./providers.ts";
import { readDetails, toMessages, type LoadedState } from "./snapshot.ts";
import { ORCHESTRATION, WS_METHODS, applyThreadHistoryPage, applyThreadStreamItem, id, initialThreadStreamState, type ThreadStreamState } from "./t3.ts";
import { createForceStop, createTurns } from "./turns.ts";
import { LocalChatError, type LinkedFile, type MovedChatApi, type MovedChatState } from "./types.ts";

/** The answer streams word by word. The reader gets the whole chat each time, so it gets it less often. */
const PAUSE_MS = 250;

function explained(error: LocalChatError): LocalChatError {
  if (error.t3Tag !== "PeerLinkThreadReadError") return error;
  const { reason } = error.cause as { readonly reason: Parameters<typeof readProblem>[0] };
  return new LocalChatError("refused", error.message, { cause: error.cause, t3Tag: error.t3Tag, reason: readProblem(reason) });
}

/** A file whose next piece does not come ends after this time. */
const LONGEST_WAIT_MS = 60_000;

interface Upload {
  readonly file: LinkedFile;
  readonly writer: WritableStreamDefaultWriter<Uint8Array>;
  /** Ends when T3 has the whole file, and fails as soon as T3 refuses it. */
  readonly stored: Promise<void>;
  readonly end: AbortController;
  offset: number;
  timer?: ReturnType<typeof setTimeout>;
}

async function openUpload(connection: T3Connection, about: Omit<LinkedFile, "id">): Promise<Upload> {
  const { attachmentId, relativeUrl } = await connection.call(WS_METHODS.attachmentsCreateUploadUrl, about);
  const { readable, writable } = new TransformStream<Uint8Array<ArrayBuffer>, Uint8Array<ArrayBuffer>>();
  const end = new AbortController();
  // The URL carries its own signature, so the sign-in stays out of this request.
  const stored = fetch(new URL(relativeUrl, connection.http.baseUrl), {
    method: "POST",
    headers: { "content-type": "application/octet-stream" },
    body: readable,
    duplex: "half",
    signal: end.signal,
  } as RequestInit).then(
    async (response) => {
      if (!response.ok) throw new LocalChatError("refused", `Could not upload ${about.name}: ${(await response.text()) || response.status}`);
    },
    (cause: unknown) => {
      throw new LocalChatError("disconnected", `Could not upload ${about.name}: ${String(cause)}`);
    },
  );
  stored.catch(() => {}); // The next piece tells it.
  return { file: { ...about, id: attachmentId }, writer: writable.getWriter() as WritableStreamDefaultWriter<Uint8Array>, stored, end, offset: 0 };
}

export function createMovedChat({ connection, shell }: Context): MovedChatApi {
  const placeOf = (chatId: string) => {
    const linked = readLinkedChatId(chatId);
    if (linked) return { environmentId: id<never>(linked.environmentId), threadId: id<never>(linked.threadId), label: null };
    const { handoff } = shell.thread(chatId);
    if (handoff?.state !== "departed") throw new LocalChatError("not_found", "This chat did not move.");
    return { environmentId: handoff.environmentId, threadId: handoff.threadId, label: handoff.label };
  };
  /** The engine that has the chat, and the id of the chat there. */
  const reach = async (chatId: string): Promise<readonly [LinkedEngine, string]> => {
    await shell.ready();
    const { environmentId, threadId } = placeOf(chatId);
    const engine = await linkedEngines(connection).open(environmentId);
    if (![...engine.shell.threads()].some((thread) => thread.id === threadId)) throw linkedProblem("gone");
    return [engine, threadId];
  };
  const open = new Map<string, Set<() => Promise<void>>>();
  const uploads = new Map<string, Upload>();
  const drop = (key: string) => {
    const upload = uploads.get(key);
    uploads.delete(key);
    clearTimeout(upload?.timer);
    upload?.end.abort();
  };
  return {
    watch(chatId, onChange, onError) {
      let state: ThreadStreamState = initialThreadStreamState;
      let ended = false;
      let timer: ReturnType<typeof setTimeout> | undefined;
      let stopStream = () => {};
      let last = "";

      const fail = (error: unknown) => {
        if (ended) return;
        stop();
        onError(explained(error instanceof LocalChatError ? error : new LocalChatError("refused", "The chat could not be read.", { cause: error })));
      };

      const begin = () => {
        const { label, ...place } = placeOf(chatId);
        let computer: string = label ?? "";
        let canAnswer = false;
        // The body of an entry comes over the link too.
        const linked = {
          call: (_tag: typeof ORCHESTRATION.getTurnItem, { itemId }: { itemId: string }) => connection.call(WS_METHODS.peerLinksThreadItem, { ...place, itemId: id<never>(itemId) }),
        } as unknown as T3Connection;

        // A read of the bodies takes time, so an older one can end after a newer one.
        let started = 0;
        let shown = 0;
        const show = async () => {
          timer = undefined;
          if (!state.projection) return;
          const turn = ++started;
          const { projection, historyCursor } = state as LoadedState;
          const frames = new FrameBuilder();
          const messages = toMessages(projection, frames, await readDetails(linked, projection, frames));
          const next = {
            title: projection.thread.title,
            computer,
            messages,
            hasEarlier: historyCursor !== null,
            working: projection.runs.some(({ status }) => status === "running" || status === "waiting" || status === "starting"),
            canAnswer,
            model: fromModelSelection(projection.thread.modelSelection),
            permissionMode: projection.thread.runtimeMode,
            interactionMode: projection.thread.interactionMode,
          };
          const text = JSON.stringify(next);
          if (ended || turn < shown) return;
          shown = turn;
          if (text === last) return;
          last = text;
          onChange(next);
        };
        const showSoon = () => {
          if (!ended) timer ??= setTimeout(() => void show().catch(fail), last ? PAUSE_MS : 0);
        };

        // It asks each linked computer if it answers, so the chat does not wait for it.
        connection.call(WS_METHODS.peerLinksList, {}).then(
          ({ links }) => {
            const link = links.find(({ environmentId }) => environmentId === place.environmentId);
            if (!link) return;
            computer = label ?? link.label;
            canAnswer = link.access === "full-access";
            showSoon();
          },
          () => {}, // The chat then stays only to read.
        );

        let page: Promise<void> | undefined;
        const loadEarlier = () =>
          (page ??= (async () => {
            const cursor = state.historyCursor;
            if (!state.projection || cursor === null) return;
            const older = await connection.call(WS_METHODS.peerLinksThreadHistoryPage, { ...place, cursor });
            state = applyThreadHistoryPage(state, cursor, older);
            showSoon();
          })().finally(() => (page = undefined)));
        const loaders = open.get(chatId) ?? new Set();
        open.set(chatId, loaders.add(loadEarlier));

        const end = connection.subscribe(
          WS_METHODS.peerLinksSubscribeThread,
          () => ({ ...place, acceptTextDeltas: true }),
          (item) => {
            state = applyThreadStreamItem(state, item);
            showSoon();
          },
          fail,
        );
        stopStream = () => {
          end();
          loaders.delete(loadEarlier);
          if (loaders.size === 0) open.delete(chatId);
        };
      };

      const stop = () => {
        ended = true;
        clearTimeout(timer);
        stopStream();
      };
      void shell.ready().then(() => {
        if (!ended) begin();
      }).catch(fail);
      return stop;
    },

    async send(chatId, { messageId, text, attachments = [], uploads: files = [] }) {
      const count = attachments.length + files.length;
      if (typeof text !== "string" || (!text.trim() && count === 0) || typeof messageId !== "string" || !messageId) throw new LocalChatError("invalid", "The message is empty.");
      const [engine, threadId] = await reach(chatId);
      await engine.pending?.check(threadId);
      const stored = await storeAttachments(engine.connection, threadId, messageId, attachments);
      // Read after the uploads: the running turn can end while they run.
      const { activeRunId } = engine.shell.thread(threadId);
      await engine.connection.command({
        type: "message.dispatch",
        ...origin,
        // The same message id gives the same command id, so a repeated send is stored once.
        commandId: id(`skynet:send:${threadId}:${messageId}`),
        threadId: id(threadId),
        messageId: id(messageId),
        text,
        attachments: [...stored, ...files.map((file) => ({ ...file, id: id<never>(file.id) }))],
        dispatchMode: { type: activeRunId === null ? "start_immediately" : "queue_after_active" },
      });
    },
    async addFile(chatId, { uploadId, name, mimeType, sizeBytes, offset, data }) {
      const key = JSON.stringify([chatId, uploadId]);
      await shell.ready();
      // A chat of this computer stores its files here, for the answer to a question.
      const isHere = !readLinkedChatId(chatId) && shell.thread(chatId).handoff?.state !== "departed";
      const target = isHere ? connection : (await reach(chatId))[0].connection;
      if (offset === 0 && !uploads.has(key)) uploads.set(key, await openUpload(target, { type: "file", name, mimeType, sizeBytes }));
      const upload = uploads.get(key);
      if (!upload || upload.offset !== offset || data.byteLength === 0 || offset + data.byteLength > upload.file.sizeBytes) {
        drop(key);
        throw new LocalChatError("invalid", "This piece does not fit the file.");
      }
      clearTimeout(upload.timer);
      upload.offset += data.byteLength;
      try {
        // T3 can refuse the file before it has all of it.
        await Promise.race([upload.writer.write(data), upload.stored]);
        if (upload.offset < upload.file.sizeBytes) {
          upload.timer = setTimeout(() => drop(key), LONGEST_WAIT_MS);
          upload.timer.unref();
          return null;
        }
        await Promise.race([upload.writer.close(), upload.stored]);
        await upload.stored;
        uploads.delete(key);
        return upload.file;
      } catch (error) {
        drop(key);
        throw error instanceof LocalChatError ? error : new LocalChatError("disconnected", `Could not upload ${upload.file.name}: ${String(error)}`);
      }
    },
    async stop(chatId) {
      const [engine, threadId] = await reach(chatId);
      await createTurns(engine).stop(threadId);
    },
    async forceStop(chatId) {
      const [engine, threadId] = await reach(chatId);
      return createForceStop(engine).forceStop(threadId);
    },
    async choices(chatId) {
      const [engine] = await reach(chatId);
      const [clis, accounts] = await Promise.all([createModels(engine).listClis(), createProviders(engine).list()]);
      return { clis, accounts };
    },
    async setModel(chatId, model) {
      const [engine, threadId] = await reach(chatId);
      await createTurns(engine).setModel(threadId, model);
    },
    async setPermissionMode(chatId, mode) {
      const [engine, threadId] = await reach(chatId);
      await engine.pending?.check(threadId);
      await createTurns(engine).setPermissionMode(threadId, mode);
    },
    async setInteractionMode(chatId, mode) {
      const [engine, threadId] = await reach(chatId);
      await createTurns(engine).setInteractionMode(threadId, mode);
    },
    async servers(chatId) {
      const [engine, threadId] = await reach(chatId);
      const forwards = linkedEngines(connection).forwards(engine.environmentId);
      const servers = await readServers(engine.connection);
      return servers.filter((server) => server.chatId === threadId).map(({ port, name }) => ({ port, name, localPort: forwards.localPort(port) }));
    },
    async openPort(chatId, port) {
      requirePort(port);
      const [engine] = await reach(chatId);
      return { localPort: await linkedEngines(connection).forwards(engine.environmentId).open(port) };
    },
    async closePort(chatId, port) {
      // It also closes when the other computer is off.
      await shell.ready();
      linkedEngines(connection).forwards(placeOf(chatId).environmentId).close(port);
    },
    async answerApproval(chatId, answer) {
      const [engine, threadId] = await reach(chatId);
      await createApprovals(engine).answerApproval(threadId, answer);
    },
    async answerQuestion(chatId, answer) {
      const [engine, threadId] = await reach(chatId);
      await createApprovals(engine).answerQuestion(threadId, answer);
    },
    async dismissQuestion(chatId, requestId) {
      const [engine, threadId] = await reach(chatId);
      await createApprovals(engine).dismissQuestion(threadId, requestId);
    },

    async loadEarlier(chatId) {
      try {
        await Promise.all([...(open.get(chatId) ?? [])].map((load) => load()));
      } catch (error) {
        throw error instanceof LocalChatError ? explained(error) : error;
      }
    },
  };
}
