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
  // Starts fake `container` and `docker` CLIs that are #!/bin/sh scripts, expects the file mode 0600,
  // and expects "/" in the Postgres socket path.
  "test/container-runtime.test.ts",
];

export default defineConfig({
  test: {
    exclude: process.platform === "win32" ? [...configDefaults.exclude, ...NOT_ON_WINDOWS] : configDefaults.exclude,
  },
});
