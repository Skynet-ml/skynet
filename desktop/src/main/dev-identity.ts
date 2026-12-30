/** Gives a development copy its own name, so it can run beside another copy of the app. */
export const DEV_NAME_ENV = "SKYNET_DESKTOP_DEV_NAME";
export const PORT_BASE_ENV = "SKYNET_DESKTOP_PORT_BASE";

const DEFAULT_PORT_BASE = 48200;

export interface DevIdentity {
  /** The short name: part of the Postgres container, volume and database names and of the URL scheme. */
  name: string;
  /** The app name. The data folder and the single-instance lock follow it. */
  appName: string;
  /** The first port. The app uses the 57 ports from here in place of 48100-48156. */
  portBase: number;
}

/**
 * Read the identity of this copy, or null for a normal app. A packaged app
 * always gives null, so a variable in the user's shell cannot move real data.
 * scripts/bundle-resources.mjs checks the name with the same rule.
 */
export function devIdentity(env: NodeJS.ProcessEnv, packaged: boolean): DevIdentity | null {
  const name = env[DEV_NAME_ENV];
  if (packaged || !name) return null;
  if (!/^[a-z][a-z0-9]{0,11}$/.test(name) || name === "staging") {
    throw new Error(`${DEV_NAME_ENV} must be 1 to 12 lowercase letters and digits, start with a letter, and not be "staging": ${name}`);
  }
  const portBase = Number(env[PORT_BASE_ENV] || DEFAULT_PORT_BASE);
  // 48100-48156 belong to the normal app.
  if (!Number.isInteger(portBase) || portBase < 1024 || portBase > 65_000 || (portBase > 48_043 && portBase < 48_157)) {
    throw new Error(`${PORT_BASE_ENV} must be a port from 1024 to 65000 whose 57 ports do not touch 48100-48156: ${env[PORT_BASE_ENV]}`);
  }
  return { name, appName: `Skynet ${name}`, portBase };
}
