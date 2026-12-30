/** The charts of the story. The sentence of each slide and a hidden table tell the same numbers. */

const FILL = "color-mix(in oklab, var(--primary) 45%, transparent)";

export interface Mark {
  label: string;
  value: number;
  shown: string;
}

function HiddenTable({ title, marks }: { title: string; marks: Mark[] }) {
  return (
    <table className="sr-only">
      <caption>{title}</caption>
      <tbody>
        {marks.map((mark, i) => (
          <tr key={i}>
            <th scope="row">{mark.label}</th>
            <td>{mark.shown}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Ranked amounts, the longest first. */
export function Bars({ marks }: { marks: Mark[] }) {
  const most = Math.max(...marks.map((mark) => mark.value));
  return (
    <ul className="w-full space-y-3 text-sm">
      {marks.map((mark, i) => (
        <li key={mark.label}>
          <div className="flex items-baseline justify-between gap-4">
            <bdi className="min-w-0 truncate">{mark.label}</bdi>
            <bdi className="shrink-0 tabular-nums text-muted-foreground">{mark.shown}</bdi>
          </div>
          <span
            aria-hidden="true"
            className="mt-1 block h-2"
            style={{
              width: `${Math.max(1, (mark.value / most) * 100)}%`,
              background: i === 0 ? "var(--primary)" : FILL,
            }}
          />
        </li>
      ))}
    </ul>
  );
}

/** Amounts over time. Time runs from left to right in each language, as in the other charts. */
export function Columns({ title, marks, ticks }: { title: string; marks: Mark[]; ticks: number }) {
  const most = Math.max(...marks.map((mark) => mark.value), 1);
  const top = marks.findIndex((mark) => mark.value === most);
  const every = Math.ceil(marks.length / ticks);
  return (
    <figure className="w-full">
      <HiddenTable title={title} marks={marks} />
      <div dir="ltr" aria-hidden="true" className="flex gap-px sm:gap-1">
        {marks.map((mark, i) => (
          <div key={i} className="min-w-0 flex-1">
            <div className="flex h-32 items-end border-b border-border sm:h-40">
              <span
                className="usage-bar-grow block w-full"
                style={{
                  height: `${(mark.value / most) * 100}%`,
                  background: i === top ? "var(--primary)" : FILL,
                }}
              />
            </div>
            <span className="block h-5 overflow-visible whitespace-nowrap pt-1 text-[11px] text-muted-foreground tabular-nums">
              {i % every === 0 ? mark.label : ""}
            </span>
          </div>
        ))}
      </div>
    </figure>
  );
}

/** When each run started and finished between two moments. */
export function Runs({
  start,
  end,
  runs,
  from,
  to,
}: {
  start: number;
  end: number;
  runs: Array<{ start: number; end: number }>;
  from: string;
  to: string;
}) {
  const place = (at: number) => ((at - start) / (end - start)) * 100;
  return (
    <div dir="ltr" aria-hidden="true" className="w-full">
      <div className="max-h-44 space-y-1.5 overflow-hidden border-b border-border pb-2">
        {runs.map((run, i) => (
          <div key={i} className="relative h-2.5">
            <span
              className="absolute inset-y-0"
              style={{
                left: `${place(run.start)}%`,
                width: `${Math.max(1, place(run.end) - place(run.start))}%`,
                background: i === 0 ? "var(--primary)" : FILL,
              }}
            />
          </div>
        ))}
      </div>
      <div className="flex justify-between pt-1 text-[11px] text-muted-foreground tabular-nums">
        <span>{from}</span>
        <span>{to}</span>
      </div>
    </div>
  );
}
