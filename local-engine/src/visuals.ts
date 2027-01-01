/** The pages (`html_render`) and the MCP apps that tools draw in a chat. T3's signed addresses stay in this process. */
import { randomUUID } from "node:crypto";
import type { Context } from "./context.ts";
import {
  ORCHESTRATION,
  WS_METHODS,
  htmlRenderFromToolItem,
  id,
  injectMcpAppCookieBootstrap,
  injectMcpAppCsp,
  injectMcpAppDocumentBootstrap,
  injectMcpAppThemeBootstrap,
  mcpAppFromToolItem,
} from "./t3.ts";
import { LocalChatError, type VisualsApi } from "./types.ts";

/** T3 keeps an app of at most 5 MB. A page can also hold its images. */
const MAX_BYTES = 25 * 1024 * 1024;
const tooLarge = () => new LocalChatError("refused", "The page is larger than 25 MB.", { reason: "too_large" });

type AppCsp = NonNullable<NonNullable<ReturnType<typeof mcpAppFromToolItem>>["csp"]>;

/** An app reaches the servers of this computer (Skynet, T3 and the user's own projects) only when the user allows it. */
function isThisComputer(domain: string): boolean {
  const url = domain.replace("*.", "").replace(/^ws/i, "http");
  // `URL` also reads the other ways to write 127.0.0.1.
  const host = URL.canParse(url) ? new URL(url).hostname : "localhost";
  return host === "localhost" || host.endsWith(".localhost") || host === "0.0.0.0" || host.startsWith("127.");
}

function publicCsp(csp: AppCsp | undefined): AppCsp | undefined {
  if (!csp) return undefined;
  return Object.fromEntries(Object.entries(csp).map(([list, domains]) => [list, (domains as readonly string[]).filter((domain) => !isThisComputer(domain))]));
}

function localAddresses(csp: AppCsp | undefined): readonly string[] {
  return [...new Set(Object.values(csp ?? {}).flatMap((domains) => domains as readonly string[]))].filter(isThisComputer);
}

const DEVICE_RIGHTS = ["camera", "microphone", "geolocation"] as const;

export function createVisuals({ connection, shell }: Context): VisualsApi {
  async function readPage(attachmentId: string, name: string): Promise<string> {
    const { relativeUrl } = await connection.call(WS_METHODS.assetsCreateUrl, {
      resource: { _tag: "attachment", attachmentId, fileName: `${name}.html`, mimeType: "text/html", disposition: "inline" },
    });
    const response = await fetch(new URL(relativeUrl, connection.http.baseUrl)).catch((cause: unknown) => {
      throw new LocalChatError("disconnected", "The T3 server did not send the page.", { cause });
    });
    if (!response.ok || Number(response.headers.get("content-length") ?? 0) > MAX_BYTES) {
      await response.body?.cancel();
      throw response.ok
        ? tooLarge()
        : new LocalChatError("not_found", `The T3 server has no such page (${response.status}).`);
    }
    // For a compressed page the header says the smaller size.
    const parts: Uint8Array[] = [];
    let size = 0;
    for await (const part of response.body ?? []) {
      size += part.byteLength;
      if (size > MAX_BYTES) throw tooLarge();
      parts.push(part);
    }
    return new TextDecoder().decode(Buffer.concat(parts));
  }

  /** `call` with the reason of an app request that failed. */
  async function ask<T>(chatId: string, call: () => Promise<T>): Promise<T> {
    await shell.ready();
    shell.thread(chatId);
    try {
      return await call();
    } catch (error) {
      if (!(error instanceof LocalChatError) || error.t3Tag !== "McpAppRequestError") throw error;
      const reason = (error.cause as { reason?: unknown } | undefined)?.reason;
      throw new LocalChatError("refused", error.message, { cause: error.cause, t3Tag: error.t3Tag, ...(typeof reason === "string" ? { reason } : {}) });
    }
  }

  const target = (chatId: string, itemId: string) => ({ threadId: id<never>(chatId), itemId: id<never>(itemId) });

  return {
    async open(chatId, itemId, allowLocal = false) {
      await shell.ready();
      shell.thread(chatId);
      const { item } = await connection.call(ORCHESTRATION.getTurnItem, target(chatId, itemId));
      const call = item?.type === "dynamic_tool" ? item : undefined;
      const page = call && htmlRenderFromToolItem(call);
      if (page) {
        return { kind: "html", title: page.title, height: page.height, heights: page.heights ?? [], html: await readPage(page.attachmentId, "visual") };
      }
      const app = call && mcpAppFromToolItem(call);
      if (!app) throw new LocalChatError("not_found", "This call has no visual.");
      const csp = allowLocal ? app.csp : publicCsp(app.csp);
      const local = localAddresses(app.csp);
      const deviceRights = DEVICE_RIGHTS.filter((right) => app.permissions?.[right]);
      const proof = randomUUID();
      // A page obeys each of its policies, so the second one only takes rights away.
      const stored = injectMcpAppCsp(await readPage(app.attachmentId, "app"), csp);
      return {
        kind: "app",
        server: app.server,
        tool: app.tool,
        html: injectMcpAppDocumentBootstrap(injectMcpAppCookieBootstrap(injectMcpAppThemeBootstrap(stored)), proof),
        proof,
        ...(csp ? { csp } : {}),
        ...(app.permissions?.clipboardWrite ? { clipboardWrite: true } : {}),
        ...(deviceRights.length ? { deviceRights } : {}),
        ...(local.length ? { localAddresses: local } : {}),
        ...(app.prefersBorder === undefined ? {} : { prefersBorder: app.prefersBorder }),
        arguments: call.input,
        result: (call.output as { readonly result?: unknown }).result,
      };
    },

    watchTheme: (chatId, { appearance, colors }, onSet, onError) =>
      connection.subscribe(WS_METHODS.subscribeHtmlPreviewTheme, () => ({ threadId: id<never>(chatId), theme: { appearance, colors } }), onSet, onError),

    toolInfo: (chatId, itemId, name) => ask(chatId, () => connection.call(WS_METHODS.mcpAppsToolInfo, { ...target(chatId, itemId), name })),

    callTool: (chatId, itemId, name, args) => ask(chatId, () => connection.call(WS_METHODS.mcpAppsCallTool, { ...target(chatId, itemId), name, arguments: args })),

    readResource: (chatId, itemId, uri) => ask(chatId, () => connection.call(WS_METHODS.mcpAppsReadResource, { ...target(chatId, itemId), uri })),

    updateModelContext: (chatId, itemId, { content, structuredContent }) =>
      ask(chatId, async () => {
        await connection.call(WS_METHODS.mcpAppsUpdateModelContext, {
          ...target(chatId, itemId),
          conversationThreadId: id<never>(chatId),
          ...(content ? { content } : {}),
          ...(structuredContent ? { structuredContent } : {}),
        });
      }),
  };
}
