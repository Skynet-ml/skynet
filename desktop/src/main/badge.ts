import type { App, IpcMain, IpcMainInvokeEvent } from "electron";

export interface BadgeOptions {
  app: Pick<App, "setBadgeCount" | "on">;
  ipcMain: Pick<IpcMain, "handle">;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  /** Whether the user looks at the app window now. */
  focused: () => boolean;
  /** Whether the user wants the badge. */
  allowed: () => boolean;
}

/** Show the number of chats that wait for the user on the Dock icon. As T3 Code, a look at the app clears it. */
export function handleBadgeIpc({ app, ipcMain, fromAppPage, focused, allowed }: BadgeOptions): void {
  ipcMain.handle("badge:set", (event, count: unknown) => {
    if (!fromAppPage(event) || !Number.isSafeInteger(count) || (count as number) < 0) return;
    app.setBadgeCount(focused() || !allowed() ? 0 : (count as number));
  });
  app.on("browser-window-focus", () => app.setBadgeCount(0));
  app.on("before-quit", () => app.setBadgeCount(0));
}
