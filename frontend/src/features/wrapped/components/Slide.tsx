"use client";

import type { ReactNode } from "react";

import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { bestRanking, familyStory, monthlyPace, shownFamilies, type Family, type SlideId } from "../lib/slides";
import type { Ranking, WrappedReport } from "../types";
import { Bars, Columns, Runs, Shares } from "./visuals";

interface Content {
  headline: string;
  detail?: string;
  visual?: ReactNode;
  /** It holds a comparison with other people, so the slide has to say with whom. */
  isCompared?: boolean;
}

const DAY_HOURS = 24;
/** T3 shows no more: a longer list does not fit a phone. */
const LAUNCHES = 8;

const SHARE_STATS: ReadonlyArray<Ranking["stat"]> = ["night", "early", "weekend", "phone"];

/** Product names. They are the same in each language. */
const FAMILY_NAMES: Record<Exclude<Family, "other">, string> = {
  claude: "Claude",
  codex: "Codex",
  gemini: "Gemini",
  cursor: "Cursor",
  opencode: "OpenCode",
  kiro: "Kiro",
  muse: "Muse",
  pi: "Pi",
  fx: "FX",
};
const familyName = (family: Family) =>
  family === "other" ? msg("wrapped.rest") : FAMILY_NAMES[family];

const hour = (at: number) => `${String(at % 24).padStart(2, "0")}:00`;

function formats() {
  const locale = getActiveIntlLocale();
  const date = (options: Intl.DateTimeFormatOptions) => {
    // A day has no time zone, so it must not move to the day before.
    const format = new Intl.DateTimeFormat(locale, { ...options, timeZone: "UTC" });
    return (day: string) => format.format(new Date(day.length === 7 ? `${day}-01` : day));
  };
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const percent = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 });
  const usd = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  });
  const clock = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit" });
  return {
    count: (value: number) => number.format(value),
    percent: (value: number) => percent.format(value),
    /** The share of people below a place. The rarest places need a decimal. */
    below: (topPercent: number) =>
      new Intl.NumberFormat(locale, {
        style: "percent",
        maximumFractionDigits: topPercent < 1 ? 1 : 0,
      }).format((100 - topPercent) / 100),
    /** Some places compare a number, and some a share of the prompts. */
    place: (stat: Ranking["stat"], value: number) =>
      (SHARE_STATS.includes(stat) ? percent : number).format(value),
    usd: (value: number) => usd.format(value),
    /** Whole hours for two days, then days. */
    wait: (hours: number) =>
      hours <= 1
        ? msg("wrapped.under_hour")
        : hours < 2 * DAY_HOURS
          ? msg("wrapped.hours_long", { count: number.format(hours) })
          : msg("wrapped.days", { count: number.format(hours / DAY_HOURS) }),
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
        detail: [
          msg("wrapped.start_more", {
            chats: f.count(report.chatsDone),
            days: f.count(report.daily.length),
          }),
          report.startedBeforePercent !== undefined &&
            msg("wrapped.started_before", { share: f.percent(report.startedBeforePercent / 100) }),
        ]
          .filter(Boolean)
          .join(" "),
        isCompared: report.startedBeforePercent !== undefined,
      };
    case "families": {
      const families = report.families ?? [];
      const story = familyStory(families);
      if (!story) return null;
      const [first, second] = story.leaders.map(familyName);
      return {
        headline: second
          ? msg("wrapped.families_two", { first: first ?? "", second })
          : msg("wrapped.families_one", { family: first ?? "" }),
        detail:
          story.switches === 0
            ? msg("wrapped.families_more")
            : story.switches === 1
              ? msg("wrapped.families_switch")
              : msg("wrapped.families_switches", { count: f.count(story.switches) }),
        visual: (
          <Shares
            title={msg("wrapped.families_chart")}
            series={shownFamilies(families).map((family) => ({ id: family, name: familyName(family) }))}
            parts={families.map(({ start, shares }) => ({ label: f.shortDay(start), shares }))}
            shown={f.percent}
            missing={msg("wrapped.families_none")}
          />
        ),
      };
    }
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
          spend.recentUsd !== undefined &&
            msg("wrapped.spend_recent", { usd: f.usd(spend.recentUsd) }),
          spend.topPercent !== undefined &&
            msg("wrapped.more_than", { share: f.below(spend.topPercent) }),
        ]
          .filter(Boolean)
          .join(" "),
        isCompared: spend.topPercent !== undefined,
        visual: <Bars marks={marks.map((mark) => ({ ...mark, shown: f.usd(mark.value) }))} />,
      };
    }
    case "all_tools": {
      const { allTools, spend } = report;
      if (!allTools || !spend) return null;
      const total = f.usd(allTools.totalUsd);
      const other = allTools.totalUsd - allTools.ownUsd;
      return {
        headline: allTools.complete
          ? msg("wrapped.all_tools", { usd: total })
          : msg("wrapped.all_tools_least", { usd: total }),
        detail: [
          allTools.complete &&
            msg("wrapped.all_tools_share", { share: f.percent(allTools.ownUsd / allTools.totalUsd) }),
          msg("wrapped.all_tools_more", { day: f.day(spend.since) }),
        ]
          .filter(Boolean)
          .join(" "),
        visual: (
          <Bars
            marks={[
              { label: msg("wrapped.in_skynet"), value: allTools.ownUsd },
              { label: msg("wrapped.in_other_tools"), value: other },
            ].map((mark) => ({ ...mark, shown: f.usd(mark.value) }))}
          />
        ),
      };
    }
    case "computers": {
      const { byComputer, spend } = report;
      const first = byComputer?.[0];
      if (!byComputer || !first || !spend) return null;
      return {
        headline: msg("wrapped.top_computer", { name: first.name }),
        detail: msg("wrapped.all_tools_more", { day: f.day(spend.since) }),
        visual: (
          <Bars marks={byComputer.map(({ name, usd }) => ({ label: name, value: usd, shown: f.usd(usd) }))} />
        ),
      };
    }
    case "launches": {
      const launches = (report.launches ?? []).slice(0, LAUNCHES);
      const [first] = launches;
      if (!first) return null;
      return {
        headline:
          first.hours <= 1
            ? msg("wrapped.launches_hour", { model: first.model })
            : msg("wrapped.launches", { model: first.model, time: f.wait(first.hours) }),
        detail: msg("wrapped.launches_more"),
        visual: (
          <Bars
            marks={launches.map(({ model, hours }) => ({
              label: model,
              // Hours and weeks are in one list, so the bars grow with the logarithm.
              value: Math.log1p(hours),
              shown: f.wait(hours),
            }))}
          />
        ),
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
    case "ranking": {
      const best = bestRanking(report);
      if (!best) return null;
      const marks = [
        { label: msg("wrapped.you"), value: best.value },
        { label: msg("wrapped.typical"), value: best.typical },
      ];
      return {
        headline: msg(`wrapped.ranking_${best.stat}`, { value: f.place(best.stat, best.value) }),
        detail: msg("wrapped.more_than", { share: f.below(best.topPercent) }),
        visual: (
          <Bars marks={marks.map((mark) => ({ ...mark, shown: f.place(best.stat, mark.value) }))} />
        ),
        isCompared: true,
      };
    }
    case "agents": {
      const place = report.rankings?.find(({ stat }) => stat === "agents");
      return {
        headline: msg("wrapped.agents", { count: f.count(report.peakAgents) }),
        detail: [
          msg("wrapped.agents_more"),
          place && msg("wrapped.more_than", { share: f.below(place.topPercent) }),
        ]
          .filter(Boolean)
          .join(" "),
        isCompared: place !== undefined,
      };
    }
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
    case "title": {
      // The engine gives the title for the rarest place.
      const first = report.rankings?.[0];
      return {
        headline: msg(`wrapped.title_${report.title}`),
        detail: [
          msg(`wrapped.title_${report.title}_why`),
          first && msg(`wrapped.ranking_${first.stat}`, { value: f.place(first.stat, first.value) }),
          first && msg("wrapped.more_than", { share: f.below(first.topPercent) }),
        ]
          .filter(Boolean)
          .join(" "),
        isCompared: first !== undefined,
      };
    }
  }
}

/** One fact of the year: a sentence, a line that explains it, and its picture. */
export function Slide({ id, report }: { id: Exclude<SlideId, "finale">; report: WrappedReport }) {
  const shown = content(id, report);
  if (!shown) return null;
  const { compared } = report;
  const { day } = formats();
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
      {shown.isCompared && compared && (
        <p className="text-pretty text-xs text-muted-foreground">
          {msg("wrapped.compared", { from: day(compared.from), to: day(compared.to) })}
        </p>
      )}
    </div>
  );
}
