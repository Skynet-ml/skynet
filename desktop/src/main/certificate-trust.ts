import fs from "node:fs";
import path from "node:path";
import { app, dialog, type BrowserWindow, type Certificate, type Session, type WebContents } from "electron";

import { isWindows } from "./platform";

/**
 * Certificates that the user accepted for a page. Electron blocks a page with a
 * bad certificate. For a session that is added here, a page that the user opens
 * asks first, and the answer counts only for this address, this certificate and
 * this error. Without an answer, or without the texts, the page stays blocked.
 */

/** The texts in the user's language: the web app owns the translations. */
const TEXT_KEYS = ["title", "authority", "name", "date", "issuedTo", "issuedBy", "valid", "fingerprint", "advice", "adviceInterface", "trust", "cancel", "failedTitle", "failed"] as const;
export type CertificateTexts = Record<(typeof TEXT_KEYS)[number], string>;

/** The errors that a user may accept, with the text that explains each. */
const REASONS: ReadonlyMap<string, "authority" | "name" | "date"> = new Map([
  ["net::ERR_CERT_AUTHORITY_INVALID", "authority"],
  ["net::ERR_CERT_COMMON_NAME_INVALID", "name"],
  ["net::ERR_CERT_DATE_INVALID", "date"],
]);

interface Approval {
  origin: string;
  fingerprint: string;
  error: string;
}

interface Trust {
  /** Null for a session that keeps nothing after the app closes. */
  file: string | null;
  advice: "advice" | "adviceInterface";
  window: () => BrowserWindow | null;
  approvals: Map<string, Approval>;
  /** Grows with each clear, so an answer to an older question cannot give the trust back. */
  cleared: number;
}

const trusts = new Map<Session, Trust>();
let texts: CertificateTexts | null = null;
let listening = false;
let asking: { trust: Trust; key: string; waiting: ((trusted: boolean) => void)[] } | null = null;

const keyOf = ({ origin, fingerprint, error }: Approval) => JSON.stringify([origin, fingerprint, error]);

/** A page's own socket reaches the same server, and it can never ask by itself. */
function originOf(raw: string): string | null {
  const url = URL.parse(raw);
  return url && (url.protocol === "https:" || url.protocol === "wss:") ? `https://${url.host}` : null;
}

/** The server chooses these names, so they must not add lines, turn the text around or flood the box. */
function plainName(name: string): string {
  const flat = name.replace(/[\s\p{C}]+/gu, " ").trim();
  const letters = [...flat];
  return letters.length > 120 ? `${letters.slice(0, 120).join("")}…` : flat;
}

const day = (seconds: number) => new Date(seconds * 1000).toISOString().slice(0, 10);

/** Put values in a text. Each value keeps its own direction inside a Hebrew line. */
const fill = (text: string, values: Record<string, string>) => text.replace(/\{(\w+)\}/g, (all, name: string) => (name in values ? `\u2068${values[name]}\u2069` : all));

function readApprovals(file: string): Map<string, Approval> {
  try {
    const saved: unknown = JSON.parse(fs.readFileSync(file, "utf8"));
    const good = (Array.isArray(saved) ? saved : []).filter((one): one is Approval => ["origin", "fingerprint", "error"].every((key) => typeof (one as Record<string, unknown> | null)?.[key] === "string"));
    return new Map(good.map((one) => [keyOf(one), one]));
  } catch {
    return new Map();
  }
}

/** Set the texts that the web app sent. A missing or too long text leaves the question off. */
export function setCertificateTexts(raw: unknown): void {
  const given = (raw ?? {}) as Record<string, unknown>;
  texts = TEXT_KEYS.every((key) => typeof given[key] === "string" && given[key] && (given[key] as string).length <= 500) ? (given as CertificateTexts) : null;
}

/** Let the pages of a session ask. A session that is not added keeps Electron's block. */
export function askForCertificates(ses: Session, options: Pick<Trust, "file" | "advice" | "window">): void {
  trusts.set(ses, { ...options, approvals: options.file ? readApprovals(options.file) : new Map(), cleared: 0 });
  if (listening) return;
  listening = true;
  app.on("certificate-error", onCertificateError);
}

/** Forget the accepted certificates of a session, with its cookies. */
export async function forgetCertificates(ses: Session): Promise<void> {
  const trust = trusts.get(ses);
  if (!trust) return;
  const had = trust.approvals.size > 0;
  trust.cleared += 1;
  trust.approvals.clear();
  try {
    if (trust.file) fs.rmSync(trust.file, { force: true });
  } finally {
    // An open connection already passed its check.
    if (had) await ses.closeAllConnections();
  }
}

function onCertificateError(event: Electron.Event, contents: WebContents, url: string, error: string, certificate: Certificate, callback: (trusted: boolean) => void, isMainFrame: boolean): void {
  if (!contents || contents.isDestroyed()) return;
  const trust = trusts.get(contents.session);
  const origin = originOf(url);
  const reason = REASONS.get(error);
  if (!trust || !origin || !reason) return;
  const approval = { origin, fingerprint: certificate.fingerprint, error };
  event.preventDefault();
  if (trust.approvals.has(keyOf(approval))) return callback(true);
  // Only the page itself asks. A part of a page stays blocked.
  if (!isMainFrame || !texts) return callback(false);
  ask(contents, trust, approval, certificate, texts, reason, callback);
}

function ask(contents: WebContents, trust: Trust, approval: Approval, certificate: Certificate, words: CertificateTexts, reason: "authority" | "name" | "date", callback: (trusted: boolean) => void): void {
  const key = keyOf(approval);
  if (asking) {
    // One question at a time, so a page cannot cover the screen with them.
    if (asking.trust === trust && asking.key === key) asking.waiting.push(callback);
    else callback(false);
    return;
  }
  const question = { trust, key, waiting: [callback] };
  asking = question;
  // An answer for a tab that closed or went on would trust a page that nobody waits for.
  const ended = new AbortController();
  const end = () => ended.abort();
  const started = (details: { isMainFrame: boolean; isSameDocument: boolean }) => {
    if (details.isMainFrame && !details.isSameDocument) end();
  };
  contents.once("destroyed", end);
  contents.on("did-start-navigation", started);
  const host = new URL(approval.origin).host;
  const cleared = trust.cleared;
  const box = {
    type: "warning" as const,
    buttons: [words.trust, words.cancel],
    defaultId: 1,
    cancelId: 1,
    signal: ended.signal,
    message: fill(words.title, { host }),
    detail: [
      words[reason],
      "",
      fill(words.issuedTo, { name: plainName(certificate.subjectName) }),
      fill(words.issuedBy, { name: plainName(certificate.issuerName) }),
      fill(words.valid, { start: day(certificate.validStart), end: day(certificate.validExpiry) }),
      fill(words.fingerprint, { fingerprint: approval.fingerprint }),
      "",
      words[trust.advice],
    ].join("\n"),
  };
  const save = (): boolean => {
    if (trust.cleared !== cleared) return false;
    // Save first: an approval that a failed write lost would come back as a question after a restart.
    if (trust.file) {
      try {
        fs.mkdirSync(path.dirname(trust.file), { recursive: true });
        fs.writeFileSync(trust.file, JSON.stringify([...trust.approvals.values(), approval]), { mode: 0o600 });
      } catch {
        dialog.showErrorBox(fill(words.failedTitle, { host }), words.failed);
        return false;
      }
    }
    trust.approvals.set(key, approval);
    return true;
  };
  const show = async () => {
    // On Windows a box that belongs to the app window can block its own buttons.
    const win = isWindows() ? null : trust.window();
    const { response } = await (win && !win.isDestroyed() ? dialog.showMessageBox(win, box) : dialog.showMessageBox(box));
    return response === 0 && !ended.signal.aborted && save();
  };
  void show()
    .catch(() => false)
    .then((trusted) => {
      asking = null;
      if (!contents.isDestroyed()) {
        contents.off("destroyed", end);
        contents.off("did-start-navigation", started);
      }
      for (const answer of question.waiting) answer(trusted);
    });
}
