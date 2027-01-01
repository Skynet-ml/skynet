import type { HomeWidgetAction, HomeWidgetEdit } from "@/features/local-engine/types";

export type WidgetTone = "primary" | "secondary" | "accent" | "success" | "warning" | "danger";

/** A number from 0 to 1 as a bar. */
export interface WidgetGauge {
  type: "gauge";
  label: string;
  value: number;
  valueText?: string;
  tone?: WidgetTone;
}

export interface WidgetText {
  type: "text";
  text: string;
  style?: "title" | "body" | "caption" | "metric";
  tone?: WidgetTone;
}

export interface WidgetButton {
  type: "button";
  label: string;
  action: HomeWidgetAction;
  tone?: WidgetTone;
}

/** The parts an agent can put in a widget. The phone draws the same parts. */
export type WidgetElement =
  | WidgetText
  | WidgetGauge
  | WidgetButton
  | {
      type: "list";
      items: Array<{ text: string; detail?: string; done?: boolean }>;
      /** The user can check the items off. */
      toggleable?: boolean;
    }
  | { type: "row"; items: Array<WidgetText | WidgetGauge | WidgetButton> }
  | { type: "counter"; label: string; value: number; step?: number; tone?: WidgetTone };

export interface HomeWidget {
  id: string;
  title: string;
  elements: WidgetElement[];
  /** The chat that made it. A tap on the phone opens this chat. Null when the chat is gone. */
  chat: { id: string; title: string } | null;
  /** The last time that its data was good. */
  refreshedAt: string;
  /** What an agent or the app does with it now. */
  busy: "refreshing" | "changing" | null;
  /** Why the last refresh did not work. The widget keeps its last good data. */
  failure: string | null;
}

/** A widget that an agent makes now, or could not make. */
export interface WidgetInWork {
  id: string;
  /** What the user asked for. */
  request: string;
  chatId: string;
  failure: string | null;
}

export type WidgetsLoad = "loading" | "failed" | "ready";

export interface WidgetActions {
  /** Starts a chat with an agent that makes the widget, or changes the one with this id. */
  ask: (request: string, widgetId: string | null) => void;
  refresh: (id: string) => void;
  remove: (id: string) => void;
  /** Does what a button of the widget says. */
  press: (id: string, action: HomeWidgetAction) => void;
  /** Checks an item off, or changes a counter. */
  edit: (id: string, edit: HomeWidgetEdit) => void;
  /** Takes a widget that was not made off the list. */
  dismiss: (id: string) => void;
  openChat: (chatId: string) => void;
  reload: () => void;
}
