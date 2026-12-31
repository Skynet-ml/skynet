import * as React from "react";
import { useRouter } from "next/navigation";
import { toast } from "react-toastify";

import { engineTurn } from "@/features/agent-panel/engine-turn";
import { EngineError, engineCall, engineWatch, startEngineTurn } from "@/features/local-engine";
import type { HomeWidgetAction, HomeWidgetFailure, HomeWidgetsState } from "@/features/local-engine/types";
import { localAgentEffort, localAgentModel } from "@/features/local-runtime";
import { composerSeed, readPref, useSettingsActions } from "@/features/settings";
import { normalizeChatMode } from "@/shared/lib/chat-mode";
import { msg } from "@/shared/lib/messages";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import type { HomeWidget, WidgetActions, WidgetInWork, WidgetsLoad } from "../types";
import { useWidgetTaps } from "./use-widget-taps";

const TOAST = { toastId: "home-widgets" };
const MAX_TITLE = 80;

type Kind = "new" | "changing" | "refreshing";

const failureText = (failure: HomeWidgetFailure | null) => failure && msg(`home_widgets.reason_${failure}`);

/** Starts a new chat on the model of a new conversation. The engine hears of the request first, so no answer is missed. */
async function askAgent(kind: Kind, request: string, text: string, widgetId: string | null): Promise<void> {
  const seed = composerSeed(true);
  const model = await localAgentModel(seed.model, false, false, { chat: null, picks: {} });
  const { input } = await engineTurn({
    user_message: text,
    chat_history: [],
    wizard_state: {},
    model: model ?? undefined,
    reasoning_effort: localAgentEffort(seed.model, seed.effort, model) ?? undefined,
    trust_mode: normalizeChatMode(readPref("agentTrustMode")),
  });
  const requestId = await engineCall<string>("homeWidgets", "track", {
    kind,
    chatId: input.chatId,
    request,
    ...(widgetId ? { widgetId } : {}),
  });
  try {
    await startEngineTurn({ ...input, title: request.slice(0, MAX_TITLE) });
  } catch (error) {
    await engineCall<void>("homeWidgets", "dismiss", requestId).catch(() => {});
    throw error;
  }
}

/** Follows the widgets of this computer, and asks agents to make, change and refresh them. */
export function useHomeWidgets(): {
  load: WidgetsLoad;
  widgets: HomeWidget[];
  inWork: WidgetInWork[];
  actions: WidgetActions;
} {
  const router = useRouter();
  const { setOpen } = useSettingsActions();
  const [state, setState] = React.useState<HomeWidgetsState | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const { edit, apply, settle } = useWidgetTaps((reason) =>
    toast.error(msg(reason === "moved" ? "home_widgets.moved" : "home_widgets.action_failed"), TOAST),
  );

  React.useEffect(
    () =>
      engineWatch<HomeWidgetsState>(
        "homeWidgets",
        "watch",
        [],
        (next) => {
          setState(next);
          setFailed(false);
          settle();
        },
        (error) => {
          if (error.reason === "starting") return;
          setState(null);
          setFailed(true);
        },
      ),
    [attempt, settle],
  );

  const run = (work: Promise<void>, problem: "ask_failed" | "action_failed") => {
    work.catch(() => toast.error(msg(`home_widgets.${problem}`), TOAST));
  };

  const refresh = async (id: string) => {
    const widget = state?.widgets.find((each) => each.id === id);
    if (!widget) return;
    const text = msg("home_widgets.prompt_refresh", { name: widget.title, id });
    if (widget.chat) {
      try {
        return await engineCall<void>("homeWidgets", "refresh", id, widget.chat.id, text);
      } catch (error) {
        // Its chat was deleted, so a new one does the work.
        if (!(error instanceof EngineError) || error.code !== "not_found") throw error;
      }
    }
    await askAgent("refreshing", widget.title, text, id);
  };

  const ask = (request: string, widgetId: string | null) => {
    const widget = state?.widgets.find((each) => each.id === widgetId);
    return widget
      ? askAgent("changing", request, msg("home_widgets.prompt_change", { name: widget.title, id: widget.id, request }), widget.id)
      : askAgent("new", request, msg("home_widgets.prompt_new", { request }), null);
  };

  // The page opens an address itself: see PhonePreview.
  const press = async (id: string, action: HomeWidgetAction) => {
    if (action.type === "task") {
      await engineCall<void>("schedules", "runNow", action.taskId);
      toast.success(msg("chat_schedule.toast.run_now"), TOAST);
    } else if (action.type === "prompt") {
      const chat = state?.widgets.find((each) => each.id === id)?.chat;
      if (!chat) return;
      await engineCall<void>("homeWidgets", "ask", chat.id, action.text);
      toast.success(msg("home_widgets.sent", { name: chat.title }), TOAST);
    }
  };

  return {
    load: failed ? "failed" : state === null ? "loading" : "ready",
    widgets: (state?.widgets ?? []).map((widget) => ({
      ...widget,
      // The engine's lists are read-only, and the screen only reads them.
      elements: apply(widget.id, widget.elements) as HomeWidget["elements"],
      failure: failureText(widget.failure),
    })),
    inWork: (state?.inWork ?? []).map((work) => ({ ...work, failure: failureText(work.failure) })),
    actions: {
      ask: (request, widgetId) => run(ask(request, widgetId), "ask_failed"),
      refresh: (id) => run(refresh(id), "ask_failed"),
      remove: (id) => run(engineCall<void>("homeWidgets", "remove", id), "action_failed"),
      press: (id, action) => run(press(id, action), "action_failed"),
      edit,
      dismiss: (id) => run(engineCall<void>("homeWidgets", "dismiss", id), "action_failed"),
      openChat: (chatId) => {
        setOpen(false);
        router.push(chatHref(chatId));
      },
      reload: () => {
        setState(null);
        setFailed(false);
        setAttempt((count) => count + 1);
      },
    },
  };
}
