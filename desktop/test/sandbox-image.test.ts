import { once } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ensureDockerSandboxImage, ImageMissingError } from "../src/main/sandbox-image";

const REF = "skynet-local-sandbox:abc123";
const digest = (c: string) => `sha256:${c.repeat(64)}`;
const AMD = { reference: REF, digest: digest("a"), imageId: digest("b") };
const ARM = { reference: REF, digest: digest("c"), imageId: digest("d") };

let resources: string;
let engine: string;
let loadedId: string | null;
/** The image id that the next `docker load` gives. */
let nextId: string;
const calls: string[][] = [];

vi.mock("../src/main/supervisor", () => ({
  runCommand: async (_file: string, args: string[], opts: { log?: fs.WriteStream }) => {
    calls.push(args);
    if (args[0] === "version") return engine ? { code: 0, stdout: `${engine}\n`, stderr: "" } : { code: 1, stdout: "", stderr: "Cannot connect to the Docker daemon" };
    if (args[0] === "load") {
      // The log file opens later than this call; the cleanup must not remove its folder first.
      if (opts.log?.pending) await once(opts.log, "open");
      loadedId = nextId;
    }
    if (args[0] === "image") return loadedId ? { code: 0, stdout: `${loadedId}\n`, stderr: "" } : { code: 1, stdout: "", stderr: "No such image" };
    return { code: 0, stdout: "", stderr: "" };
  },
}));

const ensure = () => ensureDockerSandboxImage({ docker: "docker", env: {} }, resources, path.join(resources, "image.log"));
const loads = () => calls.filter((c) => c[0] === "load").map((c) => c[2]);

beforeEach(() => {
  resources = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-image-"));
  for (const [arch, info] of [["amd64", AMD], ["arm64", ARM]] as const) {
    const dir = path.join(resources, "sandbox-image", arch);
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, "image.json"), JSON.stringify(info));
    fs.writeFileSync(path.join(dir, "image.tar"), "tar");
  }
  calls.length = 0;
  engine = "linux/amd64";
  loadedId = null;
  nextId = AMD.imageId;
});

afterEach(() => fs.rmSync(resources, { recursive: true, force: true, maxRetries: 5 }));

describe("ensureDockerSandboxImage", () => {
  it.each([
    ["linux/amd64", "amd64", AMD],
    ["linux/arm64", "arm64", ARM],
  ])("loads the image for a %s engine", async (name, arch, info) => {
    engine = name;
    nextId = info.imageId;
    expect(await ensure()).toBe(info.imageId);
    expect(loads()).toEqual([path.join(resources, "sandbox-image", arch, "image.tar")]);
  });

  it("accepts the manifest digest, which Docker's containerd image store uses as the id", async () => {
    nextId = AMD.digest;
    expect(await ensure()).toBe(AMD.digest);
  });

  it("does not load an image that is there", async () => {
    loadedId = AMD.imageId;
    await ensure();
    expect(loads()).toEqual([]);
  });

  it("replaces another image with the same tag, and fails when the load gives another image", async () => {
    loadedId = digest("e");
    expect(await ensure()).toBe(AMD.imageId);
    loadedId = nextId = digest("e");
    await expect(ensure()).rejects.toThrow(/expected sha256:b/);
  });

  it("refuses an engine that has no image, and an engine that does not answer", async () => {
    engine = "windows/amd64";
    await expect(ensure()).rejects.toThrow(/no sandbox image for a windows\/amd64 Docker engine/);
    engine = "";
    await expect(ensure()).rejects.toThrow(/Cannot connect to the Docker daemon/);
    expect(loads()).toEqual([]);
  });

  it("raises ImageMissingError when the bundle has no image for the engine", async () => {
    fs.rmSync(path.join(resources, "sandbox-image", "amd64"), { recursive: true });
    await expect(ensure()).rejects.toBeInstanceOf(ImageMissingError);
  });
});
