import { expect, it, vi } from "vitest";
import { type BadgeOptions, handleBadgeIpc } from "../src/main/badge";

it("shows the count only without the focus, and only for the app page", () => {
  const app = { setBadgeCount: vi.fn(), on: vi.fn() };
  const handle = vi.fn();
  const now = { focused: false, page: true, allowed: true };
  handleBadgeIpc({ app, ipcMain: { handle }, fromAppPage: () => now.page, focused: () => now.focused, allowed: () => now.allowed } as unknown as BadgeOptions);
  const set = (count: unknown) => handle.mock.calls[0]![1]({}, count);
  set(3);
  expect(app.setBadgeCount).toHaveBeenLastCalledWith(3);
  now.allowed = false;
  set(3);
  expect(app.setBadgeCount).toHaveBeenLastCalledWith(0);
  now.allowed = true;
  now.focused = true;
  set(4);
  expect(app.setBadgeCount).toHaveBeenLastCalledWith(0);
  app.setBadgeCount.mockClear();
  for (const bad of [-1, 1.5, "2", null]) set(bad);
  now.page = false;
  set(1);
  expect(app.setBadgeCount).not.toHaveBeenCalled();
  app.on.mock.calls.find(([name]) => name === "browser-window-focus")![1]();
  expect(app.setBadgeCount).toHaveBeenCalledExactlyOnceWith(0);
});
