/**
 * Show how many chats wait for the user on the Dock icon. A look at the app
 * clears it. It does nothing in a browser and in an older desktop app.
 */
export function showWaitingChats(count: number): void {
  void window.skynetDesktop?.setBadgeCount?.(count).catch(() => {});
}
