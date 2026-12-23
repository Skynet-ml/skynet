/** The sentences around the answers in a message that answers the agent's questions. */
export const ANSWERS_HEAD = "User has answered your questions: ";
export const ANSWERS_TAIL = ". You can now continue with the user's answers in mind.";

/**
 * Where the answers end and the user's own text starts; 0 in a message with no answers. The model
 * wrote the questions and the options before it. An edit can remove one of the two sentences.
 */
export function answersEnd(text: string): number {
  const tail = text.lastIndexOf(ANSWERS_TAIL);
  if (tail >= 0) return tail + ANSWERS_TAIL.length;
  return text.trimStart().startsWith(ANSWERS_HEAD.trimEnd()) ? text.length : 0;
}
