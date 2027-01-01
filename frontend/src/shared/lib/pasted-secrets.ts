// API keys in pasted text. Adapted from T3 Code (MIT), packages/client-runtime/src/secretRequest.ts.

interface KeyShape {
  name: string;
  /** Group 1 is the documented prefix; group 2, if any, is the random part. */
  pattern: RegExp;
  /** The random part's alphabet, checked so camelCase names and readable slugs do not match. */
  body: "alnum" | "letters" | null;
}

// Whole-token matches on documented prefixes and lengths only: a false match interrupts an
// ordinary paste, so an unlisted key shape is left alone.
const KEY_SHAPES: KeyShape[] = [
  { name: "OPENROUTER_API_KEY", pattern: /^(sk-or-v1-)[0-9a-f]{64}$/, body: null },
  {
    name: "ANTHROPIC_API_KEY",
    pattern: /^(sk-ant-(?:api03|admin01)-)([A-Za-z0-9_-]{93})AA$/,
    body: "alnum",
  },
  {
    name: "CLAUDE_CODE_OAUTH_TOKEN",
    pattern: /^(sk-ant-oat01-)[A-Za-z0-9_-]{80,120}$/,
    body: "alnum",
  },
  {
    name: "OPENAI_API_KEY",
    pattern:
      /^(sk-(?:proj|svcacct|admin)-)(?:[A-Za-z0-9_-]{74}|[A-Za-z0-9_-]{58})T3BlbkFJ(?:[A-Za-z0-9_-]{74}|[A-Za-z0-9_-]{58})$/,
    body: "alnum",
  },
  { name: "OPENAI_API_KEY", pattern: /^(sk-)[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}$/, body: "alnum" },
  { name: "GITHUB_TOKEN", pattern: /^(gh[pousr]_)[A-Za-z0-9]{36}$/, body: "alnum" },
  { name: "GITHUB_TOKEN", pattern: /^(github_pat_)[A-Za-z0-9]{22}_[A-Za-z0-9]{59}$/, body: "alnum" },
  { name: "GOOGLE_API_KEY", pattern: /^(AIza)[0-9A-Za-z_-]{35}$/, body: "alnum" },
  { name: "GROQ_API_KEY", pattern: /^(gsk_)[A-Za-z0-9]{52}$/, body: "alnum" },
  { name: "XAI_API_KEY", pattern: /^(xai-)[A-Za-z0-9]{80}$/, body: "alnum" },
  { name: "HF_TOKEN", pattern: /^(hf_)[A-Za-z]{34}$/, body: "letters" },
  { name: "PERPLEXITY_API_KEY", pattern: /^(pplx-)[A-Za-z0-9]{48}$/, body: "alnum" },
  { name: "REPLICATE_API_TOKEN", pattern: /^(r8_)[A-Za-z0-9]{37}$/, body: "alnum" },
  {
    name: "STRIPE_SECRET_KEY",
    pattern: /^((?:sk|rk)_(?:live|test)_)[A-Za-z0-9]{24,247}$/,
    body: "alnum",
  },
  { name: "NPM_TOKEN", pattern: /^(npm_)[A-Za-z0-9]{36}$/, body: "alnum" },
  { name: "LINEAR_API_KEY", pattern: /^(lin_api_)[A-Za-z0-9]{40}$/, body: "alnum" },
  { name: "SENDGRID_API_KEY", pattern: /^(SG\.)[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}$/, body: "alnum" },
  {
    name: "SLACK_TOKEN",
    pattern: /^(xox[bp]-)\d{6,}-\d{6,}(?:-\d{6,})?-[A-Za-z0-9]{24,64}$/,
    body: null,
  },
];

// Build tools ship variables with these prefixes to the browser, so their values are public.
const PUBLIC_PREFIXES = [
  "NEXT_PUBLIC_",
  "NUXT_PUBLIC_",
  "EXPO_PUBLIC_",
  "PUBLIC_",
  "VITE_",
  "REACT_APP_",
  "VUE_APP_",
  "GATSBY_",
  "STORYBOOK_",
];

const ASSIGNMENT =
  /^(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]{0,63})[ \t]*=[ \t]*(["']?)([^\s"'#]+)\2(?:[ \t]*#.*)?$/;

export interface PastedSecret {
  name: string;
  /** The key alone, without a `NAME=` before it. */
  value: string;
  /** The pasted line. */
  text: string;
}

function looksRandom(body: string, alphabet: "alnum" | "letters"): boolean {
  return /[a-z]/.test(body) && /[A-Z]{2}/.test(body) && (alphabet === "letters" || /\d/.test(body));
}

function keyName(value: string): string | null {
  for (const { name, pattern, body } of KEY_SHAPES) {
    const match = pattern.exec(value);
    if (!match) continue;
    const random = match[2] ?? value.slice(match[1]!.length);
    return body && !looksRandom(random, body) ? null : name;
  }
  return null;
}

/** The key of one line that holds only a known key, or `NAME=key`. */
function secretOfLine(line: string): PastedSecret | null {
  const text = line.trim();
  if (!text || text.length > 512) return null;
  const [, assigned, , quoted] = ASSIGNMENT.exec(text) ?? [];
  if (assigned && PUBLIC_PREFIXES.some((prefix) => assigned.toUpperCase().startsWith(prefix)))
    return null;
  const value = quoted ?? text;
  const name = keyName(value);
  return name ? { name: assigned ?? name, value, text } : null;
}

/** A secret that the user typed or pasted in a field: the value alone, and the name when the text is `NAME=value`. */
export function secretFromInput(input: string): { name: string | null; value: string } {
  const text = input.trim();
  const [, name, , value] = ASSIGNMENT.exec(text) ?? [];
  return name && value ? { name, value } : { name: keyName(text), value: text };
}

/** Whether a name works as an environment variable and is not itself a key. */
export function isSecretName(name: string): boolean {
  return /^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(name) && !secretOfLine(name);
}

/** `name`, or `name_2`, `name_3` and so on when it is taken. */
function freeName(name: string, taken: ReadonlySet<string>): string {
  let free = name;
  for (let n = 2; taken.has(free); n += 1) free = `${name.slice(0, 63 - String(n).length)}_${n}`;
  return free;
}

/** Take the lines that are keys out of a paste; null when it has none. No two names are equal. */
export function takeSecrets(
  pasted: string,
  takenNames: readonly string[] = [],
): { secrets: PastedSecret[]; rest: string } | null {
  const taken = new Set(takenNames);
  const secrets: PastedSecret[] = [];
  const rest = pasted.replace(/([^\r\n]*)(\r\n?|\n|$)/g, (whole, line: string) => {
    const secret = secretOfLine(line);
    if (!secret) return whole;
    const name = freeName(secret.name, taken);
    taken.add(name);
    secrets.push({ ...secret, name });
    return "";
  });
  return secrets.length ? { secrets, rest: rest.trim() ? rest : "" } : null;
}

/** What the message holds in place of a saved key. The agent's commands need only the path. */
export function secretReference(name: string, file: string): string {
  return `${name} (saved in \`${file}\`; read it inside commands and never print it)`;
}
