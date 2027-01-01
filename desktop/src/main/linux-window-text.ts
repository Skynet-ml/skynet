/** Reads the text and the elements of a window through the accessibility bus of Linux (AT-SPI), as T3 Code does (MIT, snapShot.ts). */
import { sessionBus } from "dbus-next";
import type { LinuxWindow } from "./capture-linux-session";
import { BusConnection } from "./linux-session";
import { MAX_CHARS, MAX_DEPTH, MAX_ELEMENTS, parseWindowText, READ_MS, type WindowPlace, type WindowText } from "./window-text";

const CALL_MS = 1_000;
const ACCESSIBLE = "org.a11y.atspi.Accessible";
const ROOT = "/org/a11y/atspi/accessible/root";
const NULL_PATH = "/org/a11y/atspi/null";
/** The number of the role of a password field. */
const PASSWORD = 40;
/** The bit of the window that has the keyboard. */
const ACTIVE = 1 << 1;
/** A desktop rounds the size of a window. */
const NEAR = 2;
/** Command line programs turn this sign in the title of their window while they work. */
const SPINNER = /^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏](?:\s+|$)/u;
const ROLES: Record<string, string> = { label: "static_text", panel: "group", filler: "group", push_button: "button", entry: "text_field" };

type Bounds = LinuxWindow["bounds"];
type Reference = [name: string, path: string];

interface RawNode {
  role: string;
  title: string;
  value: string;
  description: string;
  frame: string;
  children: RawNode[];
}

const plainTitle = (title: string) => title.trim().replace(SPINNER, "").trim();
const sameSize = (one: Bounds, other: Bounds) => Math.abs(one.width - other.width) <= NEAR && Math.abs(one.height - other.height) <= NEAR;
const samePlace = (one: Bounds, other: Bounds) => Math.abs(one.x - other.x) <= NEAR && Math.abs(one.y - other.y) <= NEAR;
const clean = (value: unknown) => (typeof value === "string" ? value.replace(/[ \t]+/g, " ").trim() : "");
const frameOf = ({ x, y, width, height }: Bounds) => `x:${x} y:${y} w:${width} h:${height}`;

/** The questions to one element. */
class Accessible {
  constructor(private readonly connection: BusConnection, readonly reference: Reference) {}

  private ask(iface: string, member: string, signature = "", body: unknown[] = []): Promise<unknown[]> {
    const [destination, path] = this.reference;
    return this.connection.call({ destination, path, interface: iface, member, ...(signature && { signature, body }) }, CALL_MS);
  }

  private async property(iface: string, name: string): Promise<unknown> {
    const [variant] = await this.ask("org.freedesktop.DBus.Properties", "Get", "ss", [iface, name]);
    return (variant as { value: unknown }).value;
  }

  async children(): Promise<Accessible[]> {
    const [references] = await this.ask(ACCESSIBLE, "GetChildren");
    return (references as Reference[]).filter(([, path]) => path !== NULL_PATH).map((reference) => new Accessible(this.connection, reference));
  }

  async title(): Promise<string> {
    return clean(await this.property(ACCESSIBLE, "Name").catch(() => ""));
  }

  async bounds(): Promise<Bounds | null> {
    // 0 asks for the place on the screen.
    const [extents] = await this.ask("org.a11y.atspi.Component", "GetExtents", "u", [0]).catch(() => [null]);
    if (!extents) return null;
    const [x, y, width, height] = extents as [number, number, number, number];
    return { x, y, width, height };
  }

  async active(): Promise<boolean> {
    const [states] = await this.ask(ACCESSIBLE, "GetState").catch(() => [[]]);
    return (((states as number[])[0] ?? 0) & ACTIVE) !== 0;
  }

  /** The role, or null for a password field, which nothing may read. */
  async role(): Promise<string | null> {
    const [[number], [name]] = await Promise.all([this.ask(ACCESSIBLE, "GetRole"), this.ask(ACCESSIBLE, "GetRoleName")]);
    const role = clean(name).toLowerCase();
    if (number === PASSWORD || role === "password text") return null;
    const key = role.replaceAll(" ", "_");
    return ROLES[key] ?? key;
  }

  /** What the element holds: its text, or else its number. */
  async value(): Promise<string> {
    const count = Number(await this.property("org.a11y.atspi.Text", "CharacterCount").catch(() => 0));
    if (count > 0) return clean((await this.ask("org.a11y.atspi.Text", "GetText", "ii", [0, Math.min(count, MAX_CHARS)]).catch(() => [""]))[0]);
    const number = await this.property("org.a11y.atspi.Value", "CurrentValue").catch(() => null);
    return typeof number === "number" ? String(number) : "";
  }

  async description(): Promise<string> {
    return clean(await this.property(ACCESSIBLE, "Description").catch(() => ""));
  }
}

/** The programs that can own the window: the one with its process, or all when the desktop gives another number, as for Flatpak. */
async function programsOf(connection: BusConnection, pid: number): Promise<{ programs: Accessible[]; exact: boolean }> {
  const all = await new Accessible(connection, ["org.a11y.atspi.Registry", ROOT]).children();
  const owners = await Promise.all(
    all.map(({ reference: [name] }) =>
      connection
        .call({ destination: "org.freedesktop.DBus", path: "/org/freedesktop/DBus", interface: "org.freedesktop.DBus", member: "GetConnectionUnixProcessID", signature: "s", body: [name] }, CALL_MS)
        .then(([owner]) => owner === pid, () => false),
    ),
  );
  const own = all.filter((_, index) => owners[index]);
  return own.length ? { programs: own, exact: true } : { programs: all, exact: false };
}

/** The window of the picture in the accessibility tree. Null when more than one fits: the text of another window must not go to the chat. */
async function findWindow(connection: BusConnection, window: LinuxWindow): Promise<{ element: Accessible; bounds: Bounds } | null> {
  const { programs, exact } = await programsOf(connection, window.pid);
  const title = plainTitle(window.title);
  if (!title && !exact) return null;
  const elements = (await Promise.all(programs.map((program) => program.children().catch(() => [])))).flat();
  const described = await Promise.all(elements.map(async (element) => ({ element, title: plainTitle(await element.title()), bounds: await element.bounds() })));
  const fits = described.flatMap((one) =>
    one.bounds && one.title === title && [window.bounds, window.clientBounds].some((size) => size && sameSize(one.bounds!, size)) ? [{ element: one.element, bounds: one.bounds }] : [],
  );
  if (fits.length < 2) return fits[0] ?? null;
  if (!title) return null;
  const active = await Promise.all(fits.map(({ element }) => element.active()));
  const front = fits.filter((_, index) => active[index]);
  return front.length === 1 ? front[0]! : null;
}

/** Read the elements until a limit. The children of one element are read at the same time, and stay in their order. */
async function readElements(start: Accessible, until: number): Promise<{ root: RawNode | null; truncated: boolean; moved: boolean }> {
  let origin: Bounds | null = null;
  let moved = false;
  let seen = 0;
  let length = 0;
  let truncated = false;
  const visit = async (element: Accessible, depth: number): Promise<RawNode | null> => {
    if (++seen > MAX_ELEMENTS || Date.now() > until || length > MAX_CHARS) {
      truncated = true;
      return null;
    }
    // The role comes first, alone: a password field gives nothing else. Without a role it could be one.
    const role = await element.role().catch(() => null);
    if (role === null) return null;
    const [title, value, description, bounds, children] = await Promise.all([element.title(), element.value(), element.description(), element.bounds(), element.children().catch(() => [])]);
    length += title.length + value.length + description.length;
    if (depth === 1) origin = bounds;
    if (origin && bounds && !samePlace(origin, bounds)) moved = true;
    if (depth >= MAX_DEPTH && children.length) truncated = true;
    const read = depth < MAX_DEPTH ? await Promise.all(children.map((child) => visit(child, depth + 1))) : [];
    return { role, title, value, description, frame: bounds ? frameOf(bounds) : "", children: read.filter((child) => child !== null) };
  };
  const root = await visit(start, 1);
  return { root, truncated, moved };
}

function withoutPlaces(node: RawNode): void {
  node.frame = "";
  node.children.forEach(withoutPlaces);
}

/** What the window says. Null without text, or when it is not certain which window it is. */
export async function readLinuxWindowText(window: LinuxWindow, place: WindowPlace): Promise<WindowText | null> {
  const until = Date.now() + READ_MS;
  const session = new BusConnection();
  let address: string;
  try {
    [address] = (await session.call({ destination: "org.a11y.Bus", path: "/org/a11y/bus", interface: "org.a11y.Bus", member: "GetAddress" }, CALL_MS)) as [string];
  } finally {
    session.close();
  }
  const connection = new BusConnection(sessionBus({ busAddress: address }));
  try {
    const found = await findWindow(connection, window);
    if (!found) return null;
    const { root, truncated, moved } = await readElements(found.element, until);
    // Many Wayland programs say that each element is at the corner of the screen, so a place counts only when the window itself is right.
    const placed = window.placeKnown && moved && [window.bounds, window.clientBounds].some((bounds) => bounds && samePlace(found.bounds, bounds));
    if (root && !placed) withoutPlaces(root);
    return parseWindowText(JSON.stringify({ root, truncated }), place);
  } finally {
    connection.close();
  }
}
