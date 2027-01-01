import type { KeyCondition } from "@/features/local-engine/types";

/** What Skynet knows at a key press. Another name in a condition counts as false. */
export const FACTS = ["terminalFocus", "editableFocus", "isDesktop", "isMac"] as const;
export type Fact = (typeof FACTS)[number];

/** Skynet knows these too, but only a text can use them. */
const TEXT_FACTS = ["rightPanelOpen", "previewFocus", "modelPickerOpen", "usagePageOpen", "composerFocus", "composerEmpty", "turnRunning", "draftThreadRoute"];

/** The engine refuses a longer or deeper condition. */
export const MAX_CONDITION = 256;
const MAX_DEPTH = 64;

/**
 * Read a condition by the engine's own grammar: names, `!`, `&&`, `||` and brackets.
 *
 * Returns:
 *   The condition; undefined for an empty text, which is true everywhere; null for a wrong text.
 */
export function parseCondition(text: string): KeyCondition | undefined | null {
  if (!text.trim()) return undefined;
  if (text.trim().length > MAX_CONDITION) return null;
  const tokens = text.match(/&&|\|\||[!()]|[A-Za-z_][A-Za-z0-9_.-]*|\S/g) ?? [];
  let at = 0;

  const primary = (depth: number): KeyCondition | null => {
    const token = tokens[at++];
    if (token === "(") {
      if (depth >= MAX_DEPTH) return null;
      const node = either(depth + 1);
      return node && tokens[at++] === ")" ? node : null;
    }
    return token && /^[A-Za-z_]/.test(token) ? { type: "identifier", name: token } : null;
  };
  const unary = (depth: number): KeyCondition | null => {
    let nots = 0;
    while (tokens[at] === "!") {
      at++;
      if (++nots > MAX_DEPTH) return null;
    }
    let node = primary(depth);
    while (node && nots-- > 0) node = { type: "not", node };
    return node;
  };
  const chain =
    (type: "and" | "or", sign: string, next: (depth: number) => KeyCondition | null) =>
    (depth: number): KeyCondition | null => {
      let left = next(depth);
      while (left && tokens[at] === sign) {
        at++;
        const right = next(depth);
        left = right && { type, left, right };
      }
      return left;
    };
  const both = chain("and", "&&", unary);
  const either = chain("or", "||", both);

  const node = either(0);
  return at === tokens.length ? node : null;
}

/** The names in a condition that Skynet does not know. */
export function unknownNames(node: KeyCondition | undefined | null): string[] {
  if (!node) return [];
  if (node.type === "not") return unknownNames(node.node);
  if (node.type !== "identifier")
    return [...new Set([...unknownNames(node.left), ...unknownNames(node.right)])];
  return [...FACTS, ...TEXT_FACTS, "true", "false"].includes(node.name) ? [] : [node.name];
}

export type Choices = Readonly<Partial<Record<Fact, boolean>>>;

/** The yes or no of each fact, or null for a condition that such choices cannot say. */
export function choicesOf(node: KeyCondition | undefined | null): Choices | null {
  if (node === undefined) return {};
  if (node === null) return null;
  if ("left" in node) {
    if (node.type === "or") return null;
    const left = choicesOf(node.left);
    const right = choicesOf(node.right);
    if (!left || !right || Object.keys(right).some((fact) => fact in left)) return null;
    return { ...left, ...right };
  }
  const value = node.type === "identifier";
  const name = node.type === "identifier" ? node : node.node;
  if (name.type !== "identifier" || !(FACTS as readonly string[]).includes(name.name)) return null;
  return { [name.name]: value };
}

export const textOfChoices = (choices: Choices): string =>
  FACTS.flatMap((fact) =>
    choices[fact] === undefined ? [] : [choices[fact] ? fact : `!${fact}`],
  ).join(" && ");
