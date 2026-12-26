import { configDefaults, defineConfig } from "vitest/config";

// These test files do not run on Windows. Every other system runs all of them.
// Delete an entry when its file passes on Windows.
const NOT_ON_WINDOWS = [
  // Expects the file mode 0600.
  "test/agent-browser.test.ts",
  // Expects the file modes 0600 and 0700, and starts a script by its #! line.
  "test/agent-computer.test.ts",
  // Starts fake CLIs that are #!/bin/sh scripts, and expects ":" between PATH entries.
  "test/cli-detect.test.ts",
  // Starts a fake `container` CLI that is a #!/bin/sh script.
  "test/container-runtime.test.ts",
  // Expects the file modes 0600 and 0700.
  "test/copy-file.test.ts",
  // Creates symlinks, and expects an executable bit in the file mode.
  "test/folders.test.ts",
  // Starts launchers that are #!/bin/sh scripts, and expects ":" between PATH entries.
  "test/pi.test.ts",
  // Starts a launcher that is a #!/bin/sh script.
  "test/sandbox-runtime.test.ts",
  // Expects the file modes 0600 and 0700.
  "test/secrets.test.ts",
  // Starts /bin/zsh, and expects ":" between PATH entries.
  "test/shell-env.test.ts",
  // Reads a process start time with /bin/ps.
  "test/stack-pids.test.ts",
  // Starts /bin/sh.
  "test/supervisor.test.ts",
];

export default defineConfig({
  test: {
    exclude: process.platform === "win32" ? [...configDefaults.exclude, ...NOT_ON_WINDOWS] : configDefaults.exclude,
  },
});
