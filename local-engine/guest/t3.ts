/**
 * The T3 imports of the guest page and of the pair page. `src/t3.ts` also imports code that runs only in Node,
 * so a page in a browser cannot use it.
 */
import { GuestStreamEvent } from "@t3tools/contracts/guestStream";
import { OrchestrationV2CommandOutputFrame, OrchestrationV2GetTurnItemResult, OrchestrationV2ThreadHistoryPage } from "@t3tools/contracts/orchestrationV2";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";

export {
  GUEST_ATTACHMENT_ROUTE, GUEST_COMMAND_OUTPUT_ROUTE, GUEST_HISTORY_ROUTE, GUEST_ITEM_ROUTE, GUEST_MEDIA_ROUTE, GUEST_MESSAGE_MAX_ATTACHMENTS, GUEST_MESSAGE_MAX_ATTACHMENT_BYTES,
  GUEST_MESSAGE_MAX_LENGTH, GUEST_NAME_MAX_LENGTH, GUEST_RENDER_ROUTE, GUEST_ROUTE_PREFIX, GUEST_SHARE_PARAM,
} from "@t3tools/contracts/guestShare";
export type { ThreadGuestMessage } from "@t3tools/contracts/guestShare";
export type { GuestShareView, GuestStreamEvent } from "@t3tools/contracts/guestStream";
export type { OrchestrationV2ProjectedTurnItem, OrchestrationV2ThreadHistoryPage, OrchestrationV2TurnItem } from "@t3tools/contracts/orchestrationV2";
export { EMPTY_EARLIER_HISTORY_CONTINUATION_BUDGET, nextEarlierHistoryContinuationBudget } from "@t3tools/client-runtime/state/thread-history-merge";
export { applyThreadHistoryPage, applyThreadStreamItem, initialThreadStreamState, type ThreadStreamState } from "@t3tools/client-runtime/state/thread-stream";
export {
  HTML_RENDER_COLUMN_WIDTH, HTML_RENDER_CONTAIN_SCROLL_FRAGMENT, htmlRenderFitHeight, htmlRenderHeightFollower, htmlRenderResult,
  htmlRenderThemeFragment, readHtmlRenderContentHeight, readHtmlRenderLinkRequest, type HtmlRenderReference, type HtmlRenderTheme,
} from "@t3tools/shared/htmlRender";
export { imageMimeType } from "@t3tools/shared/image";
export { markdownDestinationHostPath } from "@t3tools/shared/markdownLinks";
export { buildPairingAppLink, getPairingTokenFromUrl, setPairingTokenOnUrl } from "@t3tools/shared/remote";
export { htmlRenderFromToolItem, sentMessageFromToolItem } from "@t3tools/shared/toolOutput";

const decodeEvent = Schema.decodeUnknownOption(Schema.fromJsonString(Schema.toCodecJson(GuestStreamEvent)));
const decodePage = Schema.decodeUnknownOption(Schema.toCodecJson(OrchestrationV2ThreadHistoryPage));
const decodeItem = Schema.decodeUnknownOption(Schema.toCodecJson(OrchestrationV2GetTurnItemResult));
const decodeOutput = Schema.decodeUnknownOption(Schema.fromJsonString(OrchestrationV2CommandOutputFrame));

/** Null for a frame that T3 never sends, so one bad frame does not stop the page. */
export const parseStreamEvent = (data: string): GuestStreamEvent | null => Option.getOrNull(decodeEvent(data));
export const parseHistoryPage = (json: unknown): OrchestrationV2ThreadHistoryPage | null => Option.getOrNull(decodePage(json));
export const parseItem = (json: unknown) => Option.getOrNull(decodeItem(json))?.item ?? null;
export const parseOutputFrame = (data: string) => Option.getOrNull(decodeOutput(data));
