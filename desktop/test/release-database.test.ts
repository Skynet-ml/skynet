import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { alembicRevisions, engineMigration, manifestDatabase, writeDatabaseFile } from "../scripts/release-database.mjs";
import { FEED_PACKAGES, writeFeedManifests } from "../scripts/release-feed.mjs";

let dir = "";
beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-release-"));
});
afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));
const put = (file: string, text: string) => {
  fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
  fs.writeFileSync(path.join(dir, file), text);
};
const stageBackend = () => {
  put("backend/alembic/versions/a.py", '"""First.\n\nRevision ID: wrong\n"""\nrevision: str = "a1"\ndown_revision: Union[str, None] = None\n');
  put("backend/alembic/versions/b.py", "revision = 'b2'\ndown_revision = 'a1'\n");
  put("backend/alembic/versions/c.py", 'revision: str = "c3"\ndown_revision: Union[str, Sequence[str], None] = "a1"\n');
  put("backend/alembic/versions/d.py", 'revision: str = "d4"\ndown_revision = (\n    "b2",\n    "c3",\n)\n');
  put("backend/alembic/step_log_versions/s.py", 'revision: str = "s1"\ndown_revision = None\n');
};

it("reads all revisions and the last ones, also after a merge of two", () => {
  stageBackend();
  expect(alembicRevisions(path.join(dir, "backend"))).toEqual({ revisions: ["a1", "b2", "c3", "d4", "s1"], heads: ["d4", "s1"] });
  put("backend/alembic/versions/e.py", 'revision = "e5"\ndown_revision = "gone"\n');
  expect(() => alembicRevisions(path.join(dir, "backend"))).toThrow("gone");
  put("backend/alembic/versions/e.py", "revision = next_id()\n");
  expect(() => alembicRevisions(path.join(dir, "backend"))).toThrow("no readable revision");
});

it("reads every migration file of this repository", () => {
  const { revisions, heads } = alembicRevisions(path.resolve(__dirname, "..", "..", "backend"));
  expect(revisions.length).toBeGreaterThan(100);
  // The app database and the step log database.
  expect(heads).toHaveLength(2);
});

it("reads the last migration of T3, and fails when the file has another form", () => {
  put("apps/server/src/persistence/Migrations.ts", 'const migrationEntries = [\n  [1, "First", a],\n  [191, "Last", b],\n  [14, "Other", c],\n];\n');
  expect(engineMigration(dir)).toBe(191);
  put("apps/server/src/persistence/Migrations.ts", "");
  expect(() => engineMigration(dir)).toThrow("no readable migration");
});

it("writes the data of a staged app, and refuses an engine that does not say its database", () => {
  stageBackend();
  writeDatabaseFile(dir);
  expect(JSON.parse(fs.readFileSync(path.join(dir, "database.json"), "utf8"))).toMatchObject({ engine: null, heads: ["d4", "s1"] });
  put("engine/engine.json", JSON.stringify({ databaseMigration: 191 }));
  writeDatabaseFile(dir);
  expect(manifestDatabase(dir)).toEqual({ engine: 191, revisions: ["a1", "b2", "c3", "d4", "s1"] });
  put("engine/engine.json", "{}");
  expect(() => writeDatabaseFile(dir)).toThrow("build the chat engine again");
});

it("writes one manifest for each Windows and Linux file, with its digest and its key in the bucket", () => {
  const database = { engine: 191, revisions: ["a1"] };
  for (const suffix of Object.values(FEED_PACKAGES)) put(`dist/Skynet-1.3.0-${suffix}`, suffix);
  const files = writeFeedManifests({ version: "1.3.0", dist: path.join(dir, "dist"), database, key: null, now: new Date("2027-01-01T00:00:00Z") });
  expect(files.map((file) => path.basename(file))).toEqual(["latest-win32-x64.json", "latest-linux-appimage-x64.json", "latest-linux-deb-x64.json"]);
  expect(JSON.parse(fs.readFileSync(files[1], "utf8"))).toEqual({
    version: "1.3.0",
    key: "linux-appimage/x64/Skynet-1.3.0-linux-x86_64.AppImage",
    notes: "",
    pub_date: "2027-01-01T00:00:00.000Z",
    sha512: createHash("sha512").update("linux-x86_64.AppImage").digest("base64"),
    database: { engine: 191, revisions: ["a1"] },
  });
  fs.rmSync(path.join(dir, "dist", "Skynet-1.3.0-win-x64.exe"));
  expect(() => writeFeedManifests({ version: "1.3.0", dist: path.join(dir, "dist"), database, key: null })).toThrow("ENOENT");
});

it("the release command says how to use it", () => {
  const script = path.resolve(__dirname, "..", "scripts", "release-feed.mjs");
  for (const args of [[], ["1.3.0"], ["1.3.0", dir], ["1.3.0", dir, ""], ["1.3.0", dir, "null"]])
    expect(() => execFileSync(process.execPath, [script, ...args], { stdio: "pipe" }), args.join(" ")).toThrow("usage");
});
