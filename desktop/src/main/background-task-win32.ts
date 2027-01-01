import { execFile } from "node:child_process";
import { systemProgram } from "./platform";

/** `schtasks /Query /HRESULT` exits with this when the task is not registered. */
const NOT_FOUND = 0x80070002;
const TIMEOUT_MS = 15_000;

const escapeXml = (text: string): string => text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");

/** The Task Scheduler job that starts a program hidden when the user signs in. */
export function logonTask(job: { execPath: string; flag: string; homeDir: string; userId: string; name: string }): string {
  const userId = escapeXml(job.userId);
  return [
    `<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">`,
    `  <RegistrationInfo>`,
    `    <Description>${escapeXml(job.name)}</Description>`,
    `  </RegistrationInfo>`,
    `  <Triggers>`,
    `    <LogonTrigger>`,
    `      <UserId>${userId}</UserId>`,
    `    </LogonTrigger>`,
    `  </Triggers>`,
    `  <Principals>`,
    `    <Principal id="Author">`,
    `      <UserId>${userId}</UserId>`,
    `      <LogonType>InteractiveToken</LogonType>`,
    `      <RunLevel>LeastPrivilege</RunLevel>`,
    `    </Principal>`,
    `  </Principals>`,
    `  <Settings>`,
    `    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>`,
    `    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>`,
    `    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>`,
    `    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>`,
    // The default priority of a task is below normal.
    `    <Priority>5</Priority>`,
    // A crash starts it again. An exit with 0 does not: that is an update or a real quit.
    `    <RestartOnFailure>`,
    `      <Interval>PT1M</Interval>`,
    `      <Count>255</Count>`,
    `    </RestartOnFailure>`,
    `  </Settings>`,
    `  <Actions Context="Author">`,
    `    <Exec>`,
    `      <Command>${escapeXml(job.execPath)}</Command>`,
    `      <Arguments>${job.flag}</Arguments>`,
    `      <WorkingDirectory>${escapeXml(job.homeDir)}</WorkingDirectory>`,
    `    </Exec>`,
    `  </Actions>`,
    `</Task>`,
    ``,
  ].join("\n");
}

/** schtasks reads other XML in the code page of the system, but UTF-16 with this mark as written. */
export const encodeTask = (text: string): Buffer => Buffer.from(`\uFEFF${text}`, "utf16le");

/** All users of a computer share one list of tasks, so the name has the user in it. */
export const taskName = (appId: string, userId: string): string => `${appId}.background-${userId.replace(/[\\/:*?"<>|]/g, "-")}`;

function schtasks(args: string[]): Promise<{ code: number; stdout: string }> {
  return new Promise((resolve) => {
    execFile(systemProgram("schtasks.exe"), args, { timeout: TIMEOUT_MS, windowsHide: true }, (err, stdout) =>
      resolve({ code: err === null ? 0 : typeof err.code === "number" ? err.code : -1, stdout }),
    );
  });
}

const isMissing = async (name: string): Promise<boolean> => (await schtasks(["/Query", "/TN", name, "/HRESULT"])).code >>> 0 === NOT_FOUND;

/** Whether Windows starts the task at the next sign-in. The user can turn it off in Task Scheduler. */
export async function taskWorks(name: string): Promise<boolean> {
  const { code, stdout } = await schtasks(["/Query", "/TN", name, "/XML"]);
  return code === 0 && !/<Settings>[\s\S]*?<\/Settings>/.exec(stdout)?.[0].includes("<Enabled>false</Enabled>");
}

/** Give the task to Windows, in place of one with the same name. Does not start it. */
export async function registerTask(name: string, file: string): Promise<void> {
  const create = () => schtasks(["/Create", "/XML", file, "/TN", name, "/F"]);
  let { code } = await create();
  // A damaged task reads as missing, and Windows replaces it only after a delete.
  if (code !== 0 && (await isMissing(name)) && (await schtasks(["/Delete", "/TN", name, "/F"])).code === 0) ({ code } = await create());
  if (code !== 0) throw new Error(`Windows did not take the task (schtasks exit ${code})`);
}

export async function removeTask(name: string): Promise<void> {
  const { code } = await schtasks(["/Delete", "/TN", name, "/F"]);
  if (code !== 0 && !(await isMissing(name))) throw new Error(`Windows did not remove the task (schtasks exit ${code})`);
}
