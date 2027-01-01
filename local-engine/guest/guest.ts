/** The page of a guest link: a guest gives a name, follows one chat live and proposes messages. T3's server answers each request. */
import { el, notice } from "./dom.ts";
import { bubble, drop, fileList, row, type RowContext } from "./rows.ts";
import { applyEvent, applyHistory, filesProblem, initialGuestState, messagesOutsideChat, readEntry, type GuestState } from "./state.ts";
import {
  EMPTY_EARLIER_HISTORY_CONTINUATION_BUDGET, GUEST_HISTORY_ROUTE, GUEST_MESSAGE_MAX_LENGTH, GUEST_NAME_MAX_LENGTH, GUEST_ROUTE_PREFIX,
  GUEST_SHARE_PARAM, nextEarlierHistoryContinuationBudget, parseHistoryPage, parseStreamEvent, type OrchestrationV2TurnItem,
} from "./t3.ts";
import { pageTexts } from "./texts.ts";

const texts = pageTexts(document, navigator.languages);
const url = new URL(location.href);
const { credential, shareId } = readEntry(url);
const share = `${GUEST_SHARE_PARAM}=${encodeURIComponent(shareId ?? "")}`;
// The secret leaves the address, so it is not in the history. The name of the link stays, so a reload finds the session.
history.replaceState(history.state, "", shareId ? `${location.pathname}?${share}` : location.pathname);
addEventListener("hashchange", () => location.reload());
document.title = texts("guest_page.title");

const show = (...nodes: ReadonlyArray<Node>) => document.body.replaceChildren(...nodes);
const retry = () => el("button", { type: "button", onclick: () => location.reload() }, texts("guest_page.retry"));
const REASONS = new Set(["invalid", "inactive", "unavailable", "empty", "too_many_files", "too_large", "unsupported_file", "stale_page"]);

/** The reason of T3 in the language of the page. A reason that the page does not know keeps T3's own words. */
async function problem(response: Response): Promise<string> {
  const { reason, message } = ((await response.json().catch(() => null)) ?? {}) as { reason?: string; message?: string };
  return reason && REASONS.has(reason) ? texts(`guest_page.error.${reason}`) : (message ?? texts("guest_page.error.failed"));
}

/** Null when it worked, or what the guest must know. */
async function post(path: string, body: FormData | object): Promise<string | null> {
  try {
    const response = await fetch(`${GUEST_ROUTE_PREFIX}/${path}`, body instanceof FormData
      ? { method: "POST", body }
      : { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    return response.ok ? null : await problem(response);
  } catch {
    return texts("guest_page.error.offline");
  }
}

/** The time before the page asks again after a break of the tunnel. */
const RETRY_MS = 3_000;

/** True when the guest is in, false when T3 refuses, and null when the computer of the owner did not answer. */
async function joined(): Promise<boolean | null> {
  const status = await fetch(`${GUEST_ROUTE_PREFIX}/session?${share}`).then((response) => response.status, () => null);
  return status === null || status >= 500 || status === 429 ? null : status < 400;
}

const later = async (connect: () => void): Promise<void> => {
  if ((await joined()) !== false) setTimeout(connect, RETRY_MS);
};

function askName(secret: string): void {
  const name = el("input", { id: "name", maxLength: GUEST_NAME_MAX_LENGTH, autocomplete: "name", required: true });
  const button = el("button", { type: "submit" }, texts("guest_page.join"));
  const error = el("p", { role: "alert", className: "error" });
  const form = el("form", {}, el("label", { htmlFor: "name" }, texts("guest_page.name")), name, button, error);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!name.value.trim() || button.disabled) return;
    button.disabled = true;
    error.textContent = "";
    const failed = await post("redeem", { credential: secret, name: name.value.trim() });
    button.disabled = false;
    if (failed) error.textContent = failed;
    else follow();
  });
  show(notice(texts("guest_page.join_title"), texts("guest_page.join_body"), form));
  name.focus();
}

function follow(): void {
  let state: GuestState = initialGuestState;
  /** Counts the snapshots: an older page that arrives after a new one belongs to a chat that is gone. */
  let snapshots = 0;
  let loading = false;
  const rows = new Map<string, { item: OrchestrationV2TurnItem; node: HTMLElement | null }>();

  const title = el("h1", { dir: "auto" });
  const about = el("p");
  const earlier = el("button", { type: "button", className: "quiet", onclick: () => void loadEarlier() }, texts("guest_page.earlier"));
  const earlierError = el("p", { role: "alert", className: "error" });
  const list = el("div", { className: "rows" });
  const waiting = el("div", { className: "rows" });
  const working = el("p", { className: "step", role: "status" }, texts("guest_page.working"));
  const page = [
    el("header", {}, title, about),
    el("main", {}, earlier, earlierError, list, waiting, working),
    composer(),
  ];
  show(notice(texts("guest_page.connecting")));

  let source: EventSource;
  let stopped = false;
  const clock = setInterval(() => drawHeader(), 30_000);
  const stop = (...message: Parameters<typeof notice>) => {
    stopped = true;
    source.close();
    clearInterval(clock);
    for (const { node } of rows.values()) drop(node);
    show(notice(...message));
  };
  const receive = (message: MessageEvent) => {
    const event = parseStreamEvent(message.data as string);
    if (!event) return;
    if (event.type === "thread" && event.item.kind === "snapshot") {
      snapshots += 1;
      loading = false;
      earlierError.textContent = "";
    }
    state = applyEvent(state, event);
    draw();
  };
  const connect = () => {
    if (stopped) return;
    source = new EventSource(`${GUEST_ROUTE_PREFIX}/stream?${share}`);
    source.addEventListener("message", receive);
    source.addEventListener("error", () => void lost());
  };
  const lost = async () => {
    // The browser connects again alone after a lost connection. It stops after an answer that is no stream: a refusal
    // of T3, or an error page of the tunnel. Only a refusal is the end, so the text that the guest typed stays.
    if (source.readyState !== EventSource.CLOSED) return;
    const refused = (await joined()) === false;
    if (stopped) return;
    if (!refused) setTimeout(connect, RETRY_MS);
    else if (state.view) stop(texts("guest_page.ended"), texts("guest_page.ended_body"), retry());
    else stop(texts("guest_page.invalid"), texts("guest_page.invalid_body"), retry());
  };
  connect();

  function drawHeader(): void {
    if (!state.view) return;
    const minutes = Math.floor((Date.parse(state.view.expiresAt) - Date.now()) / 60_000);
    const left = minutes >= 60 ? texts("guest_page.hours_left", { hours: Math.floor(minutes / 60) }) : texts("guest_page.minutes_left", { minutes: Math.max(1, minutes) });
    title.textContent = document.title = state.view.title;
    about.replaceChildren(el("bdi", {}, state.view.model.shortName ?? state.view.model.name), " · ", texts("guest_page.you_are", { name: state.view.guestName }), " · ", left);
  }

  function draw(): void {
    // An answer that was on its way must not bring the chat back.
    if (stopped) return;
    if (state.ended) return stop(texts("guest_page.ended"), texts("guest_page.ended_body"));
    if (!state.view || !state.projection || !shareId) return;
    const atEnd = innerHeight + scrollY >= document.documentElement.scrollHeight - 80;
    const first = !list.isConnected;
    if (first) show(...page);
    drawHeader();
    const context: RowContext = { shareId, texts, later };
    const items = state.projection.visibleTurnItems.map(({ item }) => item);
    const kept = new Set<string>(items.map((item) => item.id));
    for (const [id, { node }] of rows) {
      if (kept.has(id)) continue;
      drop(node);
      rows.delete(id);
    }
    const nodes = items.map((item) => {
      const old = rows.get(item.id);
      if (old?.item === item) return old.node;
      const node = row(item, context);
      if (node instanceof HTMLDetailsElement && old?.node instanceof HTMLDetailsElement) node.open = old.node.open;
      drop(old?.node);
      rows.set(item.id, { item, node });
      return node;
    }).filter((node) => node !== null);
    // Only the rows that changed move, so a visual does not load again and a selection stays.
    nodes.forEach((node, index) => { if (list.children[index] !== node) list.insertBefore(node, list.children[index] ?? null); });
    while (list.children.length > nodes.length) list.lastChild!.remove();
    waiting.replaceChildren(...messagesOutsideChat(state).map((message) =>
      bubble(state.view!.guestName, message.text, true, fileList(message.attachments ?? [], shareId), el("small", { role: "status" }, texts(`guest_page.status.${message.status}`)))));
    working.hidden = !state.projection.runs.some((run) => run.status === "running" || run.status === "starting");
    earlier.hidden = !state.historyCursor;
    earlier.disabled = loading;
    if (first || atEnd) scrollTo(0, document.documentElement.scrollHeight);
  }

  async function loadEarlier(): Promise<void> {
    const held = snapshots;
    let budget = EMPTY_EARLIER_HISTORY_CONTINUATION_BUDGET;
    loading = true;
    earlierError.textContent = "";
    for (let cursor = state.historyCursor; cursor; cursor = state.historyCursor) {
      draw();
      const result = await readHistory(cursor);
      if (held !== snapshots || stopped) return;
      if (typeof result === "string" || (result.hasMoreHistory && result.nextCursor === cursor)) {
        earlierError.textContent = typeof result === "string" ? result : texts("guest_page.error.earlier");
        break;
      }
      const height = document.documentElement.scrollHeight;
      state = applyHistory(state, cursor, result);
      draw();
      scrollBy(0, document.documentElement.scrollHeight - height);
      const next = nextEarlierHistoryContinuationBudget(result, budget);
      if (!next) break;
      budget = next;
    }
    loading = false;
    draw();
  }
}

async function readHistory(cursor: string) {
  try {
    const response = await fetch(`${GUEST_HISTORY_ROUTE}?${share}&cursor=${encodeURIComponent(cursor)}`);
    return response.ok ? (parseHistoryPage(await response.json().catch(() => null)) ?? texts("guest_page.error.earlier")) : await problem(response);
  } catch {
    return texts("guest_page.error.offline");
  }
}

function composer(): HTMLElement {
  let files: File[] = [];
  let sending = false;
  const text = el("textarea", { rows: 2, dir: "auto", maxLength: GUEST_MESSAGE_MAX_LENGTH, placeholder: texts("guest_page.message"), ariaLabel: texts("guest_page.message") });
  const picker = el("input", { type: "file", multiple: true, hidden: true });
  const chips = el("div", { className: "files" });
  const error = el("p", { role: "alert", className: "error" });
  const send = el("button", { type: "submit" }, texts("guest_page.send"));
  const attach = el("button", { type: "button", className: "quiet", onclick: () => picker.click() }, texts("guest_page.attach"));
  const form = el("form", { className: "composer" }, chips, text, el("div", { className: "actions" }, attach, el("small", {}, texts("guest_page.approves")), send), picker, error);
  const draw = () => {
    send.disabled = sending || (!text.value.trim() && !files.length);
    chips.replaceChildren(...files.map((file) => el("button", { type: "button", className: "quiet", ariaLabel: texts("guest_page.remove", { name: file.name }), onclick: () => { files = files.filter((entry) => entry !== file); draw(); } }, el("bdi", {}, file.name), " ×")));
  };
  const add = (more: FileList | null | undefined) => {
    if (!more?.length) return;
    const next = [...files, ...more];
    const reason = filesProblem(next);
    error.textContent = reason ? texts(`guest_page.error.${reason}`) : "";
    if (!reason) files = next;
    draw();
  };
  picker.addEventListener("change", () => { add(picker.files); picker.value = ""; });
  text.addEventListener("input", draw);
  text.addEventListener("paste", (event) => { if (event.clipboardData?.files.length) { event.preventDefault(); add(event.clipboardData.files); } });
  form.addEventListener("dragover", (event) => event.preventDefault());
  form.addEventListener("drop", (event) => { event.preventDefault(); add(event.dataTransfer?.files); });
  text.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.altKey || event.isComposing) return;
    event.preventDefault();
    form.requestSubmit();
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (send.disabled) return;
    const sent = { text: text.value, files };
    sending = true;
    error.textContent = "";
    draw();
    let body: FormData | object = { shareId, text: sent.text.trim() };
    if (sent.files.length) {
      const form = new FormData();
      form.append("shareId", shareId!);
      form.append("text", sent.text.trim());
      for (const file of sent.files) form.append("file", file);
      body = form;
    }
    const failed = await post(`messages?${share}`, body);
    sending = false;
    if (failed) error.textContent = failed;
    else {
      // The guest can type the next message while this one goes out.
      if (text.value.startsWith(sent.text)) text.value = text.value.slice(sent.text.length);
      files = files.filter((file) => !sent.files.includes(file));
    }
    draw();
  });
  draw();
  return form;
}

async function open(): Promise<void> {
  if (!shareId) return show(notice(texts("guest_page.invalid"), texts("guest_page.invalid_body")));
  if (!credential) return follow();
  show(notice(texts("guest_page.connecting")));
  // A browser that joined before goes back in, also from the used link. Only the name form uses the link.
  const answer = await joined();
  if (answer === null) setTimeout(() => void open(), RETRY_MS);
  else if (answer) follow();
  else askName(credential);
}
void open();
