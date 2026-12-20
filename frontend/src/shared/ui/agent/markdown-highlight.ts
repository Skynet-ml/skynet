/**
 * Syntax colours for a chat code block, picked by the fence's language name
 * from the code editor's grammar catalogue. Imported lazily, so a chat pays
 * for it only when a reply holds code.
 */

import { LanguageDescription } from "@codemirror/language";
import { languages } from "@codemirror/language-data";
import { highlightCode, tagHighlighter, tags } from "@lezer/highlight";
import { CODE_HIGHLIGHT_SPECS, type CodeHighlightSpec } from "@/shared/ui/code-highlight-style";
import { isPlainLanguage } from "./markdown-source";

export interface CodeToken {
  text: string;
  /** Inline colour and type style; absent for plain text. */
  style?: { color: string; fontWeight?: "bold"; fontStyle?: "italic" };
}

/**
 * ChatGPT's token classes for chat code blocks. The colours come from the
 * `--code-*` variables, which the chat sets to ChatGPT's palette by default
 * and to the user's Settings > Code colours otherwise. Names, operators and
 * punctuation stay in the text colour.
 */
export const CHAT_HIGHLIGHT_SPECS: CodeHighlightSpec[] = [
  { tag: tags.keyword, color: "var(--code-keyword)" },
  { tag: tags.self, color: "var(--code-keyword)" },
  { tag: tags.string, color: "var(--code-string)" },
  { tag: tags.number, color: "var(--code-number)" },
  { tag: tags.bool, color: "var(--code-number)" },
  { tag: tags.null, color: "var(--code-number)" },
  { tag: tags.atom, color: "var(--code-number)" },
  { tag: tags.function(tags.variableName), color: "var(--code-function)" },
  { tag: tags.function(tags.propertyName), color: "var(--code-function)" },
  { tag: tags.special(tags.variableName), color: "var(--code-function)" },
  { tag: tags.tagName, color: "var(--code-function)" },
  { tag: tags.definition(tags.function(tags.variableName)), color: "var(--code-type)" },
  { tag: tags.typeName, color: "var(--code-type)" },
  { tag: tags.className, color: "var(--code-type)" },
  { tag: tags.attributeName, color: "var(--code-attr)" },
  { tag: tags.propertyName, color: "var(--code-attr)" },
  { tag: tags.comment, color: "var(--code-comment)", fontStyle: "italic" },
];

const highlighters = new Map<CodeHighlightSpec[], ReturnType<typeof tagHighlighter>>();

function highlighterFor(specs: CodeHighlightSpec[]) {
  let highlighter = highlighters.get(specs);
  if (!highlighter) {
    highlighter = tagHighlighter(specs.map((spec, i) => ({ tag: spec.tag, class: String(i) })));
    highlighters.set(specs, highlighter);
  }
  return highlighter;
}

function findLanguage(name: string): LanguageDescription | null {
  return (
    LanguageDescription.matchLanguageName(languages, name) ??
    LanguageDescription.matchFilename(languages, `file.${name}`)
  );
}

/**
 * Tokens for `code`, or null when no grammar matches the language name.
 *
 * Args:
 *   language: The fence's first word, such as "ts" or "python".
 *   code: The block's text.
 *   specs: The token colours: the app's shared ones by default, or the chat's
 *     `CHAT_HIGHLIGHT_SPECS`, whose `--code-*` variables only the chat sets.
 */
export async function highlightTokens(
  language: string,
  code: string,
  specs: CodeHighlightSpec[] = CODE_HIGHLIGHT_SPECS,
): Promise<CodeToken[] | null> {
  const name = language.toLowerCase();
  const description = isPlainLanguage(name) ? null : findLanguage(name);
  if (!description) return null;
  const support = await description.load();
  const tree = support.language.parser.parse(code);
  const tokens: CodeToken[] = [];
  highlightCode(
    code,
    tree,
    highlighterFor(specs),
    (text, classes) => {
      // Nested tags come back space-separated; the innermost wins.
      const last = classes.split(" ").filter(Boolean).pop();
      const spec = last == null ? undefined : specs[Number(last)];
      tokens.push(
        spec
          ? {
              text,
              style: { color: spec.color, fontWeight: spec.fontWeight, fontStyle: spec.fontStyle },
            }
          : { text },
      );
    },
    () => tokens.push({ text: "\n" }),
  );
  return tokens;
}
