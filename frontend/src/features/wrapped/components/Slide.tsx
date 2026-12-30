"use client";

import type { ReactNode } from "react";

import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { monthlyPace, type SlideId } from "../lib/slides";
import type { WrappedReport } from "../types";
import { Bars, Columns, Runs } from "./visuals";

interface Content {
  headline: string;
  detail?: string;
  visual?: ReactNode;
}

const hour = (at: number) => `${String(at % 24).padStart(2, "0")}:00`;

function formats() {
  const locale = getActiveIntlLocale();
  const date = (options: Intl.DateTimeFormatOptions) => {
    // A day has no time zone, so it must not move to the day before.
    const format = new Intl.DateTimeFormat(locale, { ...options, timeZone: "UTC" });
    return (day: string) => format.format(new Date(day.length === 7 ? `${day}-01` : day));
  };
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const usd = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  });
  const clock = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit" });
  return {
    count: (value: number) => number.format(value),
    usd: (value: number) => usd.format(value),
    clock: (at: number) => clock.format(new Date(at)),
    day: date({ day: "numeric", month: "long" }),
    shortDay: date({ day: "numeric", month: "numeric" }),
    month: date({ month: "short" }),
    longMonth: date({ month: "long" }),
  };
}

function content(id: Exclude<SlideId, "finale">, report: WrappedReport): Content | null {
  const f = formats();
  switch (id) {
    case "start":
      return {
        headline: msg("wrapped.start", { year: report.year, count: f.count(report.prompts) }),
        detail: msg("wrapped.start_more", {
          chats: f.count(report.chatsDone),
          days: f.count(report.daily.length),
        }),
      };
    case "models": {
      const [first] = report.mainModels ?? [];
      if (!first) return null;
      return {
        headline: msg("wrapped.models", { model: first.model }),
        detail: msg("wrapped.models_more", { days: f.count(first.days) }),
        visual: (
          <Bars
            marks={(report.mainModels ?? []).slice(0, 5).map(({ model, days }) => ({
              label: model,
              value: days,
              shown: msg("wrapped.days", { count: f.count(days) }),
            }))}
          />
        ),
      };
    }
    case "spend": {
      const { spend } = report;
      if (!spend) return null;
      const marks = spend.models.map(({ model, usd }) => ({ label: model, value: usd }));
      if (spend.restUsd > 0) marks.push({ label: msg("wrapped.rest"), value: spend.restUsd });
      return {
        headline: msg("wrapped.spend", { usd: f.usd(spend.totalUsd) }),
        detail: [
          msg("wrapped.spend_more", { day: f.day(spend.since) }),
          spend.peakDay &&
            msg("wrapped.spend_peak", { day: f.day(spend.peakDay.day), usd: f.usd(spend.peakDay.usd) }),
        ]
          .filter(Boolean)
          .join(" "),
        visual: <Bars marks={marks.map((mark) => ({ ...mark, shown: f.usd(mark.value) }))} />,
      };
    }
    case "handoffs": {
      const handoffs = report.handoffs ?? [];
      const total = handoffs.reduce((sum, item) => sum + item.tasks, 0);
      return {
        headline: msg("wrapped.handoffs", { count: f.count(total) }),
        detail: msg("wrapped.handoffs_more"),
        visual: (
          <Bars
            marks={handoffs.slice(0, 5).map(({ from, to, tasks }) => ({
              label: msg("wrapped.from_to", { from, to }),
              value: tasks,
              shown: f.count(tasks),
            }))}
          />
        ),
      };
    }
    case "hours": {
      const { hours } = report;
      if (!hours) return null;
      const busiest = hours.prompts.indexOf(Math.max(...hours.prompts));
      const { quiet } = hours;
      return {
        headline: msg("wrapped.hours", { hour: hour(busiest) }),
        detail: quiet
          ? msg("wrapped.hours_quiet", { from: hour(quiet.from), to: hour(quiet.from + quiet.length) })
          : msg("wrapped.hours_no_quiet"),
        visual: (
          <Columns
            title={msg("wrapped.hours_chart")}
            ticks={6}
            marks={hours.prompts.map((value, at) => ({
              label: hour(at),
              value,
              shown: f.count(value),
            }))}
          />
        ),
      };
    }
    case "pace": {
      const months = monthlyPace(report.daily);
      const [first, last] = [months[0], months.at(-1)];
      if (!first || !last) return null;
      return {
        headline: msg("wrapped.pace", { count: f.count(last.prompts) }),
        detail: msg("wrapped.pace_more", {
          month: f.longMonth(first.month),
          count: f.count(first.prompts),
        }),
        visual: (
          <Columns
            title={msg("wrapped.pace_chart")}
            ticks={12}
            marks={months.map(({ month, prompts }) => ({
              label: f.month(month),
              value: prompts,
              shown: f.count(prompts),
            }))}
          />
        ),
      };
    }
    case "agents":
      return {
        headline: msg("wrapped.agents", { count: f.count(report.peakAgents) }),
        detail: msg("wrapped.agents_more"),
      };
    case "away": {
      const { away } = report;
      if (!away) return null;
      const [from, to] = [f.clock(away.start), f.clock(away.end)];
      return {
        headline: msg("wrapped.away", { hours: f.count(away.agentHours) }),
        detail: msg("wrapped.away_more", { from, to }),
        visual: <Runs {...away} from={from} to={to} />,
      };
    }
    case "longest": {
      const { longestChat } = report;
      if (!longestChat) return null;
      return {
        headline: msg("wrapped.longest", { count: f.count(longestChat.prompts) }),
        detail: msg("wrapped.longest_more", { days: f.count(longestChat.days.length) }),
        visual: (
          <Columns
            title={msg("wrapped.longest_chart")}
            ticks={5}
            marks={longestChat.days.map(({ day, prompts }) => ({
              label: f.shortDay(day),
              value: prompts,
              shown: f.count(prompts),
            }))}
          />
        ),
      };
    }
    case "workday": {
      const { workday } = report;
      if (!workday) return null;
      return {
        headline: msg("wrapped.workday", { hours: f.count(workday.agentHours) }),
        detail: msg("wrapped.workday_more", {
          day: f.day(workday.day),
          chats: f.count(workday.chats.length),
        }),
        visual: (
          <Bars
            marks={workday.chats.slice(0, 5).map((hours, i) => ({
              label: msg("wrapped.chat", { number: i + 1 }),
              value: hours,
              shown: msg("wrapped.hours_long", { count: f.count(hours) }),
            }))}
          />
        ),
      };
    }
    case "title":
      return {
        headline: msg(`wrapped.title_${report.title}`),
        detail: msg(`wrapped.title_${report.title}_why`),
      };
  }
}

/** One fact of the year: a sentence, a line that explains it, and its picture. */
export function Slide({ id, report }: { id: Exclude<SlideId, "finale">; report: WrappedReport }) {
  const shown = content(id, report);
  if (!shown) return null;
  return (
    <div className="flex w-full flex-col gap-8">
      <div className="space-y-2">
        {id === "title" && (
          <p className="text-sm text-muted-foreground">{msg("wrapped.your_title")}</p>
        )}
        <h3 className="text-balance text-3xl! font-semibold leading-tight! sm:text-4xl!">
          {shown.headline}
        </h3>
        <p className="text-pretty text-muted-foreground">{shown.detail}</p>
      </div>
      {shown.visual}
    </div>
  );
}
