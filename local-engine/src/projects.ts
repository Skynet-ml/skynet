/** Projects: clones, the repositories beside the project folder, and the command that runs when a chat is done. */
import { createClones } from "./clones.ts";
import type { Context } from "./context.ts";
import { createProjectActions } from "./project-actions.ts";
import { createProjectRepositories } from "./project-repositories.ts";
import type { ProjectsApi } from "./types.ts";

export const createProjects = (context: Context): ProjectsApi => ({ ...createClones(context), ...createProjectRepositories(context), ...createProjectActions(context) });
