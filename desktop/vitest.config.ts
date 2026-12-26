import { configDefaults, defineConfig } from "vitest/config";

// These test files do not run on Windows. Every other system runs all of them.
// Each comment names what the tests in the file need from macOS or Linux.
// Delete an entry when its file passes on Windows.
const NOT_ON_WINDOWS = [
  // Only the control file test needs it: it expects the file mode 0600. The list is per file, so the other tests stop too.
  "test/agent-browser.test.ts",
  // Five tests need it: they expect the file modes 0600 and 0700, expect "/" in the driver path,
  // or start a script by its #! line that listens on a Unix socket. The list is per file, so the other tests stop too.
  "test/agent-computer.test.ts",
  // Starts fake CLIs that are #!/bin/sh scripts, expects ":" between PATH entries,
  // and expects that a file without the executable bit is not a CLI.
  "test/cli-detect.test.ts",
  // Starts fake `container` and `docker` CLIs that are #!/bin/sh scripts, expects the file mode 0600,
  // and expects "/" in the Postgres socket path.
  "test/container-runtime.test.ts",
  // Expects the file modes 0600 and 0700, creates symlinks, and expects a file URL without a drive letter.
  "test/copy-file.test.ts",
  // Creates symlinks, and expects an executable bit in the file mode.
  "test/folders.test.ts",
  // Starts launchers that are #!/bin/sh scripts, starts /bin/sh, expects ":" between PATH entries,
  // and expects EACCES and a "/" path for a file with the mode 0000.
  "test/pi.test.ts",
  // Starts a launcher that is a #!/bin/sh script.
  "test/sandbox-runtime.test.ts",
  // Expects the file modes 0600 and 0700. The app also syncs a folder there, which Windows refuses with EPERM.
  "test/secrets.test.ts",
  // Starts /bin/zsh, and expects ":" between PATH entries.
  "test/shell-env.test.ts",
  // Reads a process start time with /bin/ps.
  "test/stack-pids.test.ts",
  // Starts /bin/sh, and expects that the end of a process stops its process group.
  "test/supervisor.test.ts",
];

export default defineConfig({
  test: {
    exclude: process.platform === "win32" ? [...configDefaults.exclude, ...NOT_ON_WINDOWS] : configDefaults.exclude,
  },
});
