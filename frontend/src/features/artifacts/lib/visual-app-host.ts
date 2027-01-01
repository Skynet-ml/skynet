/** The host side of MCP Apps (protocol 2026-01-26): the calls that an app's page may make, and their limits. */

const PROTOCOL = "2026-01-26";
const MAX_MESSAGE_BYTES = 256 * 1024;
const MAX_PENDING = 16;
const TEARDOWN_MS = 2000;
const TEARDOWN_ID = "skynet-teardown";

type Json = Record<string, unknown>;
export type DisplayMode = "inline" | "fullscreen";

export interface AppToolResult {
  content: unknown[];
  structuredContent?: Json;
  isError?: true;
  _meta?: Json;
}

/** The app gives the bytes, or an address that its MCP server resolves. */
export type AppDownload = { name: string; mimeType?: string } & (
  { bytes: Uint8Array<ArrayBuffer> } | { uri: string }
);

/** Its message goes to the app. Any other error does not say why it failed. */
export class AppRefusal extends Error {}

export interface AppHostOptions {
  version: string;
  csp?: unknown;
  /** The rights that the page has now, as the app names them. */
  rights?: readonly string[];
  post: (message: unknown) => void;
  context: () => Json;
  callTool: (name: string, args: Json) => Promise<unknown>;
  readResource: (uri: string) => Promise<unknown>;
  openLink: (url: string) => void;
  sendMessage: (text: string) => Promise<void>;
  /** Returns the mode that the app has after the request. */
  setDisplayMode: (mode: DisplayMode) => DisplayMode;
  updateModelContext: (context: {
    content?: unknown[];
    structuredContent?: Json;
  }) => Promise<void>;
  downloadFiles: (files: AppDownload[]) => Promise<void>;
  onSize: (size: { width?: number; height?: number }) => void;
  onTeardownRequest: () => void;
}

export interface AppHost {
  receive: (data: unknown) => void;
  contextChanged: () => void;
  /** Asks the app to end its work. Settles when it did, or after a short wait. */
  teardown: () => Promise<void>;
  dispose: () => void;
}

class RpcError extends Error {
  readonly code: number;
  constructor(code: number, message: string) {
    super(message);
    this.code = code;
  }
}

const isObject = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const invalid = (message: string) => new RpcError(-32602, message);

function isContent(block: unknown): boolean {
  if (!isObject(block)) return false;
  switch (block.type) {
    case "text":
      return typeof block.text === "string";
    case "image":
    case "audio":
      return typeof block.data === "string" && typeof block.mimeType === "string";
    case "resource_link":
      return typeof block.uri === "string" && typeof block.name === "string";
    case "resource":
      return (
        isObject(block.resource) &&
        typeof block.resource.uri === "string" &&
        (typeof block.resource.text === "string" || typeof block.resource.blob === "string")
      );
    default:
      return false;
  }
}

/** The app validates a result, and one bad field would lose all of it. So only valid parts pass. */
export function cleanResult(result: unknown): AppToolResult {
  const from = isObject(result) ? result : {};
  return {
    content: Array.isArray(from.content) ? from.content.filter(isContent) : [],
    ...(isObject(from.structuredContent) ? { structuredContent: from.structuredContent } : {}),
    ...(from.isError === true ? { isError: true as const } : {}),
    ...(isObject(from._meta) ? { _meta: from._meta } : {}),
  };
}

/** Gives the bytes of `text`, or of base64 `blob`. Null when neither decodes. */
export function resourceBytes(resource: Json): Uint8Array<ArrayBuffer> | null {
  if (typeof resource.text === "string") return new TextEncoder().encode(resource.text);
  if (typeof resource.blob !== "string") return null;
  try {
    return Uint8Array.from(atob(resource.blob), (char) => char.charCodeAt(0));
  } catch {
    return null;
  }
}

function fileName(name: unknown, uri: string): string {
  const path = uri.split(/[?#]/, 1)[0]!.split("/").filter(Boolean).at(-1);
  const raw = typeof name === "string" && name.trim() ? name.trim() : (path ?? "");
  // The marks that change the reading direction can hide the real file type.
  const clean = raw.replace(/[\\/:*?"<>|\p{Cc}\p{Bidi_Control}]/gu, "-").slice(0, 200);
  return clean || "download";
}

function downloadsOf(contents: unknown): AppDownload[] {
  if (!Array.isArray(contents) || contents.length === 0) throw invalid("contents must hold files.");
  return contents.map((block): AppDownload => {
    const file = isObject(block) && block.type === "resource" ? block.resource : block;
    if (!isObject(file) || typeof file.uri !== "string") throw invalid("Invalid file.");
    const head = {
      name: fileName(file.name, file.uri),
      ...(typeof file.mimeType === "string" ? { mimeType: file.mimeType } : {}),
    };
    if (file !== block) {
      const bytes = resourceBytes(file);
      if (!bytes) throw invalid("Invalid file.");
      return { ...head, bytes };
    }
    if (file.type !== "resource_link") throw invalid("Invalid file.");
    return { ...head, uri: file.uri };
  });
}

function messageText({ role, content }: Json): string {
  const blocks = Array.isArray(content) ? content : [content];
  if (role !== "user" || !blocks.every((block) => isObject(block) && typeof block.text === "string"))
    throw invalid("Only a user message with text is supported.");
  const text = blocks
    .map((block) => (block as { text: string }).text)
    .join("\n")
    .trim();
  if (!text) throw invalid("The message is empty.");
  return text;
}

export function createAppHost(
  options: AppHostOptions,
  call: { arguments: unknown; result: unknown },
): AppHost {
  let disposed = false;
  let initialized = false;
  let pending = 0;
  let appModes: unknown[] | null = null;
  let sent: Json | null = null;
  let endTeardown: (() => void) | null = null;

  const post = (message: Json) => {
    if (!disposed) options.post({ jsonrpc: "2.0", ...message });
  };

  const contextChanged = () => {
    if (!initialized || disposed) return;
    const now = options.context();
    const changed = Object.fromEntries(
      Object.entries(now).filter(
        ([key, value]) => JSON.stringify(value) !== JSON.stringify(sent?.[key]),
      ),
    );
    sent = now;
    if (Object.keys(changed).length)
      post({ method: "ui/notifications/host-context-changed", params: changed });
  };

  async function answer(method: string, params: Json): Promise<unknown> {
    switch (method) {
      case "ui/initialize": {
        const modes = isObject(params.appCapabilities)
          ? params.appCapabilities.availableDisplayModes
          : null;
        appModes = Array.isArray(modes) ? modes : null;
        sent = options.context();
        return {
          protocolVersion: PROTOCOL,
          hostInfo: { name: "skynet", version: options.version },
          hostCapabilities: {
            openLinks: {},
            serverTools: {},
            serverResources: {},
            logging: {},
            message: { text: {} },
            updateModelContext: { text: {}, structuredContent: {} },
            downloadFile: {},
            sandbox: {
              ...(options.csp ? { csp: options.csp } : {}),
              ...(options.rights?.length
                ? { permissions: Object.fromEntries(options.rights.map((right) => [right, {}])) }
                : {}),
            },
          },
          hostContext: sent,
        };
      }
      case "ping":
        return {};
      case "tools/call": {
        const args = params.arguments ?? {};
        if (typeof params.name !== "string" || !params.name || !isObject(args))
          throw invalid("Invalid tool call.");
        return cleanResult(await options.callTool(params.name, args));
      }
      case "resources/read":
        if (typeof params.uri !== "string" || !params.uri) throw invalid("Invalid resource.");
        return options.readResource(params.uri);
      case "ui/open-link":
        if (typeof params.url !== "string" || !/^https?:\/\//i.test(params.url))
          throw invalid("Only http and https links open.");
        options.openLink(params.url);
        return {};
      case "ui/message":
        await options.sendMessage(messageText(params));
        return {};
      case "ui/request-display-mode": {
        const { displayMode, availableDisplayModes } = options.context();
        const { mode } = params;
        const usable =
          (mode === "inline" || mode === "fullscreen") &&
          (availableDisplayModes as unknown[]).includes(mode) &&
          (!appModes || appModes.includes(mode));
        return {
          mode: usable && mode !== displayMode ? options.setDisplayMode(mode) : displayMode,
        };
      }
      case "ui/update-model-context": {
        const { content, structuredContent } = params;
        if (
          (content !== undefined && !Array.isArray(content)) ||
          (structuredContent !== undefined && !isObject(structuredContent))
        )
          throw invalid("Invalid context.");
        await options.updateModelContext({
          ...(content ? { content } : {}),
          ...(structuredContent ? { structuredContent } : {}),
        });
        return {};
      }
      case "ui/download-file": {
        const files = downloadsOf(params.contents);
        try {
          await options.downloadFiles(files);
          return {};
        } catch (error) {
          if (error instanceof AppRefusal) return { isError: true };
          throw error;
        }
      }
      default:
        throw new RpcError(-32601, `Unknown method: ${method}`);
    }
  }

  function request(id: string | number, method: string, params: Json) {
    if (pending >= MAX_PENDING) {
      post({ id, error: { code: -32000, message: "Too many requests in flight." } });
      return;
    }
    pending += 1;
    void answer(method, params)
      .then(
        (result) => post({ id, result }),
        (error: unknown) =>
          post({
            id,
            error: {
              code: error instanceof RpcError ? error.code : -32000,
              // An error of Skynet or the engine can name a file or an address, so the app does not get it.
              message:
                error instanceof RpcError || error instanceof AppRefusal
                  ? error.message
                  : "Request failed.",
            },
          }),
      )
      .finally(() => {
        pending -= 1;
      });
  }

  function notify(method: string, params: Json) {
    if (method === "ui/notifications/initialized") {
      if (initialized) return;
      initialized = true;
      post({
        method: "ui/notifications/tool-input",
        params: { arguments: isObject(call.arguments) ? call.arguments : {} },
      });
      post({ method: "ui/notifications/tool-result", params: { ...cleanResult(call.result) } });
      contextChanged();
    } else if (method === "ui/notifications/size-changed") {
      const size = (value: unknown) =>
        typeof value === "number" && Number.isFinite(value) ? value : undefined;
      const width = size(params.width);
      const height = size(params.height);
      options.onSize({
        ...(width !== undefined ? { width } : {}),
        ...(height !== undefined ? { height } : {}),
      });
    } else if (method === "ui/notifications/request-teardown") options.onTeardownRequest();
  }

  return {
    receive(data) {
      if (disposed || !isObject(data) || data.jsonrpc !== "2.0") return;
      const id =
        typeof data.id === "string" || (typeof data.id === "number" && Number.isFinite(data.id))
          ? data.id
          : null;
      const refuse = (code: number, message: string) => {
        if (id !== null && typeof data.method === "string") post({ id, error: { code, message } });
      };
      let text: string;
      try {
        text = JSON.stringify(data);
      } catch {
        return refuse(-32602, "Params must be JSON.");
      }
      if (new TextEncoder().encode(text).length > MAX_MESSAGE_BYTES)
        return refuse(-32600, "Message too large.");
      // The copy holds only JSON, so no getter or class instance goes on to the engine.
      const { method, params } = JSON.parse(text) as Json;
      if (typeof method !== "string") {
        if (id === TEARDOWN_ID) endTeardown?.();
        return;
      }
      const input = isObject(params) ? params : {};
      if (id === null) notify(method, input);
      else request(id, method, input);
    },
    contextChanged,
    teardown() {
      if (disposed || !initialized) return Promise.resolve();
      return new Promise((resolve) => {
        const timer = setTimeout(() => endTeardown?.(), TEARDOWN_MS);
        endTeardown = () => {
          endTeardown = null;
          clearTimeout(timer);
          resolve();
        };
        post({ id: TEARDOWN_ID, method: "ui/resource-teardown", params: {} });
      });
    },
    dispose() {
      disposed = true;
      endTeardown?.();
    },
  };
}
