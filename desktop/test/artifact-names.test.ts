import fs from "node:fs";
import path from "node:path";
import { expect, it } from "vitest";

it("gives the files of all platforms one name pattern (README.md, Releases)", () => {
  const config = fs.readFileSync(path.join(__dirname, "..", "electron-builder.yml"), "utf8");
  // An indented artifactName would be a different name for one platform.
  expect(config.match(/^.*artifactName:.*$/gm)).toEqual(["artifactName: ${productName}-${version}-${os}-${arch}.${ext}"]);
});
