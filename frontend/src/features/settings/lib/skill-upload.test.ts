import assert from "node:assert/strict";
import { test } from "node:test";

import { SKILL_FILES_MAX, SKILL_MB_MAX, skillUpload } from "./skill-upload.ts";

const file = (webkitRelativePath: string, size = 1) => ({
  name: webkitRelativePath.split("/").at(-1)!,
  size,
  webkitRelativePath,
});

void test("a folder keeps its paths and loses only the leftovers", () => {
  const picked = [
    "פריסה/SKILL.md",
    "פריסה/scripts/run.sh",
    "פריסה/.gitignore",
    "פריסה/.DS_Store",
    "פריסה/scripts/.DS_Store",
    "פריסה/.git/config",
    "פריסה/__MACOSX/SKILL.md",
    "פריסה/.GIT/config",
    "פריסה/scripts/__pycache__/run.pyc",
  ].map((path) => file(path));
  const upload = skillUpload(picked);
  assert.ok("files" in upload);
  assert.deepEqual(
    upload.files.map(({ path }) => path),
    ["פריסה/SKILL.md", "פריסה/scripts/run.sh", "פריסה/.gitignore"],
  );
});

void test("a single file is sent under its name", () => {
  const single = { name: "SKILL.md", size: 3, webkitRelativePath: "" };
  assert.deepEqual(skillUpload([single]), { files: [{ path: "SKILL.md", file: single }] });
});

void test("a folder that the server would refuse is not sent", () => {
  const many = (count: number) => Array.from({ length: count }, (_, i) => file(`a/${i}`));
  assert.ok("files" in skillUpload(many(SKILL_FILES_MAX)));
  assert.deepEqual(skillUpload(many(SKILL_FILES_MAX + 1)), {
    refusal: "agent.skill.too_many_files",
    limit: SKILL_FILES_MAX,
  });
  const bytes = SKILL_MB_MAX * 1024 * 1024;
  assert.ok("files" in skillUpload([file("a/SKILL.md", bytes)]));
  assert.deepEqual(skillUpload([file("a/SKILL.md", bytes), file("a/b")]), {
    refusal: "agent.skill.too_large",
    limit: SKILL_MB_MAX,
  });
  // Leftovers do not count.
  assert.ok("files" in skillUpload([file("a/SKILL.md"), file("a/.git/pack", bytes)]));
  assert.deepEqual(skillUpload([file("a/.DS_Store")]), { refusal: "agent.skill.no_skill_file" });
});
