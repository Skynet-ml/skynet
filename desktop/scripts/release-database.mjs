// The database changes that a build knows. The app compares those of an offered
// build with its own before it changes the update channel: an older build cannot
// open a database that a newer one changed (src/main/update-database.ts).
import fs from "node:fs";
import path from "node:path";

const MIGRATION_FOLDERS = ["versions", "step_log_versions"];

/** @param {string} text @param {string} name @returns {string[]} The ids that an Alembic file assigns to `name`. */
function idsOf(text, name) {
  const value = new RegExp(`^${name}(?::[^=\\n]*)?\\s*=\\s*(\\([^)]*\\)|[^\\n]*)`, "m").exec(text)?.[1] ?? "";
  return [...value.matchAll(/["']([^"']+)["']/g)].map((match) => match[1]);
}

/**
 * @param {string} backend The backend folder.
 * @returns {{ revisions: string[], heads: string[] }} All revisions, and those that no other revision follows.
 */
export function alembicRevisions(backend) {
  const revisions = new Set();
  const followed = new Set();
  for (const folder of MIGRATION_FOLDERS) {
    const dir = path.join(backend, "alembic", folder);
    for (const file of fs.readdirSync(dir).filter((name) => name.endsWith(".py") && name !== "__init__.py")) {
      const text = fs.readFileSync(path.join(dir, file), "utf8");
      const ids = idsOf(text, "revision");
      if (ids.length !== 1) throw new Error(`${path.join(dir, file)} has no readable revision`);
      revisions.add(ids[0]);
      for (const id of idsOf(text, "down_revision")) followed.add(id);
    }
  }
  const missing = [...followed].filter((id) => !revisions.has(id));
  if (missing.length) throw new Error(`no migration file has the revision ${missing.join(", ")}`);
  return { revisions: [...revisions].sort(), heads: [...revisions].filter((id) => !followed.has(id)).sort() };
}

/** @param {string} t3 T3's checkout. @returns {number} The number of the last change of T3's database. */
export function engineMigration(t3) {
  const text = fs.readFileSync(path.join(t3, "apps", "server", "src", "persistence", "Migrations.ts"), "utf8");
  const numbers = [...text.matchAll(/^ {2}\[(\d+), "/gm)].map((match) => Number(match[1]));
  if (numbers.length === 0) throw new Error("T3's Migrations.ts has no readable migration");
  return Math.max(...numbers);
}

/**
 * Write the database changes of a staged app. The release command and the app read this file.
 * @param {string} stage The folder with backend/ and, when the build has one, engine/.
 */
export function writeDatabaseFile(stage) {
  const engineFile = path.join(stage, "engine", "engine.json");
  const engine = fs.existsSync(engineFile) ? JSON.parse(fs.readFileSync(engineFile, "utf8")).databaseMigration : null;
  if (engine !== null && !Number.isInteger(engine)) throw new Error(`${engineFile} has no databaseMigration: build the chat engine again`);
  fs.writeFileSync(path.join(stage, "database.json"), `${JSON.stringify({ engine, ...alembicRevisions(path.join(stage, "backend")) })}\n`);
}

/** @param {string} stage @returns {{ engine: number | null, revisions: string[] }} The `database` field of a release manifest. */
export function manifestDatabase(stage) {
  const { engine, revisions } = JSON.parse(fs.readFileSync(path.join(stage, "database.json"), "utf8"));
  return { engine, revisions };
}
