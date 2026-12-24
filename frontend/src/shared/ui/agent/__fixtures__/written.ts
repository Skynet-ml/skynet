import type { Message, Written } from "../model-parts.ts";

/** Test notation: the text between ⟦ and ⟧ is what the user did not write. */
export function written(shown: string): Written {
  const modelParts: Array<[number, number]> = [];
  let text = "";
  for (const piece of shown.split(/([⟦⟧])/)) {
    if (piece === "⟦") modelParts.push([text.length, text.length]);
    else if (piece === "⟧") modelParts.at(-1)![1] = text.length;
    else text += piece;
  }
  return { text, modelParts };
}

/** A message in the same notation. */
export function show(message: Message): string {
  if (typeof message === "string") return message;
  return [...message.modelParts]
    .reverse()
    .reduce((out, [a, b]) => `${out.slice(0, a)}⟦${out.slice(a, b)}⟧${out.slice(b)}`, message.text);
}
