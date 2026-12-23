"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { useCopyToClipboard } from "@/shared/ui/copy-button";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Spinner } from "@/shared/ui/spinner";

import {
  asMessage,
  byModel,
  carriedParts,
  changed,
  joinWritten,
  type Message,
} from "./model-parts";
import { uiText, type UiElement } from "./ui-block";
import { flag, num, startValue, str, withDefaults, type UiValue } from "./ui-registry";
import { BUTTON_SIZE, BUTTON_VARIANT } from "./ui-style";

/**
 * What a ui block's button may do. Only a chat that provides it draws ui blocks.
 *
 * `busy` is true while a reply streams: a send then would stop that reply.
 */
export interface UiActions {
  send: (message: Message) => void;
  busy: boolean;
  /** Names the chat's own sandbox domain for its charts. */
  conversationId?: string | null;
  /** Type a one-line shell command into the chat's Terminal tab: the Run button on a bash fence. Only the Mac app sets it. */
  runCommand?: (command: string) => void;
}

export const UiActionsContext = React.createContext<UiActions | null>(null);

/** The block's fence is still open: a button may hold half its message. */
export const OpenContext = React.createContext(false);

/** One field of a form: its shown label, its element, and a reader for the value it shows. */
interface FormField {
  label: string;
  element: React.RefObject<HTMLElement | null>;
  /** The value, with the places in it that a model wrote. */
  read: () => Message;
}

/** Each mounted field of the form around a control. */
type FormFields = Map<string, React.RefObject<FormField>>;

const FormFieldsContext = React.createContext<FormFields | null>(null);
// The form's closing tag has not streamed in yet, so more fields may come.
const FormOpenContext = React.createContext(false);

/** The count of fields that the form holds, null before it mounts, and how to count again. */
interface FormSize {
  size: number | null;
  recount: () => void;
}

const FormSizeContext = React.createContext<FormSize | null>(null);

/**
 * Hold the fields of one ui form for its submit buttons.
 *
 * Args:
 *   node: The form element; its `closed` flag tells whether more fields may stream in.
 *   children: The form's drawn content.
 */
export function UiFormScope({ node, children }: { node: UiElement; children: React.ReactNode }) {
  const [own] = React.useState<FormFields>(() => new Map());
  // A form inside a form joins the outer one, so the outer buttons send every field shown.
  const outer = React.useContext(FormFieldsContext);
  const outerOpen = React.useContext(FormOpenContext);
  const outerSize = React.useContext(FormSizeContext);
  const [size, setSize] = React.useState<number | null>(null);
  const recount = React.useCallback(() => setSize(own.size), [own]);
  // The fields add themselves in their own effects, which run before this one.
  React.useEffect(recount, [recount]);
  const ownSize = React.useMemo(() => ({ size, recount }), [size, recount]);
  return (
    <FormFieldsContext.Provider value={outer ?? own}>
      <FormOpenContext.Provider value={outerOpen || !node.closed}>
        <FormSizeContext.Provider value={outer ? outerSize : ownSize}>
          {children}
        </FormSizeContext.Provider>
      </FormOpenContext.Provider>
    </FormFieldsContext.Provider>
  );
}

/**
 * Add this control to the form around it, while it is mounted.
 *
 * `read` takes the value from what the control shows, not from React state: the browser
 * cleans a value by its input type, and the form must send only what the user can see.
 */
function useFormField(
  label: string,
  element: React.RefObject<HTMLElement | null>,
  read: () => Message,
) {
  const fields = React.useContext(FormFieldsContext);
  const recount = React.useContext(FormSizeContext)?.recount;
  const id = React.useId();
  const latest = React.useRef<FormField>({ label, element, read });
  React.useEffect(() => {
    latest.current = { label, element, read };
  });
  React.useEffect(() => {
    if (!fields) return;
    fields.set(id, latest);
    recount?.();
    return () => {
      fields.delete(id);
      recount?.();
    };
  }, [fields, id, recount]);
}

/**
 * The message a form button sends: its label, then one "Label: value" line per field.
 *
 * Fields go in page order. A value's own line breaks become indented lines, so typed text
 * cannot add a line that looks like another field.
 */
function formMessage(label: string, fields: FormFields): Message {
  const shown = [...fields.values()].map((field) => field.current);
  shown.sort((a, b) => {
    const [x, y] = [a.element.current, b.element.current];
    // A field with no node yet goes last, so the order stays the same for every pair.
    if (!x || !y) return x ? -1 : y ? 1 : 0;
    return x.compareDocumentPosition(y) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1;
  });
  const lines = shown.map(({ label: name, read }) =>
    joinWritten([
      byModel(name),
      ": ",
      changed(read(), (value) => value.replace(LINE_BREAK, "\n  ")),
    ]),
  );
  return asMessage(joinWritten([byModel(label), ...lines], "\n"));
}

const LINE_BREAK = /\r\n|[\r\n\u2028\u2029\u0085]/g;

// A label draws on one line, so a line break in it could start a fake field line in the message.
const oneLine = (text: string) => text.replace(LINE_BREAK, " ");

/** The label a field shows: one line, or none when it holds only spaces. */
function shownLabel(props: Record<string, UiValue>): string | undefined {
  return oneLine(str(props.label) ?? "").trim() || undefined;
}

/** The name a form message gives a field: its shown label, else a generic word. */
function fieldLabel(props: Record<string, UiValue>): string {
  return shownLabel(props) ?? msg("shared.agent.ui_field");
}

// A field narrower than this could hide its value, which its form still sends.
const FIELD_MIN_WIDTH = "min-w-32";

interface UiOption {
  label: string;
  value: string;
}

// A model that loops could write a very long list; past this the rest drops.
const MAX_OPTIONS = 100;

/**
 * The options of a choice control: strings, numbers, or `{label, value}` objects.
 * Only the first option with a value counts, so the label a form sends is the one shown.
 * An option with a blank label drops: the user could not see what it sends. An empty value
 * drops too: the select's empty placeholder has it.
 */
export function options(value: UiValue | undefined): UiOption[] {
  if (!Array.isArray(value)) return [];
  const out: UiOption[] = [];
  const seen = new Set<string>();
  for (const item of value.slice(0, MAX_OPTIONS)) {
    let option: UiOption | undefined;
    if (typeof item === "string" || typeof item === "number")
      option = { label: String(item), value: String(item) };
    else if (item && typeof item === "object" && !Array.isArray(item)) {
      const label = str(item.label) ?? str(item.value);
      if (label !== undefined) option = { label, value: str(item.value) ?? label };
    }
    if (option && option.value && oneLine(option.label).trim() && !seen.has(option.value)) {
      seen.add(option.value);
      out.push({ ...option, label: oneLine(option.label) });
    }
  }
  return out;
}

/** A labeled field: the label above, the control below. */
function Field({ id, label, children }: { id: string; label?: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      {label && (
        <label htmlFor={id} dir="auto" className="text-sm font-medium">
          {label}
        </label>
      )}
      {children}
    </div>
  );
}

// A long label wraps, so the whole text that the button sends or copies stays in view.
const BUTTON_CLASS = "h-auto min-h-8 py-1.5 max-w-full whitespace-normal break-words text-start";

/** The variant, size and classes of a ui button from its props. */
function buttonLook(props: Record<string, UiValue>) {
  const name = str(props.variant) ?? "";
  const variant =
    str(props.color) === "danger"
      ? "destructive"
      : Object.hasOwn(BUTTON_VARIANT, name)
        ? BUTTON_VARIANT[name as keyof typeof BUTTON_VARIANT]
        : "outline";
  const sizeName = str(props.size) ?? "sm";
  const size = Object.hasOwn(BUTTON_SIZE, sizeName)
    ? BUTTON_SIZE[sizeName as keyof typeof BUTTON_SIZE]
    : "sm";
  const className = cn(
    BUTTON_CLASS,
    flag(props.block) && "w-full",
    flag(props.pill) && "rounded-full",
  );
  return { variant, size, className };
}

/** True when a button's props make it copy its label. */
export function isCopyButton(props: Record<string, UiValue>): boolean {
  return flag(props.copy);
}

/**
 * A button. It sends or copies only what it shows, so model text cannot hide a different
 * payload. Inside a form, it sends its label and each field's label and value. Outside a form,
 * only a copy button draws.
 * A button that the source never closed may hold half its label, also after the reply stops.
 */
export function UiButton({ node }: { node: UiElement }) {
  const actions = React.useContext(UiActionsContext);
  const fields = React.useContext(FormFieldsContext);
  const formOpen = React.useContext(FormOpenContext);
  const formSize = React.useContext(FormSizeContext)?.size;
  const props = withDefaults("button", node.props);
  // A label prop is whole once its tag is read, so only a content label waits for the close.
  const open = React.useContext(OpenContext) || (!node.closed && str(props.label) === undefined);
  const { copied, copy } = useCopyToClipboard();
  const label = oneLine(str(props.label) ?? uiText(node)).trim();
  const look = buttonLook(props);
  const loading = flag(props.loading);
  // A loading button waits for work that a static block never does, so it stays off.
  const off = flag(props.disabled) || loading;
  const spinner = loading ? <Spinner size="xs" /> : null;
  if (isCopyButton(props)) {
    return (
      <Button
        type="button"
        {...look}
        dir="auto"
        disabled={open || off || !label}
        onClick={() => void copy(label)}
      >
        {spinner}
        {copied ? msg("shared.agent.copied") : label}
      </Button>
    );
  }
  // Only a form's button sends; UiBlock drops the others (SKY-1328).
  if (fields === null) return null;
  const send = () => actions?.send(formMessage(label, fields));
  return (
    <Button
      type="button"
      {...look}
      dir="auto"
      // A form with no field drawn would send only the label: a suggestion chip (SKY-1328).
      // The count is known once the form mounts; UiBlock already drops most such buttons.
      disabled={open || off || formOpen || formSize === 0 || !actions || actions.busy || !label}
      onClick={send}
    >
      {spinner}
      {label}
    </Button>
  );
}

// A default that a one-line field surely shows in full at its smallest width: up to six
// printable ASCII characters, as six of the widest still fit. Other scripts have single glyphs
// wider than the field (U+FDFD), so any other default gets a wrapping field.
const SHORT_DEFAULT = /^[\x20-\x7E]{0,6}$/;

/** Grow a text area to its full content, so no text that it sends is out of view. */
function useFitHeight(ref: React.RefObject<HTMLTextAreaElement | null>, value: string) {
  React.useLayoutEffect(() => {
    const el = ref.current;
    if (!el || el.tagName !== "TEXTAREA") return;
    const fit = () => {
      el.style.height = "auto";
      el.style.height = `${el.scrollHeight + el.offsetHeight - el.clientHeight}px`;
    };
    fit();
    // A font that loads later can wrap the text into more lines.
    const fonts = typeof document === "undefined" ? undefined : document.fonts;
    fonts?.addEventListener("loadingdone", fit);
    // A narrower chat wraps the text into more lines too.
    let width = el.clientWidth;
    const observer =
      typeof ResizeObserver === "undefined"
        ? undefined
        : new ResizeObserver(() => {
            if (el.clientWidth === width) return;
            width = el.clientWidth;
            fit();
          });
    observer?.observe(el);
    return () => {
      fonts?.removeEventListener("loadingdone", fit);
      observer?.disconnect();
    };
  }, [ref, value]);
}

/** An input's type: `inputType`, else the shorter `type`. */
function inputType(props: Record<string, UiValue>): string | undefined {
  return str(props.inputType) ?? str(props.type);
}

/** A one-line or multi-line text field. */
export function UiTextField({ node }: { node: UiElement }) {
  const id = React.useId();
  const props = withDefaults(node.tag, node.props);
  // The default is the model's text. Each edit moves its places, so what stays of it is still the model's.
  const [written, setWritten] = React.useState(() => {
    // A text area gives each line end back as "\n".
    const start = (str(startValue(props)) ?? "").replace(/\r\n?/g, "\n");
    // A field shows little, so runs of spaces or blank lines cannot push model text out of view.
    return byModel(
      node.tag === "textarea"
        ? start.replace(/^\s*\n/, "").replace(/\n\s*\n/g, "\n")
        : oneLine(start).replace(/\s+/g, " "),
    );
  });
  const value = written.text;
  // Fixed at mount: a switch while the user types would drop the focus.
  const [wraps] = React.useState(
    () =>
      node.tag === "textarea" ||
      // A date field shows its whole value or clears it, so it keeps its picker.
      (node.tag === "input" && inputType(props) !== "date" && !SHORT_DEFAULT.test(value)),
  );
  const ref = React.useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  useFitHeight(ref, value);
  // A first guess of the rows for the default, before useFitHeight measures it. A line takes a
  // row for about each 40 characters, the width of a narrow field.
  const lines = React.useState(() =>
    value.split("\n").reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / 40)), 0),
  )[0];
  useFormField(fieldLabel(props), ref, () => {
    const text = ref.current?.value ?? "";
    return asMessage({ text, modelParts: carriedParts(written, text) });
  });
  const edit = (text: string) =>
    setWritten((old) => ({ text, modelParts: carriedParts(old, text) }));
  const common = {
    id,
    ref,
    dir: "auto",
    name: str(props.name),
    placeholder: str(props.placeholder),
    "aria-label": shownLabel(props) ? undefined : fieldLabel(props),
    disabled: flag(props.disabled),
    value,
  };
  if (wraps)
    return (
      <Field id={id} label={shownLabel(props)}>
        <Textarea
          {...common}
          rows={Math.max(
            1,
            Math.min(12, Math.max(node.tag === "textarea" ? num(props.rows, 3) : 1, lines)),
          )}
          className={FIELD_MIN_WIDTH}
          onChange={(e) => edit(e.target.value)}
        />
      </Field>
    );
  const type = node.tag === "date-picker" ? "date" : inputType(props);
  return (
    <Field id={id} label={shownLabel(props)}>
      <Input
        {...common}
        type={
          type && ["text", "number", "email", "url", "tel", "date"].includes(type) ? type : "text"
        }
        className={FIELD_MIN_WIDTH}
        min={node.tag === "date-picker" ? str(props.min) : undefined}
        max={node.tag === "date-picker" ? str(props.max) : undefined}
        onChange={(e) => edit(e.target.value)}
      />
    </Field>
  );
}

/** A checkbox with its label beside it. */
export function UiCheckbox({ node }: { node: UiElement }) {
  const id = React.useId();
  const props = withDefaults("checkbox", node.props);
  const [checked, setChecked] = React.useState(() =>
    flag(props.defaultChecked ?? props.checked ?? startValue(props)),
  );
  const label = oneLine(str(props.label) ?? uiText(node));
  const ref = React.useRef<HTMLInputElement>(null);
  useFormField(label.trim() || fieldLabel(props), ref, () =>
    msg(ref.current?.checked ? "shared.agent.ui_yes" : "shared.agent.ui_no"),
  );
  return (
    <div className="flex items-center gap-2">
      <input
        ref={ref}
        id={id}
        type="checkbox"
        name={str(props.name)}
        aria-label={label.trim() ? undefined : fieldLabel(props)}
        checked={checked}
        disabled={flag(props.disabled)}
        onChange={(e) => setChecked(e.target.checked)}
        className="size-4 accent-primary-fill outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
      />
      <label htmlFor={id} dir="auto" className="text-sm">
        {label}
      </label>
    </div>
  );
}

// The longest choice a closed select surely shows in full at its smallest width, in UTF-16
// units: five wide letters still fit.
const MAX_SELECT_LABEL = 5;

/** One choice of a list: radio buttons, a native select, or a segmented control. */
export function UiChoice({ node }: { node: UiElement }) {
  const id = React.useId();
  const props = withDefaults(node.tag, node.props);
  const choices = options(props.options);
  // A default that matches no option shows the empty placeholder, as the form then sends.
  const [value, setValue] = React.useState(() => {
    const start = str(startValue(props));
    return choices.some((choice) => choice.value === start) ? start! : "";
  });
  const shown = choices.find((choice) => choice.value === value)?.label ?? "";
  const ref = React.useRef<HTMLElement>(null);
  useFormField(fieldLabel(props), ref, () => asMessage(byModel(shown)));
  const label = shownLabel(props);
  const disabled = flag(props.disabled);
  if (node.tag === "select")
    return (
      <Field id={id} label={label}>
        <select
          ref={ref as React.RefObject<HTMLSelectElement | null>}
          id={id}
          dir="auto"
          name={str(props.name)}
          aria-label={label ? undefined : fieldLabel(props)}
          value={value}
          disabled={disabled}
          onChange={(e) => setValue(e.target.value)}
          className="h-9 w-full min-w-32 rounded-xl border border-input/90 bg-background/75 px-3 text-sm outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50"
        >
          {/* No placeholder text: in a closed select it would look like a chosen value. */}
          <option value="" disabled />
          {choices.map((choice, i) => (
            <option key={i} value={choice.value}>
              {choice.label}
            </option>
          ))}
        </select>
        {/* A closed select cuts a long choice short, but the form sends all of it. */}
        {shown.length > MAX_SELECT_LABEL && (
          <span aria-hidden dir="auto" className="text-xs break-words text-muted-foreground">
            {shown}
          </span>
        )}
      </Field>
    );
  if (node.tag === "segmented-control")
    return (
      <div className="flex min-w-0 flex-col gap-1.5">
        {label && (
          <span id={id} dir="auto" className="text-sm font-medium">
            {label}
          </span>
        )}
        <div
          ref={ref as React.RefObject<HTMLDivElement | null>}
          role="group"
          aria-labelledby={label ? id : undefined}
          aria-label={label ? undefined : fieldLabel(props)}
          className={cn(
            "inline-flex max-w-full flex-wrap gap-0.5 rounded-lg bg-muted p-0.5",
            flag(props.block) ? "w-full *:flex-1" : "w-fit",
          )}
        >
          {choices.map((choice, i) => (
            <button
              key={i}
              type="button"
              aria-pressed={choice.value === value}
              disabled={disabled}
              dir="auto"
              onClick={() => setValue(choice.value)}
              className={cn(
                "rounded-md px-3 py-1 text-sm transition-colors outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50",
                choice.value === value
                  ? "bg-background font-medium shadow-sm"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {choice.label}
            </button>
          ))}
        </div>
      </div>
    );
  return (
    <fieldset
      ref={ref as React.RefObject<HTMLFieldSetElement | null>}
      aria-label={label ? undefined : fieldLabel(props)}
      disabled={disabled}
      className={cn(
        "flex min-w-0 gap-1.5",
        str(props.direction) === "row" ? "flex-row flex-wrap gap-x-4" : "flex-col",
      )}
    >
      {label && (
        <legend dir="auto" className="mb-1.5 w-full text-sm font-medium">
          {label}
        </legend>
      )}
      {choices.map((choice, i) => (
        <label key={i} dir="auto" className="flex items-center gap-2 text-sm">
          <input
            type="radio"
            name={`${id}-radio`}
            value={choice.value}
            checked={choice.value === value}
            onChange={() => setValue(choice.value)}
            className="size-4 accent-primary-fill outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
          />
          {choice.label}
        </label>
      ))}
    </fieldset>
  );
}

/** The count of digits after the decimal point in `value`, also when it prints as "1e-7". */
function decimals(value: number): number {
  const [digits = "", exponent = "0"] = String(value).split("e");
  return Math.max(0, (digits.split(".")[1] ?? "").length - Number(exponent));
}

/** A range slider that shows its value. */
export function UiSlider({ node }: { node: UiElement }) {
  const id = React.useId();
  const props = withDefaults("slider", node.props);
  const min = num(props.min, 0);
  const max = Math.max(min, num(props.max, 100));
  const step = num(props.step, 1) > 0 ? num(props.step, 1) : 1;
  // The browser moves a value onto the nearest step, so the shown number must move with it.
  const [value, setValue] = React.useState(() => {
    // toFixed takes up to 100 places; fewer would move the start off the step grid.
    const places = Math.min(100, Math.max(decimals(step), decimals(min)));
    const start = Math.min(max, Math.max(min, num(startValue(props), min)));
    // Round before the compare: 0 + 7 * 0.1 is 0.7000000000000001, which is above a max of 0.7.
    const at = (steps: number) => Number((min + steps * step).toFixed(places));
    let steps = Math.round((start - min) / step);
    if (at(steps) > max) steps -= 1;
    return Math.min(max, Math.max(min, at(steps)));
  });
  const ref = React.useRef<HTMLInputElement>(null);
  useFormField(fieldLabel(props), ref, () => ref.current?.value ?? String(value));
  return (
    <Field id={id} label={shownLabel(props)}>
      <div className="flex items-center gap-3">
        <input
          ref={ref}
          id={id}
          type="range"
          name={str(props.name)}
          aria-label={shownLabel(props) ? undefined : fieldLabel(props)}
          min={min}
          max={max}
          step={step}
          value={value}
          disabled={flag(props.disabled)}
          onChange={(e) => setValue(Number(e.target.value))}
          className="min-w-0 flex-1 accent-primary-fill outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
        />
        <output htmlFor={id} className="min-w-8 text-end text-sm tabular-nums">
          {value}
        </output>
      </div>
    </Field>
  );
}
