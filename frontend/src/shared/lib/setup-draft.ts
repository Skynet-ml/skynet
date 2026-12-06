/**
 * Setup draft signals. The server keeps one setup draft per chat (SKY-1148);
 * no browser copy remains.
 */

/** The agent submitted the setup; the chat's draft must not come back. */
export const SETUP_SUBMITTED_EVENT = "skynet:setup-submitted";

/** The tab's copy of the setup chat changed. */
export const SETUP_CHAT_KEPT_EVENT = "skynet:setup-chat-kept";
