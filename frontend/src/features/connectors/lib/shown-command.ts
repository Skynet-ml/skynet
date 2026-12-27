import type { LocalMcpApproval } from "@/shared/lib/api";

/** Stands for a value that is not shown. It has no quotes, so a real "•••" argument looks different. */
const HIDDEN = "•••";

// Characters that a person cannot see, or that change the order of the text around them.
const INVISIBLE = /[\p{C}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}\u{2800}]|(?! )\p{Zs}/gu;

/** Text with each invisible or direction character as an escape such as ``\u{202e}``. */
export function visibleText(text: string): string {
  return text.replace(INVISIBLE, (char) => `\\u{${char.codePointAt(0)!.toString(16)}}`);
}

// Backslashes that would change how the quote, the end or the escape after them reads.
// The lookbehind starts each match at the first one, so a very long run cannot freeze the screen.
const UNCLEAR_BACKSLASHES = new RegExp(`(?<!\\\\)\\\\+(?="|$|u\\{|${INVISIBLE.source})`, "gu");

/**
 * One argument with a clear border: quotes when it holds more than plain characters.
 *
 * A Windows path keeps its single backslashes. Only an unclear backslash is
 * doubled, so two different arguments never look the same.
 */
function quote(text: string): string {
  if (/^[\w@%+=:,./\\~^-]*[\w@%+=:,./~^-]$/.test(text)) return text;
  const clear = text.replace(UNCLEAR_BACKSLASHES, "$&$&").replace(/"/g, '\\"');
  const quoted = `"${visibleText(clear)}"`;
  // An isolate stops a right-to-left argument from moving the arguments next to it.
  return /[^\x20-\x7e]/.test(quoted) ? `\u2066${quoted}\u2069` : quoted;
}

// These flags take no value, or a value that is no secret. Every other flag hides the next word.
const SAFE_FLAGS = new Set(
  (
    "-y --yes --stdio --interactive --headless --isolated --read-only --verbose --debug --quiet " +
    "--port --host --transport --directory --from --with --package --python --network --name " +
    "--pull --platform --browser"
  ).split(" "),
);
const DOCKER_FLAGS = new Set(["-i", "-t", "-it", "--rm", "--init"]);
const SAFE_PATH =
  /^(mcp|sse|api|http|stream|public|servers?|oauth|mcp-oauth|opik|planetscale|v\d{1,2})?$/i;
const SECRET_WORD =
  /^(api[-_]?key|key|token|secret|password|passwd|pass|pwd|pat|bearer|basic|auth|authorization):?$/i;
const RANDOM_TEXT = /^(?=.*\d)(?=.*[a-z])[\w+-]{24,}$/i;
const KEY_PREFIX =
  /^((sk|pk|rk|gh[a-z]|github_pat|glpat|xox[a-z]|hf|npm|pypi)[-_][\w-]{6,}|AKIA\w{8,}|eyJ[\w-]{8,})$/;

const looksLikeKey = (text: string) =>
  text.split(/[\s/=:,.@]/).some((piece) => RANDOM_TEXT.test(piece) || KEY_PREFIX.test(piece));

/** What the screen shows for a text, and whether a part of it is hidden. */
export interface Shown {
  text: string;
  hidden: boolean;
}

const plain = (text: string): Shown => ({ text: quote(text), hidden: false });
const masked = (before = ""): Shown => ({
  text: (before && quote(before)) + HIDDEN,
  hidden: true,
});

/** A URL with its user name, query, fragment and each path part that is not a known word hidden. */
export function shownUrl(raw: string): Shown {
  const match = /^([a-z][a-z0-9+.-]*:\/\/)([^/?#\\]*)([^?#]*)(.*)$/is.exec(raw);
  if (!match) return masked();
  const [, scheme = "", authority = "", path = "", rest = ""] = match;
  const at = authority.lastIndexOf("@");
  const host = authority.slice(at + 1);
  const labels = host.split(".");
  let hidden = at >= 0 || !!rest;
  const part = (text: string, known: boolean) => {
    if (known) return quote(text);
    hidden = true;
    return HIDDEN;
  };
  const shownHost = labels
    .map((label) => (label ? part(label, !looksLikeKey(label)) : ""))
    .join(".");
  const shownPath = path
    .split("/")
    .map((text) => (text ? part(text, SAFE_PATH.test(text) || labels.includes(text)) : ""))
    .join("/");
  const text = `${scheme}${at >= 0 ? `${HIDDEN}@` : ""}${shownHost}${shownPath}`;
  return { text: rest ? `${text}${rest[0]}${HIDDEN}` : text, hidden };
}

/** One word of a command by its own form, without the word before it. */
function shownWord(word: string): Shown {
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(word)) return shownUrl(word);
  // Padded base64 also ends in "=", so an assignment with no value cannot show its name.
  if (looksLikeKey(word) || /[?]|:\/\/|^\/\/|^[^=]*=+$/.test(word)) return masked();
  const assigned = /^(-{0,2}[a-z_][\w-]*)=(.*)$/is.exec(word);
  if (assigned) {
    const [, name = "", value = ""] = assigned;
    if (!SAFE_FLAGS.has(name)) return masked(`${name}=`);
    const shown = shownWord(value);
    return { ...shown, text: `${name}=${shown.text}` };
  }
  if (word.includes("=")) return masked();
  const drive = /^[a-z]:\\/i.exec(word)?.[0] ?? "";
  // A header, an image tag, a port, or a user name with its password.
  const named = drive ? null : /^([^\s:]+:)(.+)$/s.exec(word);
  if (named) return /^(latest|v?\d[\d.]*)$/.test(named[2]!) ? plain(word) : masked(named[1]);
  if (drive || /^(~|\.{1,2})?\//.test(word)) {
    // A path can hold spaces, but not a second command line with a secret in it.
    const words = word.split(/\s+/).slice(1);
    const secret = words.some((w) => w.startsWith("-") || SECRET_WORD.test(w));
    return secret || /:./s.test(word.slice(drive.length)) ? masked() : plain(word);
  }
  if (/\s/.test(word)) return masked();
  if (!word.startsWith("-") || /^(--?|-[a-z]|--[a-z][a-z-]{0,31})$/i.test(word)) return plain(word);
  // A short flag can have its value attached, as in "-pVALUE".
  return DOCKER_FLAGS.has(word) ? plain(word) : masked(/^-[a-z]/i.exec(word)?.[0]);
}

/**
 * What the user approves for a plugin's server, one text for each part, with no value of a variable.
 *
 * Nothing else is hidden: a script or a flag's value must not hide behind dots as in the list.
 */
export function shownApproval(approval: LocalMcpApproval): Array<[keyof LocalMcpApproval, string]> {
  return (Object.entries(approval) as Array<[keyof LocalMcpApproval, string[]]>).map(
    ([part, words]) => [
      part,
      words.map((word) => quote(word) + (part === "values" ? `=${HIDDEN}` : "")).join(" "),
    ],
  );
}

/**
 * A local command as the screen shows it, for the server list.
 *
 * Each argument has a clear border and no invisible character. A value that can
 * be a secret is hidden in its place: every value after a flag that is not in
 * the list of safe flags, every header, assignment and script, and the unknown
 * parts of a URL. A plain word with no flag before it is shown, so this cannot
 * find a secret that looks like a normal word, such as short base64 with no
 * padding, or like a port or a version after a colon.
 */
export function shownCommand(command: string, args: readonly string[]): Shown {
  const program = command.split(/[/\\]/).pop() ?? "";
  const docker = /^(docker|podman)$/.test(program);
  const safe = (word: string) =>
    SAFE_FLAGS.has(word) ||
    (docker && DOCKER_FLAGS.has(word)) ||
    (word === "-m" && /^python[\d.]*$/.test(program));
  const words = [command, ...args];
  const shown = words.map((word, i): Shown => {
    const before = i > 0 ? words[i - 1]! : "";
    if (safe(word)) return plain(word);
    const variableName =
      docker && /^(-e|--env)$/.test(before) && /^[A-Z]+(_[A-Z0-9]+)+$/.test(word);
    const isValue =
      SECRET_WORD.test(before) || (/^-+[^-=][^=]*$/.test(before) && !safe(before) && !variableName);
    return isValue ? masked() : shownWord(word);
  });
  return {
    text: shown.map(({ text }) => text).join(" "),
    hidden: shown.some(({ hidden }) => hidden),
  };
}
