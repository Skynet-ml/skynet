import crypto from "node:crypto";
import type { MessageBoxOptions, MessageBoxReturnValue } from "electron";
import { LOCAL_USER_EMAIL, mintSessionToken } from "./hosted-link";
import { isWindows, type Platform } from "./platform";

/*
 * The native dialogs of phone control (SKY-1710). A web page and a local program can only ask the local backend
 * for a change. This module reads that change itself, shows it, and proves exactly the values that it showed.
 * The bytes of the proof are in `backend/core/local/remote/dialog_proof.py`.
 */

const LABEL = Buffer.from("skynet-remote-consent-v1");
const CHANGE_ID = /^[A-Za-z0-9_-]{1,64}$/;

/** The actions that a dialog can show, each with its fields in order. Any other change is refused. */
const ACTIONS: Record<string, readonly string[]> = {
  turn_on: ["switch"],
  raise_mode: ["mode"],
  allow_chat: ["chat_id", "title"],
  add_folder: ["kind", "path"],
  // The id is a hash of the two keys of the phone, so the proof covers the keys too.
  allow_phone: ["phone_id", "name", "digits"],
};

export type Language = "en" | "he";
/** How a change ended. The names with an underscore are the backend's codes with no `local.remote.` before them. */
export type ConsentResult = "confirmed" | "refused" | "busy" | "failed" | "change_ended" | "pairing_ended" | "phone_known";

export interface RemoteChange {
  id: string;
  action: string;
  fields: { name: string; value: string }[];
  challenge: Buffer;
  /** Unix seconds. */
  expiresAt: number;
}

/** Read the backend's answer. Null when it is not the asked change, or has an action or a field that no dialog shows. */
export function parseChange(raw: unknown, id: string): RemoteChange | null {
  const body = (raw ?? {}) as { id?: unknown; action?: unknown; fields?: unknown; challenge?: unknown; expires_at?: unknown };
  if (body.id !== id || typeof body.action !== "string" || !Object.hasOwn(ACTIONS, body.action)) return null;
  if (typeof body.challenge !== "string" || !Number.isSafeInteger(body.expires_at) || !Array.isArray(body.fields)) return null;
  const challenge = Buffer.from(body.challenge, "base64");
  const names = ACTIONS[body.action];
  if (challenge.length !== 32 || body.fields.length !== names.length) return null;
  const fields: RemoteChange["fields"] = [];
  for (const [index, field] of (body.fields as ({ name?: unknown; value?: unknown } | null)[]).entries()) {
    if (field?.name !== names[index] || typeof field.value !== "string") return null;
    fields.push({ name: names[index], value: field.value });
  }
  return { id, action: body.action, fields, challenge, expiresAt: body.expires_at as number };
}

function uint32(value: number): Buffer {
  const bytes = Buffer.alloc(4);
  bytes.writeUInt32BE(value);
  return bytes;
}

/** The proof that the person allowed this change: HMAC-SHA256 as lower-case hex. `secret` is hex. */
export function proveChange(secret: string, change: RemoteChange): string {
  const framed = (part: string | Buffer) => {
    const bytes = Buffer.from(part as string);
    return Buffer.concat([uint32(bytes.length), bytes]);
  };
  const text = Buffer.concat([
    LABEL,
    ...[change.id, change.challenge, String(change.expiresAt), change.action].map(framed),
    uint32(change.fields.length),
    ...change.fields.flatMap(({ name, value }) => [framed(name), framed(value)]),
  ]);
  return crypto.createHmac("sha256", Buffer.from(secret, "hex")).update(text).digest("hex");
}

/**
 * Show each character that has no shape or that changes the lines or the direction as its code, for example
 * `<U+202E>`. Such a character could make another name or path look like the one that the person knows.
 */
export function visible(text: string): string {
  return text.replace(
    /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}]/gu,
    // The two emoji style marks change no meaning, and many phone names have an emoji.
    (char) => (/[\ufe0e\ufe0f]/.test(char) ? char : `<U+${(char.codePointAt(0) as number).toString(16).toUpperCase().padStart(4, "0")}>`),
  );
}

// A value keeps its own direction and cannot move the text around it. A path always reads from left to right.
const isolated = (text: string) => `\u2068${visible(text)}\u2069`;
const isolatedLtr = (text: string) => `\u2066${visible(text)}\u2069`;

export interface ConsentText {
  message: string;
  detail: string;
  allow: string;
  cancel: string;
}

interface Texts {
  cancel: string;
  allow: string;
  turnOn: string;
  switches: Record<string, [message: string, detail: string]>;
  modes: Record<string, [message: string, detail: string]>;
  privateNetworks: string;
  chat: [message: string, detail: string];
  untitled: string;
  folders: Record<string, [message: string, detail: string]>;
  phone: [message: string, detail: string];
  phoneName: string;
  phoneDigits: string;
}

const TEXTS: Record<Language, Texts> = {
  en: {
    cancel: "Cancel",
    allow: "Allow",
    turnOn: "Turn on",
    switches: {
      enabled: [
        "Turn on phone control?",
        "A paired phone can approve commands, so it can run code on this computer. Pair only your own phone.",
      ],
      all_chats: [
        "Allow all chats on your phone?",
        "A paired phone can then see and use each chat in the folders that you allowed, also new chats.",
      ],
      full_access: ["Allow full access from your phone?", "A paired phone can then run any command on this computer with no question."],
      terminal: [
        "Allow a terminal on your phone?",
        "A paired phone can then run any command as you on this computer. The permission mode of a chat does not limit it.",
      ],
      files: ["Allow files on your phone?", "A paired phone can then list, search and read the files in the folders that you allowed."],
      git: [
        "Allow Git on your phone?",
        "A paired phone can then commit and push in the folders that you allowed. Git hooks and Git settings of these projects can run programs.",
      ],
      route: [
        "Allow a local connection from your phone?",
        "This computer then opens one encrypted port for paired phones. The port is open on each network that this computer joins. Your system can ask about the firewall.",
      ],
      session_approval: [
        "Allow “Allow for this session” on your phone?",
        "A paired phone can then allow an agent to run every command without a question, until its session ends.",
      ],
    },
    modes: {
      auto_accept_edits: [
        "Raise the highest permission mode to “Auto-accept edits”?",
        "A paired phone can then change files on this computer with no question.",
      ],
      auto: [
        "Raise the highest permission mode to “Auto”?",
        "A paired phone can then change files and run most commands on this computer with no question.",
      ],
    },
    privateNetworks: "If Windows asks, allow private networks only.",
    chat: ["Allow this chat on your phone?", "A paired phone can then read this chat and send messages in it."],
    untitled: "Untitled chat",
    folders: {
      folder: ["Allow this folder on your phone?", "A paired phone can then use chats that work in this folder."],
      clones: [
        "Allow the repositories that Skynet clones on your phone?",
        "A paired phone can then use chats that work in these repositories, also in repositories that Skynet clones later.",
      ],
    },
    phone: [
      "Allow this phone?",
      "Allow it only if your phone shows the same 6 digits. A paired phone can approve commands, so it can run code on this computer.",
    ],
    phoneName: "Phone:",
    phoneDigits: "Digits:",
  },
  he: {
    cancel: "ביטול",
    allow: "אישור",
    turnOn: "הפעלה",
    switches: {
      enabled: [
        "להפעיל שליטה מהטלפון?",
        "טלפון מצומד יכול לאשר פקודות, ולכן הוא יכול להריץ קוד במחשב הזה. צמדו רק את הטלפון שלכם.",
      ],
      all_chats: [
        "לאפשר את כל השיחות בטלפון?",
        "טלפון מצומד יוכל לראות כל שיחה בתיקיות שאישרתם ולהשתמש בה, גם בשיחות חדשות.",
      ],
      full_access: ["לאפשר גישה מלאה מהטלפון?", "טלפון מצומד יוכל להריץ כל פקודה במחשב הזה בלי לשאול."],
      terminal: [
        "לאפשר טרמינל בטלפון?",
        "טלפון מצומד יוכל להריץ בשמכם כל פקודה במחשב הזה. מצב ההרשאות של השיחה לא מגביל אותו.",
      ],
      files: ["לאפשר קבצים בטלפון?", "טלפון מצומד יוכל להציג, לחפש ולקרוא את הקבצים בתיקיות שאישרתם."],
      git: [
        "לאפשר את Git בטלפון?",
        "טלפון מצומד יוכל לבצע commit ו־push בתיקיות שאישרתם. ה־hooks וההגדרות של Git בפרויקטים האלה יכולים להפעיל תוכניות.",
      ],
      route: [
        "לאפשר חיבור מקומי מהטלפון?",
        "המחשב הזה יפתח פורט מוצפן אחד לטלפונים מצומדים. הפורט פתוח בכל רשת שהמחשב מתחבר אליה. ייתכן שהמערכת תשאל על חומת האש.",
      ],
      session_approval: [
        "לאפשר בטלפון את “אישור לסשן הזה”?",
        "טלפון מצומד יוכל לאפשר לסוכן להריץ כל פקודה בלי לשאול, עד שהסשן שלו מסתיים.",
      ],
    },
    modes: {
      auto_accept_edits: [
        "להעלות את מצב ההרשאות הגבוה ביותר ל־“אישור עריכות אוטומטי”?",
        "טלפון מצומד יוכל לשנות קבצים במחשב הזה בלי לשאול.",
      ],
      auto: [
        "להעלות את מצב ההרשאות הגבוה ביותר ל־“אוטומטי”?",
        "טלפון מצומד יוכל לשנות קבצים ולהריץ את רוב הפקודות במחשב הזה בלי לשאול.",
      ],
    },
    privateNetworks: "אם Windows שואל, אשרו רק רשתות פרטיות.",
    chat: ["לאפשר את השיחה הזו בטלפון?", "טלפון מצומד יוכל לקרוא את השיחה הזו ולשלוח בה הודעות."],
    untitled: "שיחה ללא שם",
    folders: {
      folder: ["לאפשר את התיקייה הזו בטלפון?", "טלפון מצומד יוכל להשתמש בשיחות שעובדות בתיקייה הזו."],
      clones: [
        "לאפשר בטלפון את המאגרים ש־Skynet משכפל?",
        "טלפון מצומד יוכל להשתמש בשיחות שעובדות במאגרים האלה, וגם במאגרים ש־Skynet ישכפל בעתיד.",
      ],
    },
    phone: [
      "לאשר את הטלפון הזה?",
      "אשרו רק אם הטלפון מציג את אותן 6 ספרות. טלפון מצומד יכול לאשר פקודות, ולכן הוא יכול להריץ קוד במחשב הזה.",
    ],
    phoneName: "טלפון:",
    phoneDigits: "ספרות:",
  },
};

/** The text of the dialog for a change. Null for a value that no dialog knows, so the change is refused. */
export function consentText(change: RemoteChange, language: Language, platform?: Platform): ConsentText | null {
  const t = TEXTS[language];
  const values = Object.fromEntries(change.fields.map(({ name, value }) => [name, value]));
  const known = (table: Record<string, [string, string]>, key: string) => (Object.hasOwn(table, key) ? table[key] : null);
  const text = (entry: [string, string] | null, lines: string[] = [], allow = t.allow, after: string[] = []) =>
    entry && { message: entry[0], detail: [...lines, entry[1], ...after].join("\n\n"), allow, cancel: t.cancel };
  switch (change.action) {
    case "turn_on": {
      const after = values.switch === "route" && isWindows(platform) ? [t.privateNetworks] : [];
      return text(known(t.switches, values.switch), [], values.switch === "enabled" ? t.turnOn : t.allow, after);
    }
    case "raise_mode":
      return text(known(t.modes, values.mode));
    case "allow_chat":
      // A very long title could push the buttons off the screen. The proof still covers all of it.
      return text(t.chat, [isolated([...(values.title.trim() || t.untitled)].slice(0, 200).join(""))]);
    case "add_folder":
      return values.path ? text(known(t.folders, values.kind), [isolatedLtr(values.path)]) : null;
    case "allow_phone":
      if (!/^[0-9]{6}$/.test(values.digits) || !values.name.trim()) return null;
      return text(t.phone, [`${t.phoneName} ${isolated(values.name)}\n${t.phoneDigits} ${isolatedLtr(values.digits)}`]);
    default:
      return null;
  }
}

/** The local backend, and the two keys that only this process and the backend share. */
export interface ConsentBackend {
  origin: string;
  authSecret: string;
  consentSecret: string;
}

/** Call a phone control route of the local backend as the local user. */
function callBackend(backend: ConsentBackend, method: string, route = "", body?: unknown): Promise<Response> {
  return fetch(`${backend.origin}/local/remote-control${route}`, {
    method,
    headers: {
      authorization: `Bearer ${mintSessionToken(backend.authSecret, LOCAL_USER_EMAIL)}`,
      ...(body === undefined ? {} : { "content-type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    redirect: "error",
    signal: AbortSignal.timeout(20_000),
  });
}

/** What this process reads from the state of phone control. */
export type RemoteControlAnswer = { enabled?: unknown; connection?: unknown; turn_running?: unknown };

/** Read the state of phone control. An empty object is a backend with no phone control. */
export async function readRemoteControl(backend: ConsentBackend): Promise<RemoteControlAnswer> {
  const answer = await callBackend(backend, "GET");
  if (answer.status === 404) return {};
  if (!answer.ok) throw new Error(`HTTP ${answer.status}`);
  return ((await answer.json()) ?? {}) as RemoteControlAnswer;
}

export interface ConsentDeps {
  /** Null while the local backend does not run. */
  backend: () => ConsentBackend | null;
  language: () => Promise<Language>;
  show: (options: MessageBoxOptions) => Promise<MessageBoxReturnValue>;
  log: (line: string) => void;
  /** The person turned phone control on, and the backend stored it. */
  onTurnOn?: () => void;
}

/** Build the function that asks the person about one change. It shows one dialog at a time. */
export function createConsent(deps: ConsentDeps): (id: unknown) => Promise<ConsentResult> {
  let open = false;

  const ask = async (id: string, backend: ConsentBackend): Promise<ConsentResult> => {
    const call = (method: string, suffix = "", body?: unknown) => callBackend(backend, method, `/changes/${id}${suffix}`, body);
    const answer = await call("GET");
    if (answer.status === 410) return "change_ended";
    const change = answer.ok ? parseChange(await answer.json(), id) : null;
    const text = change && consentText(change, await deps.language());
    if (!change || !text) {
      deps.log(`phone control: refused a change that no dialog knows (HTTP ${answer.status})`);
      return "failed";
    }
    const ended = () => Date.now() >= change.expiresAt * 1000;
    if (ended()) return "change_ended";
    // Cancel is the default and the first button, so Enter, Escape and a closed dialog all change nothing.
    const { response } = await deps.show({
      type: "warning",
      message: text.message,
      detail: text.detail,
      buttons: [text.cancel, text.allow],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
    });
    if (response !== 1) {
      // A change that stays open does no harm: it ends by itself.
      await call("DELETE").catch(() => undefined);
      return "refused";
    }
    if (ended()) return "change_ended";
    const stored = await call("POST", "/confirm", { proof: proveChange(backend.consentSecret, change) });
    if (stored.ok) {
      if (change.action === "turn_on" && change.fields[0].value === "enabled") deps.onTurnOn?.();
      return "confirmed";
    }
    deps.log(`phone control: the backend refused an answer (HTTP ${stored.status})`);
    if (stored.status === 410) return "change_ended";
    // Only these two need another step of the person. The text for them is in the web app.
    const { code } = (await stored.json().catch(() => ({}))) as { code?: unknown };
    return code === "local.remote.pairing_ended" ? "pairing_ended" : code === "local.remote.phone_known" ? "phone_known" : "failed";
  };

  return async (id) => {
    const backend = deps.backend();
    if (typeof id !== "string" || !CHANGE_ID.test(id) || !backend) return "failed";
    if (open) return "busy";
    open = true;
    try {
      return await ask(id, backend);
    } catch (err) {
      deps.log(`phone control: the dialog failed: ${err instanceof Error ? err.message : String(err)}`);
      return "failed";
    } finally {
      open = false;
    }
  };
}
