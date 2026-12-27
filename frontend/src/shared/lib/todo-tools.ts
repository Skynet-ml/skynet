const TODO_TOOLS = new Set(["todowrite", "todoread", "write_todos", "update_plan"]);

/**
 * Whether a call is the to-do list's own, under any host's tool name. The main chat
 * leaves these out: its list shows above the composer.
 */
export function isTodoTool(tool: string): boolean {
  return TODO_TOOLS.has(tool.toLowerCase());
}
