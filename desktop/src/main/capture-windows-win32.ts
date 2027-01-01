import { execFile, spawn } from "node:child_process";
import { realWindows, type ScreenWindow, watchHelper, type WindowList } from "./capture-windows";
import { systemProgram } from "./platform";
import { MAX_CHARS, MAX_DEPTH, MAX_ELEMENTS, parseWindowText, READ_MS, type WindowPlace, type WindowText } from "./window-text";

// Windows PowerShell compiles the C# parts itself, so the app needs no native module. Its compiler
// knows C# 5 only. All places are in the real pixels of the screens, as in T3 Code.

/** PowerShell and its compiler start slowly, more so on the first use. */
const START_MS = 15_000;

const WINDOWS_CODE = `
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;
public static class SkynetWindows {
  delegate bool Each(IntPtr window, IntPtr extra);
  [StructLayout(LayoutKind.Sequential)] struct Rect { public int Left, Top, Right, Bottom; }
  [DllImport("user32.dll")] static extern bool EnumWindows(Each each, IntPtr extra);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern IntPtr GetShellWindow();
  [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr window, int index);
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window, out Rect rect);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr window, StringBuilder text, int length);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
  [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr window, int attribute, out Rect value, int size);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr window, int attribute, out int value, int size);
  static string AppName(uint pid) {
    try {
      using (Process process = Process.GetProcessById((int)pid)) {
        try {
          string name = process.MainModule.FileVersionInfo.FileDescription;
          if (!String.IsNullOrWhiteSpace(name)) return name.Trim();
        } catch (Exception) { }
        return process.ProcessName;
      }
    } catch (Exception) { return ""; }
  }
  public static string List() {
    SetThreadDpiAwarenessContext(new IntPtr(-4));
    IntPtr front = GetForegroundWindow();
    IntPtr shell = GetShellWindow();
    uint frontPid;
    GetWindowThreadProcessId(front, out frontPid);
    List<object> windows = new List<object>();
    Dictionary<uint, string> names = new Dictionary<uint, string>();
    EnumWindows(delegate(IntPtr window, IntPtr extra) {
      if (window == shell || !IsWindowVisible(window) || IsIconic(window)) return true;
      if ((GetWindowLong(window, -20) & 0x80) != 0) return true;
      int cloaked;
      if (DwmGetWindowAttribute(window, 14, out cloaked, 4) == 0 && cloaked != 0) return true;
      Rect rect;
      if (DwmGetWindowAttribute(window, 9, out rect, 16) != 0 && !GetWindowRect(window, out rect)) return true;
      int width = rect.Right - rect.Left;
      int height = rect.Bottom - rect.Top;
      if (width < 40 || height < 40) return true;
      uint pid;
      GetWindowThreadProcessId(window, out pid);
      if (!names.ContainsKey(pid)) names[pid] = AppName(pid);
      StringBuilder title = new StringBuilder(1024);
      GetWindowText(window, title, title.Capacity);
      Dictionary<string, object> bounds = new Dictionary<string, object>();
      bounds["x"] = rect.Left; bounds["y"] = rect.Top; bounds["width"] = width; bounds["height"] = height;
      Dictionary<string, object> item = new Dictionary<string, object>();
      item["id"] = window.ToInt64(); item["pid"] = pid; item["app"] = names[pid]; item["title"] = title.ToString(); item["bounds"] = bounds;
      if (window == front) windows.Insert(0, item); else windows.Add(item);
      return true;
    }, IntPtr.Zero);
    Dictionary<string, object> answer = new Dictionary<string, object>();
    answer["front"] = frontPid; answer["windows"] = windows;
    JavaScriptSerializer json = new JavaScriptSerializer();
    json.MaxJsonLength = Int32.MaxValue;
    return json.Serialize(answer);
  }
}`;

// As T3 Code does it (MIT, GlobalShiftShortcutWorker.ts): a key typed since both keys were up means
// normal typing, not the shortcut. Raw Input keeps each key event in a queue, so a key between two
// looks at the Shift keys also counts. The code asks only whether a key went down. It never stores
// or reports which one. The app holds the input open, so its end, also after a crash, ends the helper.
const BOTH_SHIFTS_CODE = `
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Threading;
public static class SkynetShifts {
  [StructLayout(LayoutKind.Sequential)] struct Device { public ushort Page; public ushort Usage; public uint Flags; public IntPtr Target; }
  [StructLayout(LayoutKind.Sequential)] struct Message { public IntPtr Window; public uint Id; public IntPtr WParam; public IntPtr LParam; public uint Time; public int X; public int Y; public uint Private; }
  [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
  [DllImport("user32.dll", EntryPoint = "CreateWindowExW", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr CreateWindowEx(uint exStyle, string className, string title, uint style, int x, int y, int width, int height, IntPtr parent, IntPtr menu, IntPtr instance, IntPtr param);
  [DllImport("user32.dll", SetLastError = true)] static extern bool RegisterRawInputDevices(Device[] devices, uint count, uint size);
  [DllImport("user32.dll", EntryPoint = "PeekMessageW")] static extern bool PeekMessage(out Message message, IntPtr window, uint first, uint last, uint remove);
  [DllImport("user32.dll")] static extern uint GetRawInputData(IntPtr input, uint command, byte[] data, ref uint size, uint headerSize);
  // Shift, Ctrl, Alt and the Windows keys, and the key 0xFF that Windows adds to some of them.
  static readonly HashSet<int> Modifiers = new HashSet<int> { 0x10, 0x11, 0x12, 0xFF, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C };
  static readonly byte[] Input = new byte[64];
  static IntPtr Listen() {
    // A window of the parent HWND_MESSAGE (-3) is never on the screen.
    IntPtr window = CreateWindowEx(0, "STATIC", null, 0, 0, 0, 0, 0, new IntPtr(-3), IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
    if (window == IntPtr.Zero) throw new Exception("CreateWindowEx failed");
    // The keyboard (page 1, usage 6), also while another app is in front (RIDEV_INPUTSINK).
    Device[] keyboard = new Device[] { new Device { Page = 1, Usage = 6, Flags = 0x100, Target = window } };
    if (!RegisterRawInputDevices(keyboard, 1, (uint)Marshal.SizeOf(typeof(Device)))) throw new Exception("RegisterRawInputDevices failed");
    return window;
  }
  static bool Typed(IntPtr window) {
    bool typed = false;
    int header = 8 + 2 * IntPtr.Size;
    Message message;
    while (PeekMessage(out message, window, 0xFF, 0xFF, 1)) {
      uint size = (uint)Input.Length;
      uint read = GetRawInputData(message.LParam, 0x10000003, Input, ref size, (uint)header);
      if (read == 0xFFFFFFFF || BitConverter.ToUInt32(Input, 0) != 1) continue;
      bool up = (BitConverter.ToUInt16(Input, header + 2) & 1) != 0;
      if (!up && !Modifiers.Contains(BitConverter.ToUInt16(Input, header + 6))) typed = true;
    }
    Array.Clear(Input, 0, Input.Length);
    return typed;
  }
  public static void Watch() {
    Thread input = new Thread(delegate() {
      while (Console.In.Read() != -1) { }
      Environment.Exit(0);
    });
    input.IsBackground = true;
    input.Start();
    IntPtr window = Listen();
    bool active = false;
    bool typed = false;
    Console.Error.WriteLine("ready");
    while (true) {
      if (Typed(window)) typed = true;
      bool left = (GetAsyncKeyState(0xA0) & 0x8000) != 0;
      bool right = (GetAsyncKeyState(0xA1) & 0x8000) != 0;
      bool pressed = left && right;
      if (pressed && !active && !typed) Console.Error.WriteLine("trigger");
      active = pressed;
      if (!left && !right) typed = false;
      Thread.Sleep(50);
    }
  }
}`;

// The same answer as the script for macOS, so one function reads both. A password field is
// skipped with everything in it.
const TEXT_CODE = `
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Automation;
public static class SkynetText {
  [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
  class Step { public AutomationElement Element; public List<object> Siblings; public int Depth; }
  static string Clean(string text) {
    if (text == null) return "";
    if (text.Length > ${MAX_CHARS}) text = text.Substring(0, ${MAX_CHARS});
    return Regex.Replace(text, "[ \\\\t]+", " ").Trim();
  }
  static string Value(AutomationElement element) {
    object pattern;
    if (element.TryGetCurrentPattern(ValuePattern.Pattern, out pattern)) return Clean(((ValuePattern)pattern).Current.Value);
    if (element.TryGetCurrentPattern(TextPattern.Pattern, out pattern)) return Clean(((TextPattern)pattern).DocumentRange.GetText(${MAX_CHARS}));
    return "";
  }
  static string Place(Rect rect) {
    if (rect.IsEmpty) return "";
    return String.Format(CultureInfo.InvariantCulture, "x:{0} y:{1} w:{2} h:{3}", rect.X, rect.Y, rect.Width, rect.Height);
  }
  public static string Read(long window) {
    SetThreadDpiAwarenessContext(new IntPtr(-4));
    Stopwatch clock = Stopwatch.StartNew();
    object root = null;
    int length = 0;
    int seen = 0;
    bool truncated = false;
    Stack<Step> stack = new Stack<Step>();
    stack.Push(new Step { Element = AutomationElement.FromHandle(new IntPtr(window)), Siblings = null, Depth = 1 });
    while (stack.Count > 0) {
      if (++seen > ${MAX_ELEMENTS} || clock.ElapsedMilliseconds > ${READ_MS} || length > ${MAX_CHARS}) { truncated = true; break; }
      Step step = stack.Pop();
      try {
        AutomationElement.AutomationElementInformation about = step.Element.Current;
        if (about.IsPassword) continue;
        string title = Clean(about.Name);
        string value = Value(step.Element);
        string description = Clean(about.HelpText);
        List<object> children = new List<object>();
        Dictionary<string, object> node = new Dictionary<string, object>();
        node["role"] = about.ControlType.ProgrammaticName.Replace("ControlType.", "");
        node["title"] = title; node["value"] = value; node["description"] = description;
        node["frame"] = Place(about.BoundingRectangle); node["children"] = children;
        length += title.Length + value.Length + description.Length;
        if (step.Siblings == null) root = node; else step.Siblings.Add(node);
        List<AutomationElement> next = new List<AutomationElement>();
        AutomationElement child = TreeWalker.ControlViewWalker.GetFirstChild(step.Element);
        while (child != null && next.Count <= ${MAX_ELEMENTS} && clock.ElapsedMilliseconds <= ${READ_MS}) {
          next.Add(child);
          child = TreeWalker.ControlViewWalker.GetNextSibling(child);
        }
        if (child != null) truncated = true;
        if (step.Depth >= ${MAX_DEPTH}) { if (next.Count > 0) truncated = true; continue; }
        for (int i = next.Count - 1; i >= 0; i--) stack.Push(new Step { Element = next[i], Siblings = children, Depth = step.Depth + 1 });
      } catch (Exception) { truncated = true; }
    }
    Dictionary<string, object> answer = new Dictionary<string, object>();
    answer["root"] = root; answer["truncated"] = truncated;
    JavaScriptSerializer json = new JavaScriptSerializer();
    json.MaxJsonLength = Int32.MaxValue;
    json.RecursionLimit = ${MAX_DEPTH * 3};
    return json.Serialize(answer);
  }
}`;

/** The PowerShell arguments that compile the code and run one call of it. */
export function powershellArgs(code: string, assemblies: string[], call: string): string[] {
  const script = [
    "$ErrorActionPreference = 'Stop'",
    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false",
    // Without -IgnoreWarnings, PowerShell takes each compiler warning as an error.
    `Add-Type -IgnoreWarnings -TypeDefinition '${code.replaceAll("'", "''")}'${assemblies.length ? ` -ReferencedAssemblies ${assemblies.join(",")}` : ""}`,
    call,
  ].join("; ");
  return ["-NoProfile", "-NonInteractive", "-Command", script];
}

const powershell = () => systemProgram("WindowsPowerShell", "v1.0", "powershell.exe");

function run(args: string[], timeout: number): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(powershell(), args, { encoding: "utf8", timeout, windowsHide: true, maxBuffer: 16 * 1024 * 1024 }, (err, stdout) =>
      // The error of execFile holds the whole script, so it does not go on.
      err ? reject(new Error("Windows gave no answer about its windows")) : resolve(stdout.trim()),
    );
  });
}

/** The windows on the screens, the one in front first. */
export async function listScreenWindows(): Promise<WindowList> {
  const args = powershellArgs(WINDOWS_CODE, ["System.Web.Extensions"], "[SkynetWindows]::List()");
  return realWindows(JSON.parse(await run(args, START_MS)) as WindowList);
}

/** What a window says, with the places of its elements. Null without text. */
export async function readWindowText({ id }: Pick<ScreenWindow, "id">, place?: WindowPlace): Promise<WindowText | null> {
  const assemblies = ["System.Web.Extensions", "UIAutomationClient", "UIAutomationTypes", "WindowsBase"];
  return parseWindowText(await run(powershellArgs(TEXT_CODE, assemblies, `[SkynetText]::Read(${Math.trunc(id)})`), START_MS + READ_MS), place);
}

/** Electron has no shortcut of two Shift keys, so a small helper watches them. Resolves to its stop. */
export function watchBothShifts(onTrigger: () => void, onLost: () => void): Promise<() => void> {
  const child = spawn(powershell(), powershellArgs(BOTH_SHIFTS_CODE, [], "[SkynetShifts]::Watch()"), { stdio: ["pipe", "ignore", "pipe"], windowsHide: true });
  return watchHelper(child, START_MS, onTrigger, onLost);
}
