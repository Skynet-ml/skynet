/**
 * The sign-in command that Codex names when one of its MCP servers needs a sign-in, or null.
 * Only a plain server name counts: the text can hold words from the server, and the command
 * goes into the user's shell.
 */
export function mcpSignInCommand(message: string): string | null {
  return /`(codex mcp login [A-Za-z0-9_][A-Za-z0-9_-]*)`/.exec(message)?.[1] ?? null;
}
