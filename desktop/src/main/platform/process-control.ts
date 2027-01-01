import { execFile, execFileSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import { promisify } from "node:util";
import { isLinux, isWindows, systemProgram, type Platform } from "./index";

const run = promisify(execFile);

/**
 * Spawn options of a child that `killTree` can stop with its children: its own
 * process group, or on Windows no console window. Windows has no such groups.
 */
export function startOptions(platform: Platform = process.platform): { detached: boolean; windowsHide?: boolean } {
  return isWindows(platform) ? { detached: false, windowsHide: true } : { detached: true };
}

/**
 * Send a signal to a child and its children. Throws when that fails. On Windows
 * every signal ends the tree at once, and the call must come while `pid` still
 * runs: Windows finds the children only through it, and then gives the number
 * to another program.
 */
export function killTree(pid: number, signal: NodeJS.Signals, platform: Platform = process.platform): void {
  if (!isWindows(platform)) {
    process.kill(-pid, signal);
    return;
  }
  execFileSync(systemProgram("taskkill.exe"), ["/PID", String(pid), "/T", "/F"], {
    stdio: "ignore",
    timeout: 10_000,
    windowsHide: true,
  });
}

/**
 * The start time of a process as text, or null when no such process exists. Only
 * compare it with an earlier value. PowerShell can need seconds, so it must not
 * block the app window. `proc` is another folder only in tests.
 */
export async function startTimeOf(pid: number, platform: Platform = process.platform, proc = "/proc"): Promise<string | null> {
  try {
    if (isLinux(platform)) {
      // `ps` adds the boot time, which moves when the system clock is set. The ticks since the boot do not move.
      const stat = await readFile(`${proc}/${pid}/stat`, "utf8");
      const ticks = stat.slice(stat.lastIndexOf(")") + 2).split(" ")[19];
      const boot = (await readFile(`${proc}/sys/kernel/random/boot_id`, "utf8")).trim();
      return ticks && boot ? `${boot} ${ticks}` : null;
    }
    const { stdout } = isWindows(platform)
      ? await run(
          systemProgram("WindowsPowerShell", "v1.0", "powershell.exe"),
          ["-NoProfile", "-NonInteractive", "-Command", `(Get-Process -Id ${pid} -ErrorAction Stop).StartTime.ToUniversalTime().Ticks`],
          { encoding: "utf8", timeout: 15_000, windowsHide: true },
        )
      : await run("/bin/ps", ["-o", "lstart=", "-p", String(pid)], {
          encoding: "utf8",
          timeout: 5_000,
          env: { ...process.env, LC_ALL: "C" },
        });
    return stdout.trim() || null;
  } catch {
    return null;
  }
}

// Windows has no signal that a program without a console can catch, so a closed
// stdin is the stop request. It also arrives when the app crashes. The script
// then gets the call of its SIGTERM handler, as on a Mac. Without a handler it
// ends at once: a normal exit would wait for its worker threads.
//
// The script's own children get an empty stdin: a program that starts with a
// pipe that another thread reads can hang on Windows. The job object ends
// every process that the script leaves behind, however the script ends.
// 9 is JobObjectExtendedLimitInformation, a struct of 144 bytes on 64-bit Windows, with
// LimitFlags at byte 16; 0x2000 is JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.
const STOP_ON_CLOSED_STDIN = `
import _thread, os, runpy, signal, sys, threading
if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_char_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = bytearray(144)
    limits[16:20] = (0x2000).to_bytes(4, 'little')
    if not (job and kernel.SetInformationJobObject(job, 9, bytes(limits), 144)
            and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())
stop = os.dup(0)
empty = os.open(os.devnull, os.O_RDONLY)
os.dup2(empty, 0)
os.close(empty)
def wait():
    while os.read(stop, 1):
        pass
    _thread.interrupt_main(signal.SIGTERM)
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
threading.Thread(target=wait, daemon=True).start()
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
`.trim();

/** The command that runs a Python script so that `ManagedProcess.stop` can ask it to stop. */
export function pythonCommand(script: string, platform: Platform = process.platform): string[] {
  return isWindows(platform) ? ["python", "-c", STOP_ON_CLOSED_STDIN, script] : ["python", script];
}
