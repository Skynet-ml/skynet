import { app, ipcMain, type BrowserWindow, type IpcMainInvokeEvent, type WebContents } from "electron";

import { removeControlFile, startControlServer, writeControlFile } from "./agent-browser";
import { AgentComputer, appBundlePath, COMPUTER_CONTROL_FILE, type ComputerState } from "./agent-computer";
import type { PopOuts } from "./pop-out";
import { bundleIdOf, CuaDriver, findDriver, readTraits } from "./agent-computer-driver";

// The Electron side of computer use: the access cards and the "using" bar go
// to the web app over IPC, and the backend reaches the tools through a second
// control server. Only a Mac with cua-driver gets the control file, so the
// backend offers the tools only where they can work.

/**
 * Set up computer use. Call it once, after the app is ready.
 *
 * Args:
 *   options.appWindow: The app window, or null while it is closed.
 *   options.popOuts: The windows that show one chat each.
 *   options.isAppSender: True when an IPC call comes from the local web app page.
 *   options.localStateDir: Where the control file goes; the backend reads it there.
 *   options.log: The desktop log.
 *
 * Returns:
 *   A stop function for quit, or null when this Mac has no cua-driver.
 */
export async function setupAgentComputer(options: {
  appWindow: () => BrowserWindow | null;
  popOuts?: Pick<PopOuts, "chatOf" | "windows">;
  isAppSender: (event: IpcMainInvokeEvent) => boolean;
  localStateDir: string;
  log: (line: string) => void;
}): Promise<(() => Promise<void>) | null> {
  // Remove a file that a crashed run left, so the backend does not offer dead tools.
  removeControlFile(options.localStateDir, COMPUTER_CONTROL_FILE);
  if (process.platform !== "darwin") return null;
  const binary = findDriver();
  if (!binary) {
    options.log("computer use: cua-driver is not installed");
    return null;
  }
  const ownPath = appBundlePath(process.execPath);
  // Release and staging builds have different ids, so read this build's own.
  const hostBundleId = app.isPackaged && ownPath ? await bundleIdOf(ownPath) : undefined;
  const driver = new CuaDriver(binary, { hostBundleId, log: options.log });
  const computer = new AgentComputer(driver, {
    // The dev build is Electron.app renamed to com.skynet.desktop.dev.<copy> (scripts/bundle-resources.mjs); the
    // path and pid catch any other build, so the agent can never answer its own approval cards.
    ownBundleIds: ["com.skynetml.desktop", "com.skynetml.desktop.staging", "com.skynet.desktop.dev"],
    ownPath,
    ownPid: process.pid,
    traits: readTraits,
    icon: async (appPath) => {
      const image = await app.getFileIcon(appPath, { size: "normal" });
      return image.isEmpty() ? undefined : image.toDataURL();
    },
  });

  const liveWindow = () => {
    const win = options.appWindow();
    return win && !win.isDestroyed() ? win : null;
  };
  computer.onChange(() => {
    for (const win of [liveWindow(), ...(options.popOuts?.windows() ?? [])])
      if (win && !win.webContents.isDestroyed()) win.webContents.send("computer:changed", computer.state() satisfies ComputerState);
  });

  // The page reports the end of turns and chats, so when the page goes away nobody would: end all access then.
  const watched = new WeakSet<WebContents>();
  const watch = (page: WebContents) => {
    if (watched.has(page)) return;
    watched.add(page);
    // A chat window reports only its own chat, so the other chats keep their access when it closes.
    const chat = options.popOuts?.chatOf(page) ?? null;
    const end = () =>
      void (chat === null ? computer.stop("The Skynet page closed or reloaded, so its access ended.") : computer.chatEnded(chat));
    page.on("render-process-gone", end);
    page.on("destroyed", end);
    // Only a new page that really loaded: the app cancels the navigation of a link that opens outside it.
    page.on("did-navigate", end);
    // A reload that fails shows an error page. Code -3 is a load that something cancelled, so the page stays.
    page.on("did-fail-load", (_event, code, _text, _url, isMainFrame) => {
      if (isMainFrame && code !== -3) end();
    });
  };

  ipcMain.handle("computer:state", (event) => {
    if (!options.isAppSender(event)) return null;
    watch(event.sender);
    return computer.state();
  });
  ipcMain.handle("computer:respond", (event, raw: unknown) => {
    if (!options.isAppSender(event)) return false;
    const answer = (raw ?? {}) as { id?: unknown; allow?: unknown };
    if (typeof answer.id !== "string" || typeof answer.allow !== "boolean") return false;
    return computer.respond(answer.id, answer.allow);
  });
  ipcMain.handle("computer:stop", async (event) => {
    if (!options.isAppSender(event)) return false;
    await computer.stop();
    return true;
  });
  ipcMain.handle("computer:turn-ended", (event, chat: unknown) => {
    if (!options.isAppSender(event) || typeof chat !== "string") return false;
    computer.turnEnded(chat);
    return true;
  });
  ipcMain.handle("computer:chat-ended", async (event, chat: unknown) => {
    if (!options.isAppSender(event) || typeof chat !== "string") return false;
    await computer.chatEnded(chat);
    return true;
  });

  const server = await startControlServer(computer);
  writeControlFile(options.localStateDir, server, COMPUTER_CONTROL_FILE);
  options.log(`computer use control on ${server.url} (driver ${binary})`);

  return async () => {
    removeControlFile(options.localStateDir, COMPUTER_CONTROL_FILE);
    // Quit does not wait for this function, so the driver gets its signal before the first wait.
    const closed = driver.close();
    await computer.stop();
    await closed;
    await server.close();
  };
}
